"""Agent Adapter Layer - unified interface for different agent backends."""

import json
import logging
import os
import re
import shutil
import signal
import time
import base64
import subprocess
from abc import ABC, abstractmethod
from datetime import datetime

logger = logging.getLogger(__name__)
from dataclasses import dataclass
from typing import List, Optional


INTERNAL_PROGRESS_SENTINEL = "__PARTNER_AGENT_STILL_RUNNING_OR_UNAVAILABLE__"
# Backward-compatible name used by older executor/bridge code. This is an
# internal sentinel and must never be pushed to users.
USER_FRIENDLY_PROGRESS_REPLY = INTERNAL_PROGRESS_SENTINEL
_NTFLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


# ============================================================================
# LLM Gatekeeper（问题49-1完整版 / docs/architecture/resource_scheduling.md）
# 跨进程串行化同一 ollama 端点的推理请求：Windows ollama NUM_PARALLEL=1 硬串行，
# 无互斥时 supervise/worker/message 三方并发调用会在 ollama 队列堆积，低优先级
# 被饿死 30 分钟（实测 round_plan 卡 socket）。这里在请求侧加 flock 文件锁，
# 保证 ollama 队列里永远只有 1 个我方推理请求；优先级决定等待策略与让路行为。
# ============================================================================
LLM_GATE_LOCK_PATH = "/tmp/partner_llm_gate.lock"
# 锁 owner sidecar：写持锁 pid/purpose/时间，僵尸检测据此击杀长期持锁者。
LLM_GATE_OWNER_PATH = "/tmp/partner_llm_gate.owner.json"
# 持锁最长时间：超过即视为僵尸（27b CPU 单次推理含极端长输出实测 ≤480s，
# 600s 是覆盖 prefill+decode 全程的安全上限）。超过后等待方主动击杀持锁进程
# 并接管，根治"拿锁后卡死不复位导致全系统饿死"（问题49复发，2026-10-23）。
LLM_GATE_HOLD_LIMIT_SEC = float(os.getenv("PARTNER_LLM_GATE_HOLD_LIMIT_SEC", "1200"))

# 优先级：P0 消息 > P1 执行 > P2 监督
LLM_GATE_P0 = 0  # 消息分类类：短等拿不到锁立即 fallback（关键词兜底）
LLM_GATE_P1 = 1  # worker 执行类：等到 timeout 余量，拿不到锁则失败可重试
LLM_GATE_P2 = 2  # 监督类：短等拿不到锁则放弃本轮（让路给执行）


class GateSkippedError(RuntimeError):
    """P2 监督类拿不到锁主动放弃本轮；调用方应静默跳过（下轮再 judge/汇报）。"""

    def __init__(self, purpose: str):
        super().__init__(f"LLM gate busy, supervisor call skipped: {purpose}")


class LLMGate:
    """flock 文件锁门卫。锁文件放 WSL 原生文件系统（/tmp），drvfs 的 flock 不可靠。"""

    def __init__(self, lock_path: str = LLM_GATE_LOCK_PATH):
        self.lock_path = lock_path

    @staticmethod
    def priority_for(purpose: str) -> int:
        p = (purpose or "").strip().lower()
        if p == "classify" or p.startswith(("message_", "intent_", "chat_class")):
            return LLM_GATE_P0
        if p.startswith((
                "supervise_", "monitor_", "judge", "compose", "lifecycle_",
                "notify_", "channel_", "report_ack", "watchdog", "summary_gate",
        )):
            return LLM_GATE_P2
        return LLM_GATE_P1

    @staticmethod
    def wait_for(purpose: str, timeout_sec: float) -> float:
        """按优先级给出拿锁等待上限（秒）。"""
        pri = LLMGate.priority_for(purpose)
        if pri == LLM_GATE_P0:
            # (2026-10-22, 问题54-1) 5s→180s→360s→900s：27b CPU 单次推理（含 prefill）
            # 3-5 分钟、消息分类自身 ~4.5 分钟；monitor 存量推理持锁时 360s 仍拿不到
            # （boot log 实证 00:28:23 gate 360s fallback）。monitor 已加"inbox 有消息
            # 先让路"（不启动新推理），存量推理只能等其结束；900s 覆盖"存量推理
            # 剩余 + 分类自身推理"全程。用户等待由网页工作台回执兜底，
            # 900s 内仍拿不到（ollama 真挂/长时间队列）才 fallback 保受理。
            return 900.0
        if pri == LLM_GATE_P2:
            return 10.0
        # P1 执行：最多等到 timeout 前留 60s 推理余量。封顶原为 240s，在
        # 多 job 并行竞争全局 gate 时（14b CPU 单次推理 2-8 分钟）会让
        # round_plan 等锁超时失败（2026-10-23 实证 "LLM gate busy after 240s"）。
        # 改为环境变量可配，默认 900s 覆盖单次深度推理全程。
        _p1_wait_cap = float(os.getenv("PARTNER_LLM_GATE_P1_WAIT_CAP_SEC", "900"))
        budget = max((timeout_sec or 300.0) - 60.0, 10.0)
        return min(budget, _p1_wait_cap)

    def _write_owner(self, purpose: str) -> None:
        """记录持锁者（pid/purpose/时间）；写入失败不影响主流程。"""
        try:
            import json as _json
            with open(LLM_GATE_OWNER_PATH, "w", encoding="utf-8") as f:
                _json.dump({
                    "pid": os.getpid(),
                    "purpose": purpose,
                    "at": time.time(),
                }, f)
        except OSError:
            pass

    def _clear_owner(self) -> None:
        try:
            if os.path.exists(LLM_GATE_OWNER_PATH):
                os.remove(LLM_GATE_OWNER_PATH)
        except OSError:
            pass

    def _zombie_check(self, deadline: float) -> None:
        """等待中检测持锁者是否僵尸（持锁超上限）：击杀并清 owner，等锁自然释放。

        仅击杀长期持锁进程——正常情况下推理 ≤900s，超过即判定拿锁后卡死不复位
        （2026-10-23 实证：worker 拿锁后 handler 卡死，其余 worker 饿死、事件挂起
        半小时无推理）。kill 失败或 owner 缺失时静默，由既有 wait_for 上限兜底。
        """
        import json as _json
        try:
            with open(LLM_GATE_OWNER_PATH, encoding="utf-8") as f:
                owner = _json.load(f)
        except (OSError, ValueError):
            # (2026-10-24 问题62) owner sidecar 缺失（手动清理/持锁进程写 owner
            # 失败）：owner 式检测失效，僵尸可能一直持锁不放（实测 worker 持锁
            # 32min、CPU 0.5%，round_plan 两次 gate busy 失败）。兜底：等待超过
            # HOLD_LIMIT 时用 lslocks 直接找持锁进程并击杀（flock 随进程死亡释放）。
            waited = (time.time() - getattr(self, "_wait_started", time.time()))
            if waited >= LLM_GATE_HOLD_LIMIT_SEC:
                holder = self._find_lock_holder(self.lock_path)
                if holder and holder != os.getpid():
                    try:
                        import signal as _sig
                        os.kill(holder, _sig.SIGKILL)
                        self._clear_owner()
                        import logging as _lg
                        _lg.getLogger("partner.adapter").warning(
                            "[gate] owner-missing zombie holder pid=%s killed after %.0fs wait",
                            holder, waited,
                        )
                        time.sleep(2.0)
                    except OSError:
                        self._clear_owner()
            return
        pid = owner.get("pid")
        at = owner.get("at") or 0.0
        if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
            return
        age = time.time() - at
        if age < LLM_GATE_HOLD_LIMIT_SEC:
            return
        # 僵尸：击杀持锁进程（flock 随进程死亡自动释放）
        try:
            import signal as _sig
            os.kill(pid, _sig.SIGKILL)
            self._clear_owner()
            import logging as _lg
            _lg.getLogger("partner.adapter").warning(
                "[gate] zombie holder pid=%s purpose=%s age=%.0fs > limit=%.0fs; killed to release gate",
                pid, owner.get("purpose"), age, LLM_GATE_HOLD_LIMIT_SEC,
            )
            # 等进程死亡、fd 关闭、flock 释放
            time.sleep(2.0)
        except OSError:
            self._clear_owner()

    @staticmethod
    def _find_lock_holder(lock_path: str):
        """owner sidecar 缺失时，用 lslocks 找 /tmp gate 锁的持锁 PID。"""
        import subprocess
        try:
            r = subprocess.run(["lslocks"], capture_output=True, text=True,
                               timeout=5)
            for line in r.stdout.splitlines():
                if lock_path not in line:
                    continue
                parts = line.split()
                if len(parts) > 1 and parts[1].isdigit():
                    return int(parts[1])
        except Exception:
            pass
        return None

    def acquire(self, purpose: str, wait_sec: float) -> "tuple":
        """获取锁。返回 (fd, acquired)。acquired=True 时调用方持锁，HTTP 完成后必须 release(fd)。"""
        import fcntl
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        self._wait_started = time.time()
        deadline = time.time() + max(wait_sec, 0.0)
        while True:
            self._zombie_check(deadline)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._write_owner(purpose)
                return fd, True
            except OSError:
                if time.time() >= deadline:
                    return fd, False
                time.sleep(1.0)

    @staticmethod
    def release(fd) -> None:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        # owner 由当前进程写的才清；误删他人 owner 可能延迟下一轮僵尸检测。
        try:
            import json as _json
            if os.path.exists(LLM_GATE_OWNER_PATH):
                with open(LLM_GATE_OWNER_PATH, encoding="utf-8") as _f:
                    _own = _json.load(_f)
                if _own.get("pid") == os.getpid():
                    os.remove(LLM_GATE_OWNER_PATH)
        except (OSError, ValueError):
            pass


_LLM_GATE = LLMGate()


def _run_subprocess_tree(run_kwargs: dict):
    """Run a subprocess using hermes_chat_wrapper.sh to avoid PIPE deadlock.
    
    On WSL/Linux with Python 3.13 calling hermes (Python 3.11), subprocess.PIPE
    causes a mysterious buffer deadlock. The wrapper script uses shell file
    redirection instead, which avoids the issue entirely.
    """
    import tempfile
    kwargs = dict(run_kwargs)
    timeout = kwargs.pop("timeout", None)
    args = kwargs.pop("args", None)
    encoding = kwargs.pop("encoding", "utf-8")
    errors = kwargs.pop("errors", "replace")
    
    stdout_f = tempfile.NamedTemporaryFile(mode='w+', suffix='.stdout', delete=False, encoding=encoding, errors=errors)
    stderr_f = tempfile.NamedTemporaryFile(mode='w+', suffix='.stderr', delete=False, encoding=encoding, errors=errors)
    
    # Use wrapper script: hermes_chat_wrapper.sh <stdout> <stderr> -- args...
    wrapper = os.path.join(os.path.dirname(__file__), '..', '..', 'scripts', 'integrations', 'hermes_chat_wrapper.sh')
    cmd = [wrapper, stdout_f.name, stderr_f.name] + (args if isinstance(args, list) else [args])
    
    try:
        subprocess.run(cmd, timeout=(timeout + 5) if timeout else None)
    except subprocess.TimeoutExpired:
        stdout_f.close(); stderr_f.close()
        os.unlink(stdout_f.name); os.unlink(stderr_f.name)
        raise
    finally:
        stdout_f.close(); stderr_f.close()
    
    try:
        with open(stdout_f.name, 'r', encoding=encoding, errors=errors) as f:
            stdout = f.read()
        with open(stderr_f.name, 'r', encoding=encoding, errors=errors) as f:
            stderr = f.read()
    finally:
        os.unlink(stdout_f.name)
        os.unlink(stderr_f.name)
    
    return subprocess.CompletedProcess(args, 0, stdout, stderr)


def _cleanup_workspace_tool_processes(workspace: str) -> list[int]:
    """Kill orphaned tool commands that Hermes/Codex launched for one workspace."""
    if not workspace or os.name == "nt":
        return []
    killed: list[int] = []
    try:
        out = subprocess.check_output(["ps", "-eo", "pid=,args="], text=True, errors="replace")
    except Exception:
        return killed
    markers = (
        "hermes-snap-",
        "pip install",
        "npm install",
        "playwright",
        "yfinance",
    )
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        args = parts[1]
        if pid == os.getpid() or workspace not in args:
            continue
        if "python3 -m partner" in args or "python -m partner" in args:
            continue
        if not any(marker in args for marker in markers):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except ProcessLookupError:
            pass
        except Exception:
            continue
    if killed:
        time.sleep(1)
        for pid in list(killed):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                pass
    return killed


def _refresh_runtime_cost_summary(workspace: str) -> None:
    """Best-effort refresh of user-facing runtime/cost telemetry."""
    try:
        from ..monitoring.runtime_monitor import publish_runtime_cost_summary

        publish_runtime_cost_summary(workspace)
    except Exception as exc:
        logger.debug(f"failed to refresh runtime cost summary: {exc}")


def _load_agent_config(workspace: str) -> dict:
    """Load the per-instance agent config if it exists."""
    for rel in ("00_config/partner_config.json", "partner_config.json"):
        path = os.path.join(workspace, rel)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            agent = data.get("agent") if isinstance(data, dict) else None
            if isinstance(agent, dict):
                return agent
        except FileNotFoundError:
            continue
        except Exception as exc:
            logger.debug(f"failed to load agent config {path}: {exc}")
    return {}


def _env_or_config(name: str, config: dict, key: str, default: str) -> str:
    value = os.getenv(name)
    if value is not None and value != "":
        return value
    raw = config.get(key, default)
    if isinstance(raw, (list, tuple)):
        return ",".join(str(x) for x in raw)
    return str(raw)


def _project_timeout_sec(workspace: str, default: int = 240) -> Optional[int]:
    """Soft cap for a single agent project turn.

    Partner should keep working indefinitely across turns, but one stuck
    subprocess must not block the lifeline forever.  Use 0/none/off to opt out.
    """
    config = _load_agent_config(workspace)
    value = os.getenv("PARTNER_PROJECT_AGENT_TIMEOUT_SEC")
    if value is None or value == "":
        value = config.get("project_timeout_sec", default)
    text = str(value).strip().lower()
    if text in {"0", "none", "no", "off", "false", "disabled"}:
        return None
    try:
        return max(60, int(float(text)))
    except (TypeError, ValueError):
        return default


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.getenv(name, "").strip()))
    except Exception:
        return default


def _env_optional_timeout(name: str, default: int | None) -> int | None:
    value = os.getenv(name)
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip().lower()
    if text in {"0", "none", "no", "off", "false", "disabled", "unlimited"}:
        return None
    try:
        parsed = int(float(text))
    except Exception:
        return default
    return None if parsed <= 0 else parsed


def _agent_optional_timeout(workspace: str, env_name: str, config_key: str, default: int | None) -> int | None:
    value = os.getenv(env_name)
    if value is None or str(value).strip() == "":
        value = _load_agent_config(workspace).get(config_key, default)
    text = str(value).strip().lower()
    if text in {"0", "none", "no", "off", "false", "disabled", "unlimited"}:
        return None
    try:
        parsed = int(float(text))
    except Exception:
        return default
    return None if parsed <= 0 else parsed


def _agent_failover_config(workspace: str) -> dict:
    config = _load_agent_config(workspace).get("failover", {})
    return config if isinstance(config, dict) else {}


def _agent_failed(reply: str) -> bool:
    if not reply:
        return True
    text = str(reply).strip()
    if text == USER_FRIENDLY_PROGRESS_REPLY:
        return True
    failure_markers = (
        "backend_not_available",
        "executable not found",
        "returned no usable output",
        "timeout waiting",
    )
    return any(marker in text for marker in failure_markers)


def _env_optional_float_timeout(name: str, default: float | None) -> float | None:
    value = os.getenv(name)
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip().lower()
    if text in {"0", "none", "no", "off", "false", "disabled", "unlimited"}:
        return None
    try:
        parsed = float(text)
    except Exception:
        return default
    return None if parsed <= 0 else parsed


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


@dataclass
class ExecutionResult:
    output: str
    exit_code: int
    success: bool


class AgentAdapter(ABC):
    """Abstract base class for agent backends.
    
    Partner talks to the outside world through this interface.
    Different backends (Hermes, Claude Code, Codex) implement this.
    """
    
    @abstractmethod
    def name(self) -> str:
        """Backend name."""
        pass
    
    @abstractmethod
    def search_web(self, query: str) -> List[SearchResult]:
        """Search the web."""
        pass
    
    @staticmethod
    def _extract_commands(raw: str) -> list[str]:
        """Extract shell commands from a model reply.

        Supports two tool-call dialects:
          1. ``<bash>cmd</bash>``            — deepseek native shell block
          2. ``<invoke name="exec_command">…<parameter name="command">cmd
             </parameter>…</invoke>``        — Hermes-style tool call
        """
        import re
        commands = []
        for block in re.findall(r"<bash>(.*?)</bash>", raw, flags=re.DOTALL):
            # MiniMax also emits a complete parameter envelope inside bash.
            # Unwrap only this known dialect; malformed envelopes remain rejected
            # by the executor, never interpreted as shell redirections.
            envelope = re.fullmatch(
                r'\s*<parameter name="command">(.*?)</parameter>'
                r'(?:\s*<parameter name="(?:deadlineMs|timeout_ms|yield_time_ms)">\d+</parameter>)*\s*',
                block, flags=re.DOTALL)
            if envelope:
                block = envelope.group(1)
            command_envelope = re.fullmatch(r'\s*<command>(.*?)</command>\s*',block,flags=re.DOTALL)
            if command_envelope:
                block=command_envelope.group(1)
            commands.append(block.strip())
        # (2026-12-22) Any native invoke whose parameters carry a "command"
        # (exec_command, exec, shell, run_command, bash, ...) is a shell call.
        # Models switch names between turns; matching only "exec_command"
        # dropped the call to prose and leaked the raw DSML block to the user.
        # The prose dialect prefixes tags with the DSML marker
        # ("<｜｜DSML｜｜ invoke name=...>"), so allow an optional tag prefix.
        _tag_prefix = r'[^<>\n]{0,40}?'
        for _invoke_name, invoke in ([] if commands else re.findall(
                r'<' + _tag_prefix + r'invoke\s+name="([A-Za-z0-9_]+)"[^<>]*>(.*?)'
                r'</' + _tag_prefix + r'invoke>',
                raw, flags=re.DOTALL)):
            for cmd in re.findall(
                    r'<' + _tag_prefix + r'parameter\s+name="command"[^>]*>(.*?)'
                    r'</' + _tag_prefix + r'parameter>',
                    invoke, flags=re.DOTALL):
                commands.append(cmd.strip())
        # JSON is parsed only as a complete tool object, never by scanning
        # strings inside shell scripts or returned data for "command" fields.
        if not commands:
            import json

            def _json_command(value):
                if not isinstance(value, dict):
                    return ""
                tool = value.get('tool') or value.get('name') or value.get('action')
                if tool in ('execute_command', 'exec_command', 'bash', 'shell',
                            'run_command', 'terminal', 'run'):
                    args = value.get('arguments') if isinstance(value.get('arguments'), dict) else value
                    candidate = args.get('command') if isinstance(args, dict) else None
                    if isinstance(candidate, str) and candidate.strip():
                        return candidate
                # DeepSeek/OpenAI-style: the reply is a bare {"command": "..."} /
                # {"cmd": "..."} object (often inside a ```json fence).  Models
                # emit this as a "tool call" even though the executor only runs
                # <bash> blocks; treat it as one shell command.
                for key in ('command', 'cmd'):
                    candidate = value.get(key)
                    if isinstance(candidate, str) and candidate.strip():
                        return candidate
                return ""

            candidates = []
            stripped = raw.strip()
            if stripped.startswith('```'):
                candidates.append(stripped.removeprefix('```json').removeprefix('```').removesuffix('```').strip())
            candidates.append(stripped)
            for block in re.findall(r'```(?:json|JSON)?\s*\n(.*?)\n\s*```', raw, flags=re.DOTALL):
                candidates.append(block.strip())
            for candidate in candidates:
                try:
                    value = json.loads(candidate)
                except (ValueError, TypeError):
                    continue
                command = _json_command(value)
                if command:
                    commands.append(command)
                    break
            if not commands:
                # (2026-12-22) Models also emit a complete JSON tool object
                # wrapped in DSML-ish noise, e.g.
                #   "to=project.action_execute\n{\"command\": \"...\"}\n</... parameter>"
                # Scan for an embedded complete JSON object instead of dropping
                # the whole reply as prose (that leaked the raw tool-call text
                # into the user-facing answer).
                decoder = json.JSONDecoder()
                for index, char in enumerate(raw):
                    if char != '{':
                        continue
                    try:
                        value, _end = decoder.raw_decode(raw[index:])
                    except (ValueError, TypeError):
                        continue
                    command = _json_command(value)
                    if command:
                        commands.append(command)
                        break
        # unescape common XML entities inside a command
        cleaned = []
        for cmd in commands:
            cmd = (cmd.replace("&lt;", "<").replace("&gt;", ">")
                     .replace("&amp;", "&").replace("&quot;", '"')
                     .replace("&#39;", "'"))
            if cmd:
                cleaned.append(cmd)
        return cleaned

    def execute_task(self, prompt: str) -> str:
        """Execute a research task given a natural language prompt.
        Returns the agent's response as text."""
        pass
    
    @abstractmethod
    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        """Have a conversation (used for the check-in interface)."""
        pass

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        """Analyze local images when the backend supports vision.

        Default implementation returns the internal sentinel so callers can
        fall back to OCR or primary agent without exposing backend details.
        """
        return USER_FRIENDLY_PROGRESS_REPLY


def _ensure_shell_api_key(env: dict) -> None:
    """Inject DEEPSEEK_API_KEY / OPENAI_API_KEY into env from shell if missing.

    The Partner process may be started (via systemd / auto-restart) without the
    API keys that the user exports in .bashrc.  This helper tries multiple
    methods to retrieve the key so Hermes subprocesses have it even when
    os.environ does not.

    Methods tried in order:
    1. os.environ (already present — fast path)
    2. bash -lic (login shell — works in terminals)
    3. bash -c 'source ~/.bashrc && echo ...' (systemd user services)
    4. bash -c 'source ~/.profile && echo ...' (fallback)
    """
    if env.get("DEEPSEEK_API_KEY", "").strip() or env.get("OPENAI_API_KEY", "").strip():
        return  # already present
    for cmd in (
        ["bash", "-lic", 'echo "$DEEPSEEK_API_KEY"'],
        ["bash", "-c", 'source ~/.bashrc 2>/dev/null; echo "$DEEPSEEK_API_KEY"'],
        ["bash", "-c", 'source ~/.profile 2>/dev/null; echo "$DEEPSEEK_API_KEY"'],
    ):
        try:
            r = subprocess.run(
                cmd,
                capture_output=True, text=True, timeout=10,
            )
            key = r.stdout.strip() if r.returncode == 0 else ""
            if key and key.startswith("sk-"):
                env.setdefault("DEEPSEEK_API_KEY", key)
                env.setdefault("OPENAI_API_KEY", key)
                logger.debug("[HermesAdapter] injected shell API key via: %s", " ".join(cmd))
                return
        except Exception:
            continue

    # Last resort: read ~/.hermes/.env directly (Hermes stores keys there)
    try:
        hermes_env = os.path.expanduser("~/.hermes/.env")
        if os.path.exists(hermes_env):
            with open(hermes_env, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, _, v = line.partition("=")
                        k = k.strip()
                        v = v.strip().strip("\"'")
                        if k in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY") and v.startswith("sk-"):
                            env.setdefault(k, v)
    except Exception:
        pass


def _workspace_root_from_path(workspace: str) -> str:
    """instances/<id> 目录 -> workspace 根（与 agent_config_sync 同逻辑）。"""
    path = os.path.abspath(workspace or os.getcwd())
    parts = path.split(os.sep)
    if "instances" in parts:
        idx = len(parts) - 1 - list(reversed(parts)).index("instances")
        return os.sep.join(parts[:idx]) or os.sep
    return path


def _load_qwen_vision_cfg(workspace: str) -> dict:
    """从 workspace config/api.json 读取 qwen 视觉配置。

    返回 {"api_key", "base_url", "model"}；vision_model 字段优先，回退 model。
    未配置/解析失败返回空 dict。

    (2026-10-19) 本地 ollama 视觉优先：设置 PARTNER_OLLAMA_BASE_URL +
    PARTNER_OLLAMA_VISION_MODEL（如 qwen3-vl:30b）后，视觉转写走本地
    ollama OpenAI 兼容端点，不再需要云端 api_key。
    """
    _vb = os.environ.get("PARTNER_OLLAMA_BASE_URL", "").strip()
    _vm = os.environ.get("PARTNER_OLLAMA_VISION_MODEL", "").strip()
    if not _vm:
        try:
            from partner.runtime import llm_config as _llmcfg
            _vm = _llmcfg.get("VISION_MODEL", "").strip()
        except Exception:  # noqa: BLE001
            _vm = ""
    if _vb and _vm:
        return {"api_key": "ollama-local",
                "base_url": _vb.rstrip("/").removesuffix("/v1"),
                "model": _vm}
    try:
        ws_root = _workspace_root_from_path(workspace)
        api_path = os.path.join(ws_root, "config", "api.json")
        if not os.path.exists(api_path):
            return {}
        with open(api_path, encoding="utf-8") as f:
            data = json.load(f)
        qw = data.get("apis", {}).get("qwen", {}) or {}
        key = str(qw.get("api_key") or "").strip()
        if not key:
            return {}
        base = str(qw.get("base_url") or "").strip().rstrip("/")
        model = str(qw.get("vision_model") or qw.get("model") or "").strip()
        return {"api_key": key, "base_url": base, "model": model}
    except Exception:
        return {}


class HermesAdapter(AgentAdapter):
    """Adapter for Hermes Agent via cronjob/subprocess."""

    def _resolve_model(self) -> str:
        """Resolve the model name, preferring explicit config then partner config."""
        if self.model:
            return self.model
        try:
            from ..state.config import load_partner_config_data
            data = load_partner_config_data(self.workspace)
            agent = data.get("agent", {}) if isinstance(data.get("agent"), dict) else {}
            m = str(agent.get("model") or "").strip()
            if m:
                return m
        except Exception:
            pass
        return ""

    def __init__(self, workspace_path: str, model: Optional[str] = None,
                 provider: Optional[str] = None):
        self.workspace = workspace_path
        self.model = model
        self.provider = provider

    def _log_chat_attempt(self, payload: dict):
        """Persist Hermes chat attempt metadata for timeout debugging."""
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "hermes_chat.jsonl")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.warning(f"failed to write Hermes chat log: {exc}")

        self._log_agent_run(payload)

    def _log_agent_run(self, payload: dict):
        """Persist normalized per-call runtime metrics."""
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "agent_runs.jsonl")
            row = {
                "ts": payload.get("ts") or datetime.now().isoformat(),
                "backend": "hermes",
                "purpose": payload.get("purpose", ""),
                "attempt": payload.get("attempt"),
                "status": payload.get("status") or (
                    "ok" if payload.get("returncode") == 0 else "failed"
                ),
                "elapsed_ms": payload.get("elapsed_ms"),
                "timeout_sec": payload.get("timeout_sec"),
                "returncode": payload.get("returncode"),
                "model": payload.get("model"),
                "provider": payload.get("provider"),
                "message_chars": payload.get("message_chars"),
                "prompt_tokens_est": payload.get("prompt_tokens_est"),
                "completion_tokens_est": payload.get("completion_tokens_est"),
                "total_tokens_est": payload.get("total_tokens_est"),
                "context_tokens_reported": payload.get("context_tokens_reported"),
                "session_id": payload.get("session_id"),
                "resumed_session": payload.get("resumed_session", False),
                "stdout_preview": payload.get("stdout_preview", ""),
                "stderr_preview": payload.get("stderr_preview", ""),
                "error": payload.get("error", ""),
            }
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            _refresh_runtime_cost_summary(self.workspace)
        except Exception as exc:
            logger.warning(f"failed to write agent run log: {exc}")

    def _session_dir(self) -> str:
        d = os.path.join(self.workspace, "state", "agent_sessions")
        os.makedirs(d, exist_ok=True)
        return d

    def _session_path(self, purpose: str) -> str:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", purpose or "chat")
        return os.path.join(self._session_dir(), f"hermes_{safe}.session")

    def _session_uses_path(self, purpose: str) -> str:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", purpose or "chat")
        return os.path.join(self._session_dir(), f"hermes_{safe}.uses")

    def _read_session_id(self, purpose: str) -> str:
        if not self._should_resume_session(purpose):
            return ""
        try:
            with open(self._session_path(purpose), "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def _write_session_id(self, purpose: str, session_id: str):
        if not session_id or not self._should_resume_session(purpose):
            return
        try:
            with open(self._session_path(purpose), "w", encoding="utf-8") as f:
                f.write(session_id.strip() + "\n")
        except OSError as exc:
            logger.debug(f"failed to write Hermes session id: {exc}")

    def _clear_session_id(self, purpose: str):
        try:
            os.remove(self._session_path(purpose))
        except OSError:
            pass
        try:
            os.remove(self._session_uses_path(purpose))
        except OSError:
            pass

    def _bump_session_uses(self, purpose: str) -> int:
        if not self._should_resume_session(purpose):
            return 0
        path = self._session_uses_path(purpose)
        count = 0
        try:
            with open(path, "r", encoding="utf-8") as f:
                count = int((f.read() or "0").strip() or "0")
        except Exception:
            count = 0
        count += 1
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(str(count))
        except OSError:
            pass
        return count

    def _max_resume_uses(self) -> int:
        try:
            return max(2, int(os.getenv("PARTNER_HERMES_MAX_RESUME_USES", "12")))
        except Exception:
            return 12

    def _should_resume_session(self, purpose: str) -> bool:
        # Partner owns long-term memory. Hermes sessions are an optional
        # short-lived acceleration cache only; leaving them on indefinitely
        # makes Hermes heavier over multi-day runs.
        configured = os.getenv("PARTNER_HERMES_RESUME_PURPOSES", "")
        purposes = {p.strip() for p in configured.split(",") if p.strip()}
        if purpose not in purposes and "*" not in purposes:
            return False
        # Check staleness: don't resume sessions older than 1 hour
        session_path = self._session_path(purpose)
        try:
            age = time.time() - os.path.getmtime(session_path)
            if age > 3600:  # 1 hour
                logger.info(f"[SESSION] stale session for {purpose}, age={age:.0f}s > 1h, clearing")
                self._clear_session_id(purpose)
                return False
        except OSError:
            return False
        return True

    @staticmethod
    def _extract_session_id(text: str) -> str:
        combined = text or ""
        patterns = (
            r"(?im)^session_id:\s*([A-Za-z0-9_.:-]+)\s*$",
            r"(?im)^Session:\s*([A-Za-z0-9_.:-]+)\s*$",
            r"Resume this session with:\s*hermes\s+(?:chat\s+)?--resume\s+([A-Za-z0-9_.:-]+)",
            r"hermes\s+--resume\s+([A-Za-z0-9_.:-]+)",
        )
        for pat in patterns:
            match = re.search(pat, combined)
            if match:
                return match.group(1).strip()
        return ""

    @staticmethod
    def _extract_context_tokens(text: str) -> int:
        match = re.search(r"Context:\s*\d+\s+msgs,\s*~?([\d,]+)\s+tokens", text or "")
        if match:
            return int(match.group(1).replace(",", ""))
        return 0

    @staticmethod
    def _strip_session_noise(text: str) -> str:
        lines = []
        for line in (text or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("⚠ tirith security scanner"):
                continue
            if re.match(r"(?i)^session_id:", stripped):
                continue
            if re.match(r"(?i)^Session:\s*[A-Za-z0-9_.:-]+\s*$", stripped):
                continue
            if stripped.startswith("Resume this session with:"):
                continue
            if re.search(r"\bhermes\s+(?:chat\s+)?--resume\s+", stripped):
                continue
            if re.match(r"(?i)^Context:\s*\d+\s+msgs,\s*~?[\d,]+\s+tokens", stripped):
                continue
            # Suppress Hermes internal model normalization warning
            if re.match(r"(?i)^.*⚠️?\s*Normalized model\s+.*to\s+.*for\s+.*", stripped):
                continue
            lines.append(line)
        return "\n".join(lines).strip()

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        if not text:
            return 0
        # Mixed Chinese/English approximation. Used only for local metrics when
        # provider usage data is not available from the CLI.
        return max(1, int(len(text) / 2.2))

    def _max_resume_context_tokens(self) -> int:
        try:
            return max(2000, int(os.getenv("PARTNER_HERMES_MAX_RESUME_CONTEXT_TOKENS", "12000")))
        except Exception:
            return 12000

    def _lean_mode_enabled(self) -> bool:
        return _env_flag("PARTNER_HERMES_LEAN_MODE", True)

    def _native_home_enabled(self) -> bool:
        # Hermes is already a configured local CLI agent. By default Partner
        # should call that exact installation/config instead of creating a
        # shadow HOME with stale model settings.
        return _env_flag("PARTNER_HERMES_USE_NATIVE_HOME", True)

    def _prune_hermes_runtime(self, hermes_home: str) -> None:
        """Keep Hermes as a lean execution engine.

        Partner keeps durable research memory in its own state/user/system
        files. Hermes' per-instance home is only a runtime sandbox. We prune
        sessions/checkpoints/caches so repeated background cycles do not make
        Hermes progressively heavier.
        """
        if not self._lean_mode_enabled():
            return
        now = time.time()
        stamp_path = os.path.join(hermes_home, ".partner_lean_prune")
        interval = max(60, _env_int("PARTNER_HERMES_PRUNE_INTERVAL_SEC", 900))
        try:
            last = os.path.getmtime(stamp_path) if os.path.exists(stamp_path) else 0
            if now - last < interval:
                return
        except OSError:
            pass

        keep_sessions = _env_flag("PARTNER_HERMES_KEEP_SESSIONS", False) or bool(os.getenv("PARTNER_HERMES_RESUME_PURPOSES", "").strip())
        keep_checkpoints = _env_flag("PARTNER_HERMES_KEEP_CHECKPOINTS", False)
        removable_dirs = []
        if not keep_sessions:
            removable_dirs.append("sessions")
        if not keep_checkpoints:
            removable_dirs.extend(["checkpoints", "sandboxes"])
        removable_dirs.extend(["audio_cache", "image_cache"])

        for rel in removable_dirs:
            path = os.path.join(hermes_home, rel)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                elif os.path.exists(path):
                    os.remove(path)
            except OSError as exc:
                logger.debug(f"failed to prune Hermes runtime path {path}: {exc}")
            try:
                os.makedirs(path, exist_ok=True)
            except OSError:
                pass

        # The state DB is allowed to exist, but not to grow without bound.
        max_db_mb = max(5, _env_int("PARTNER_HERMES_MAX_STATE_DB_MB", 64))
        if not _env_flag("PARTNER_HERMES_KEEP_STATE_DB", True):
            max_db_mb = 0
        for rel in ("state.db", "state.db-wal", "state.db-shm"):
            path = os.path.join(hermes_home, rel)
            try:
                if os.path.exists(path) and (max_db_mb == 0 or os.path.getsize(path) > max_db_mb * 1024 * 1024):
                    os.remove(path)
            except OSError as exc:
                logger.debug(f"failed to prune Hermes db {path}: {exc}")

        # Skills are not injected because we pass --ignore-rules, but Hermes can
        # still scan the directory. Optionally remove them in strict isolation.
        if _env_flag("PARTNER_HERMES_STRICT_NO_SKILLS", False):
            skills_dir = os.path.join(hermes_home, "skills")
            try:
                if os.path.isdir(skills_dir):
                    shutil.rmtree(skills_dir)
                os.makedirs(skills_dir, exist_ok=True)
            except OSError as exc:
                logger.debug(f"failed to prune Hermes skills dir: {exc}")

        try:
            with open(stamp_path, "w", encoding="utf-8") as f:
                f.write(datetime.now().isoformat() + "\n")
        except OSError:
            pass

    def _build_hermes_env(self) -> dict:
        """Build a clean subprocess environment for Hermes CLI."""
        env = os.environ.copy()
        executable = self._hermes_executable()

        # A frozen Windows build can inherit Python/PyInstaller variables from
        # Partner.exe. Hermes owns its own Python venv; leaking Python 3.13+
        # paths into the child process makes provider plugins fail to import.
        for name in (
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONEXECUTABLE",
            "__PYVENV_LAUNCHER__",
            "_PYI_APPLICATION_HOME_DIR",
            "_PYI_PARENT_PROCESS_LEVEL",
            "PYINSTALLER_RESET_ENVIRONMENT",
            # Conda/virtualenv vars — Hermes uses its own venv
            "CONDA_PREFIX",
            "CONDA_DEFAULT_ENV",
            "CONDA_PYTHON_EXE",
            "CONDA_PROMPT_MODIFIER",
            "CONDA_SHLVL",
            "VIRTUAL_ENV",
            "VIRTUAL_ENV_PROMPT",
        ):
            env.pop(name, None)

        # WSL proxy workaround: clear proxy vars to prevent SYN-SENT hangs
        # Background hermes subprocesses on WSL hit Windows proxy <ip>:10090
        # and hang forever. Direct HTTP to DeepSeek needs no proxy.
        for proxy_var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                          "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
            env.pop(proxy_var, None)

        exe_dir = os.path.dirname(executable) if executable and os.path.isabs(executable) else ""
        venv_root = os.path.dirname(exe_dir) if os.path.basename(exe_dir).lower() in {"scripts", "bin"} else ""
        path_parts = [p for p in (env.get("PATH") or "").split(os.pathsep) if p]
        cleaned_path = []
        for part in path_parts:
            lowered = part.replace("\\", "/").lower()
            if any(kw in lowered for kw in ("python313", "python314", "/_internal", "pyinstaller", "miniconda", "anaconda", "conda")):
                continue
            cleaned_path.append(part)
        hermes_path_prefix = []
        if exe_dir:
            hermes_path_prefix.append(exe_dir)
        if venv_root:
            hermes_path_prefix.extend(
                [
                    os.path.join(venv_root, "Library", "bin"),
                    os.path.join(venv_root, "DLLs"),
                ]
            )
        env["PATH"] = os.pathsep.join([p for p in hermes_path_prefix + cleaned_path if p])
        if self._native_home_enabled():
            try:
                from .agent_config_sync import apply_workspace_hermes_config

                ok, msg = apply_workspace_hermes_config(self.workspace)
                if not ok:
                    logger.warning("[HermesAdapter] failed to apply workspace Hermes config: %s", msg)
            except Exception as exc:
                logger.debug("[HermesAdapter] workspace Hermes config sync skipped: %s", exc)
            env.pop("HERMES_HOME", None)
            env.pop("XDG_STATE_HOME", None)
            env.pop("XDG_CACHE_HOME", None)
            env.pop("XDG_CONFIG_HOME", None)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            logger.debug("[HermesAdapter] using native Hermes HOME/config for workspace=%s", self.workspace)
            _ensure_shell_api_key(env)
            return env

        hermes_home = os.path.join(self.workspace, "system", "hermes_home")
        hermes_logs = os.path.join(hermes_home, "logs")
        os.makedirs(hermes_logs, exist_ok=True)
        env["HOME"] = hermes_home
        env["HERMES_HOME"] = hermes_home
        env["XDG_STATE_HOME"] = os.path.join(hermes_home, ".local", "state")
        env["XDG_CACHE_HOME"] = os.path.join(hermes_home, ".cache")
        env["XDG_CONFIG_HOME"] = os.path.join(hermes_home, ".config")
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        os.makedirs(env["XDG_STATE_HOME"], exist_ok=True)
        os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
        os.makedirs(env["XDG_CONFIG_HOME"], exist_ok=True)
        self._sync_hermes_runtime_files(hermes_home)
        self._prune_hermes_runtime(hermes_home)
        _ensure_shell_api_key(env)
        return env

    def _sync_hermes_runtime_files(self, hermes_home: str):
        """Mirror the user's Hermes config/auth into the writable instance home."""
        source_homes = [
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "hermes"),
            os.path.expanduser("~/.hermes"),
        ]
        existing_sources = []
        for source_home in source_homes:
            if source_home and os.path.isdir(source_home) and os.path.abspath(source_home) != os.path.abspath(hermes_home):
                existing_sources.append(source_home)
        if not existing_sources:
            return
        for filename in ("config.yaml", "auth.json", ".env"):
            for source_home in existing_sources:
                source_path = os.path.join(source_home, filename)
                target_path = os.path.join(hermes_home, filename)
                if not os.path.exists(source_path):
                    continue
                try:
                    source_mtime = os.path.getmtime(source_path)
                    target_mtime = os.path.getmtime(target_path) if os.path.exists(target_path) else -1
                    if source_mtime <= target_mtime:
                        break
                    with open(source_path, "rb") as src, open(target_path, "wb") as dst:
                        dst.write(src.read())
                    break
                except OSError as exc:
                    logger.warning(f"failed to mirror Hermes runtime file {filename}: {exc}")

    @staticmethod
    def _candidate_executables() -> list:
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        home = os.path.expanduser("~")
        candidates = [
            os.getenv("HERMES_BIN", ""),
            os.path.join(localappdata, "hermes", "hermes-agent", "venv", "Scripts", "hermes.exe"),
            os.path.join(localappdata, "hermes", "hermes-agent", "venv", "Scripts", "hermes"),
            shutil.which("hermes") or "",
            os.path.join(home, ".local", "bin", "hermes"),
            "/usr/local/bin/hermes",
            "/home/ubuntu/.local/bin/hermes",
            "/home/os/.local/bin/hermes",
            os.path.join(home, ".hermes", "hermes-agent", "venv", "bin", "hermes"),
            os.path.join(appdata, "Python", "Python312", "Scripts", "hermes.exe"),
            os.path.join(appdata, "Python", "Python313", "Scripts", "hermes.exe"),
            os.path.join(appdata, "Python", "Python314", "Scripts", "hermes.exe"),
            os.path.join(appdata, "npm", "hermes"),
            os.path.join(appdata, "npm", "hermes.cmd"),
        ]
        return [path for path in candidates if path]

    @staticmethod
    def detect_installation() -> dict:
        executable = ""
        for path in HermesAdapter._candidate_executables():
            if os.path.exists(path):
                executable = path
                break

        config_candidates = [
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "hermes", "config.yaml"),
            os.path.expanduser("~/.hermes/config.yaml"),
        ]
        config_path = next((path for path in config_candidates if path and os.path.exists(path)), "")

        issues = []
        if not executable:
            issues.append("未检测到 Hermes 可执行文件")
        elif not config_path:
            issues.append("检测到 Hermes，但未找到 config.yaml")

        return {
            "available": bool(executable),
            "executable": executable,
            "config_path": config_path,
            "issues": issues,
        }

    @staticmethod
    def is_available() -> bool:
        return HermesAdapter.detect_installation()["available"]

    def _hermes_executable(self) -> str:
        for path in self._candidate_executables():
            if os.path.exists(path):
                return path
        return "hermes"
    
    def name(self) -> str:
        return "hermes"
    
    def search_web(self, query: str) -> List[SearchResult]:
        # Will be implemented via hermes web_search tool
        # For MVP, delegate to execute_task
        prompt = f"Search the web for: {query}. Return top 5 results with title, URL, and snippet."
        result = self.execute_task(prompt)
        # Parse result into SearchResult list
        return [SearchResult(title="Search Result", url="", snippet=result)]
    
    def execute_task(self, prompt: str) -> str:
        """Run one bounded project action now and return its terminal text."""
        return self.chat(prompt, purpose="project")

    def _resolve_tools_for_purpose(self, purpose: str) -> str:
        """Resolve the toolset string for a given chat purpose.

        Uses environment variable overrides:
          PARTNER_HERMES_{PURPOSE}_TOOLS (e.g. PARTNER_HERMES_ACTION_TOOLS)
        Falls back to the default: "terminal,file,web"
        """
        import os
        env_key = f"PARTNER_HERMES_{purpose.upper()}_TOOLS"
        override = os.environ.get(env_key, "")
        if override:
            logger.debug("[HermesAdapter] using env override %s=%s for purpose=%s", env_key, override, purpose)
            return override
        return "terminal,file,web"

    def _add_purpose_flags(self, cmd: list[str], purpose: str) -> None:
        """Add purpose-specific CLI flags to cmd (used for Ollama fallback rebuild)."""
        if purpose == "classify":
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
        elif purpose == "interaction":
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
        elif purpose == "batch_plan":
            # batch_plan needs full toolset for planning, no -t flag
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
        elif purpose == "project":
            cmd.extend(["-t", self._resolve_tools_for_purpose("project"), "--ignore-rules"])
        elif purpose == "action":
            cmd.extend(["-t", self._resolve_tools_for_purpose("action"), "--ignore-rules"])
        elif purpose == "action_think":
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
        elif purpose == "report":
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
        elif purpose == "direct_reply":
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
            self._clear_session_id(purpose)
        elif purpose in ("approval_classify", "intent_classify", "routing_classify"):
            # Classification purposes: single-turn, no accumulated context
            cmd.extend(["--ignore-rules", "--max-turns", "1"])
            self._clear_session_id(purpose)  # Always fresh session for classifiers

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        """Chat via hermes subprocess."""
        import subprocess
        import time

        # Load timeout from external_calls.yaml config
        def _load_per_event_config(purpose: str) -> tuple[int | None, int]:
                """Load timeout and retries for a given purpose from external_calls config.

                Returns:
                    (timeout_sec: int|None, retries: int)
                """
                try:
                    import yaml
                    roots = (Path(self.workspace).resolve(), Path(self.workspace).resolve().parent.parent)
                    config = {}
                    for root in roots:
                        for name in ("config/external_calls.yaml", "external_calls.yaml"):
                            path = root / name
                            if path.is_file():
                                loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                                config = loaded if isinstance(loaded, dict) else {}
                                break
                        if config:
                            break
                    external = config.get("external_calls", {})
                    per_event = external.get("per_event", {})
                    event_map = {
                        "action": "agent_call",
                        "classify": "classify",
                        "interaction": "interaction",
                        "batch_plan": "batch_planner",
                        "project": "agent_call",
                        "action_think": "classify",
                        "direct_reply": "direct_reply",
                        "report": "report",
                        "focus_extract": "focus_extract",
                        "routing_classify": "focus_extract",
                        "approval_classify": "classify",
                        "intent_classify": "classify",
                    }
                    config_key = event_map.get(purpose)
                    if config_key and config_key in per_event:
                        ev_cfg = per_event[config_key]
                        raw_timeout = ev_cfg.get("timeout")
                        raw_retries = ev_cfg.get("retries")
                        timeout_sec = int(raw_timeout) if raw_timeout is not None else None
                        retries = int(raw_retries) if raw_retries is not None else 0
                        return timeout_sec, retries
                    # Fallback to global defaults
                    global_timeout = external.get("timeout")
                    global_retries = external.get("retries", 0)
                    timeout_sec = int(global_timeout) if global_timeout is not None else None
                    retries = int(global_retries) if global_retries is not None else 0
                    return timeout_sec, retries
                except Exception:
                    pass
                return None, 0

        cmd = [self._hermes_executable(), "chat", "-q", message, "-Q"]
        session_id = self._read_session_id(purpose)
        if session_id:
            cmd.extend(["--resume", session_id])
        if self.model:
            cmd.extend(["-m", self.model])
        if self.provider:
            cmd.extend(["--provider", self.provider])
        # Ollama routing for lightweight tasks — use configured model but with no agent tools
        _ollama_env = {}
        if purpose in ("classify", "action_think", "report"):
            _ollama_env["OPENAI_BASE_URL"] = "http://localhost:11434/v1"
            _ollama_env["OPENAI_API_KEY"] = "ollama"
            # Remove any purpose-specific model override — use the adapter's configured model
            # (set by self.model / self.provider above), just with restricted tools.
            # The old hardcoded -m qwen3.6:27b --provider ollama caused "context window
            # too small (32K vs 64K minimum)" errors. Let Hermes choose the right model.
        if purpose == "classify":
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
        elif purpose == "interaction":
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
        elif purpose == "batch_plan":
            # Batch planner needs lightweight single-turn, no tools
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
        elif purpose == "project":
            # project 需要 terminal/file/web 工具来实际执行代码和操作文件
            cmd.extend(["-t", self._resolve_tools_for_purpose("project"), "--ignore-rules"])
        elif purpose == "action":
            # action event 也需要真实工具，但不能继承长期 project 的超长超时。
            cmd.extend(["-t", self._resolve_tools_for_purpose("action"), "--ignore-rules"])
        elif purpose == "action_think":
            # Thinking-only events should not start terminal/file/web tool chains.
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
        elif purpose == "report":
            # Report: lightweight single-turn, no tools
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
        elif purpose in ("focus_extract", "routing_classify"):
            # Lightweight single-turn, no tools — faster startup
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
            # Clear any stale session to avoid resumption overhead on new extraction
            self._clear_session_id(purpose)
        elif purpose == "direct_reply":
            # Fast path: two turns for: propose tool call -> execute -> respond
            cmd.extend(["-t", "terminal,file,web", "--ignore-rules", "--max-turns", "2"])
            # Clear any stale session to avoid resumption overhead
            self._clear_session_id(purpose)
            # Force native Hermes home for web search capabilities
            import os as _os
            _os.environ.setdefault("PARTNER_HERMES_USE_NATIVE_HOME", "true")
            del _os

        # Always pass model flag explicitly to avoid default model confusion
        model = self._resolve_model()
        if model:
            has_model = any(cmd[i] == "-m" for i in range(len(cmd) - 1))
            if not has_model:
                cmd.extend(["-m", model])

        timeout_sec, cfg_retries = _load_per_event_config(purpose)
        max_retries = cfg_retries if timeout_sec is not None else 2
        if timeout_sec is None:
            # Fallback to env vars (preserving backward compatibility)
            if purpose == "classify":
                timeout_sec = _env_optional_timeout("PARTNER_CLASSIFY_TIMEOUT_SEC", None)
                max_retries = 0
            elif purpose == "interaction":
                timeout_sec = _env_optional_timeout("PARTNER_INTERACTION_TIMEOUT_SEC", None)
                max_retries = 0
            elif purpose == "project":
                timeout_sec = _project_timeout_sec(self.workspace)
                max_retries = 0
            elif purpose == "action":
                timeout_sec = _env_optional_timeout("PARTNER_ACTION_AGENT_TIMEOUT_SEC", None)
                max_retries = 0
            elif purpose == "action_think":
                timeout_sec = _env_optional_timeout("PARTNER_ACTION_THINK_TIMEOUT_SEC", None)
                max_retries = 0
            elif purpose == "report":
                timeout_sec = _env_optional_timeout("PARTNER_REPORT_TIMEOUT_SEC", None)
                max_retries = 0
            elif purpose in ("focus_extract", "routing_classify"):
                timeout_sec = 120
                max_retries = 1
        else:
            # Use retries from config (already set above)
            pass

        logger.info("[HermesAdapter] chat purpose=%s timeout_sec=%s max_retries=%s", purpose, timeout_sec, max_retries)

        # Try DirectAPI first — bypasses hermes subprocess PIPE deadlock on WSL
        try:
            from .direct_api import chat as direct_chat, get_last_usage
            t = timeout_sec or 60
            # Cognitive Event prompts routinely include a bounded project and
            # memory snapshot.  Reasoning models can spend the old 4096-token
            # default entirely inside <think> and return no final JSON even
            # though the provider reports a successful response.  Preserve an
            # explicit caller limit, otherwise leave enough room for both the
            # internal reasoning and the requested structured terminal.
            direct_max_tokens = max_tokens or _env_int(
                "PARTNER_COGNITIVE_MAX_TOKENS", 8192
            )
            result = direct_chat(
                message, max_tokens=direct_max_tokens, purpose=purpose,
                timeout=t, workspace=self.workspace,
            )
            if result:
                self.last_usage = get_last_usage()
                logger.info("[HermesAdapter] DirectAPI OK for purpose=%s (%d chars)", purpose, len(result))
                return result
        except Exception:
            pass

        for attempt in range(max_retries + 1):
            started_at = time.time()
            try:
                _env = self._build_hermes_env()
                if _ollama_env:
                    _env.update(_ollama_env)
                    # Also update PATH for ollama binary
                    _ollama_bin = os.path.dirname(self._hermes_executable())
                    _env["PATH"] = _ollama_bin + os.pathsep + _env.get("PATH", "")
                run_kwargs = {
                    "args": cmd,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "cwd": os.makedirs(os.path.join(self.workspace, "system", "hermes_work"), exist_ok=True) or os.path.join(self.workspace, "system", "hermes_work"),
                    "env": _env,
                    "creationflags": _NTFLAGS,
                }
                if timeout_sec is not None:
                    run_kwargs["timeout"] = timeout_sec
                result = _run_subprocess_tree(run_kwargs)
                out = result.stdout.strip()
                err = (result.stderr or "").strip()
                # Filter Hermes CLI internal timeout/denial messages from stdout
                if out:
                    out = re.sub(
                        r"(?im)^.*⏳?\s*Timeout\s*[—–-]\s*denying command.*$\n?",
                        "", out
                    ).strip()
                    out = re.sub(
                        r"(?im)^.*⚠️?\s*Normalized model\s+.*to\s+.*for\s+.*$\n?",
                        "", out
                    ).strip()
                    out = re.sub(
                        r"(?im)^.*Reached maximum iterations.*$\n?",
                        "", out
                    ).strip()
                elapsed_ms = int((time.time() - started_at) * 1000)
                combined = out  # no longer merge stderr

                # DEBUG: capture stderr when subprocess fails
                if result.returncode != 0 or not out:
                    import os as _debug_os
                    _debug_path = _debug_os.path.join(self.workspace, "system", "hermes_work", ".last_crash_stderr.txt")
                    try:
                        with open(_debug_path, "w", encoding="utf-8") as _debug_f:
                            _debug_f.write(f"returncode={result.returncode}\nout_len={len(out)}\nerr_len={len(err)}\n")
                            _debug_f.write(f"cmd={' '.join(cmd)[:2000]}\n")
                            _debug_f.write(f"--- STDOUT ---\n{out[:2000]}\n--- STDERR ---\n{err[:2000]}\n")
                    except Exception:
                        pass
                    del _debug_os, _debug_path

                # Handle stderr separately — log filtered warnings, don't mix into combined
                if err:
                    filtered_err = re.sub(
                        r"(?im)^.*⚠️?\s*Normalized model\s+.*to\s+.*for\s+.*$\n?", "", err
                    ).strip()
                    if filtered_err:
                        logger.warning(
                            "[HermesAdapter] stderr from hermes subprocess: %s",
                            filtered_err[:500],
                        )
                new_session_id = self._extract_session_id(combined) or session_id
                context_tokens_reported = self._extract_context_tokens(combined)
                if result.returncode == 0 and new_session_id:
                    self._write_session_id(purpose, new_session_id)
                    session_uses = self._bump_session_uses(purpose)
                    if context_tokens_reported and context_tokens_reported > self._max_resume_context_tokens():
                        self._clear_session_id(purpose)
                        logger.info(
                            f"Hermes session for purpose={purpose} reset after "
                            f"context reached {context_tokens_reported} tokens"
                        )
                    elif session_uses and session_uses >= self._max_resume_uses():
                        self._clear_session_id(purpose)
                        logger.info(
                            f"Hermes session for purpose={purpose} reset after "
                            f"{session_uses} resumed calls"
                        )
                elif result.returncode != 0 and session_id and re.search(r"invalid session|not found|no such session", combined, re.I):
                    self._clear_session_id(purpose)
                prompt_tokens_est = self._estimate_tokens(message)
                completion_tokens_est = self._estimate_tokens(out)
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": attempt + 1,
                    "purpose": purpose,
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": elapsed_ms,
                    "returncode": result.returncode,
                    "status": "ok" if result.returncode == 0 and out else "failed",
                    "model": self.model,
                    "provider": self.provider,
                    "message_chars": len(message),
                    "prompt_tokens_est": prompt_tokens_est,
                    "completion_tokens_est": completion_tokens_est,
                    "total_tokens_est": prompt_tokens_est + completion_tokens_est,
                    "context_tokens_reported": context_tokens_reported,
                    "session_id": new_session_id,
                    "resumed_session": bool(session_id),
                    "stdout_preview": out[:500],
                    "stderr_preview": err[:500],
                    "message_preview": message[:500],
                })

                # Success
                if result.returncode == 0 and out:
                    return self._strip_session_noise(out) or out
                # Success with empty stdout — check stderr for useful content
                if result.returncode == 0 and not out and err:
                    stripped_err = self._strip_session_noise(err)
                    if stripped_err and 'Traceback' not in stripped_err and 'KeyboardInterrupt' not in stripped_err:
                        return stripped_err

                # Ollama fallback: if Ollama-routed call failed, retry without Ollama (using default API)
                if _ollama_env and result.returncode != 0 and not (out and self._strip_session_noise(out)):
                    logger.warning("[HermesAdapter] Ollama call failed (rc=%s), falling back to default API for purpose=%s",
                                   result.returncode, purpose)
                    # Rebuild cmd without Ollama routing
                    fallback_cmd = [self._hermes_executable(), "chat", "-q", message, "-Q"]
                    if self.model:
                        fallback_cmd.extend(["-m", self.model])
                    if self.provider:
                        fallback_cmd.extend(["--provider", self.provider])
                    # Re-apply purpose-specific flags
                    _add_purpose_flags(fallback_cmd, purpose)
                    fallback_env = self._build_hermes_env()
                    run_kwargs["args"] = fallback_cmd
                    run_kwargs["env"] = fallback_env
                    result = _run_subprocess_tree(run_kwargs)
                    out = result.stdout.strip()
                    err = (result.stderr or "").strip()
                    if result.returncode == 0 and out:
                        return self._strip_session_noise(out) or out
                    logger.warning("[HermesAdapter] API fallback also failed for purpose=%s", purpose)

                # Check for 429 rate limit in stdout OR stderr
                if "429" in combined or "Too many requests" in combined:
                    if attempt < max_retries:
                        wait = 15 * (attempt + 1)
                        logger.warning(f"Rate limited (429), retry {attempt+1}/{max_retries} in {wait}s")
                        time.sleep(wait)
                        continue
                    return USER_FRIENDLY_PROGRESS_REPLY

                # Check for other API failures in stdout
                if "API call failed" in out:
                    if attempt < max_retries:
                        wait = 10 * (attempt + 1)
                        logger.warning(f"API failed, retry {attempt+1}/{max_retries} in {wait}s")
                        time.sleep(wait)
                        continue
                    return USER_FRIENDLY_PROGRESS_REPLY

                if result.returncode != 0:
                    logger.warning(f"hermes chat exit {result.returncode}: {combined[:200]}")
                    if attempt < max_retries:
                        time.sleep(5)
                        continue

                return self._strip_session_noise(out) or USER_FRIENDLY_PROGRESS_REPLY

            except subprocess.TimeoutExpired:
                killed_tools = _cleanup_workspace_tool_processes(self.workspace)
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": attempt + 1,
                    "purpose": purpose,
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "returncode": None,
                    "status": "timeout",
                    "model": self.model,
                    "provider": self.provider,
                    "message_chars": len(message),
                    "prompt_tokens_est": self._estimate_tokens(message),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(message),
                    "session_id": session_id,
                    "resumed_session": bool(session_id),
                    "message_preview": message[:500],
                    "error": f"workspace_tool_processes_killed={killed_tools}" if killed_tools else "",
                })
                logger.warning(f"hermes chat timeout ({timeout_sec}s), attempt {attempt+1}/{max_retries+1}")
                if attempt < max_retries:
                    continue
                return USER_FRIENDLY_PROGRESS_REPLY
            except FileNotFoundError:
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": attempt + 1,
                    "purpose": purpose,
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "returncode": None,
                    "status": "backend_not_available",
                    "model": self.model,
                    "provider": self.provider,
                    "message_chars": len(message),
                    "prompt_tokens_est": self._estimate_tokens(message),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(message),
                    "session_id": session_id,
                    "resumed_session": bool(session_id),
                    "error": "hermes executable not found",
                    "message_preview": message[:500],
                })
                return USER_FRIENDLY_PROGRESS_REPLY
            except Exception as e:
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": attempt + 1,
                    "purpose": purpose,
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "returncode": None,
                    "status": "exception",
                    "model": self.model,
                    "provider": self.provider,
                    "message_chars": len(message),
                    "prompt_tokens_est": self._estimate_tokens(message),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(message),
                    "session_id": session_id,
                    "resumed_session": bool(session_id),
                    "error": str(e),
                    "message_preview": message[:500],
                })
                logger.warning(f"hermes chat exception: {e}")
                return USER_FRIENDLY_PROGRESS_REPLY

        return USER_FRIENDLY_PROGRESS_REPLY

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        """图片分析：优先直连 qwen VL（workspace config/api.json），失败回退 Hermes CLI 多模态。"""
        import subprocess
        import time

        valid = [p for p in (image_paths or []) if p and os.path.exists(p)]
        if not valid:
            return USER_FRIENDLY_PROGRESS_REPLY

        max_images = 8
        selected = valid[:max_images]
        outputs: list[str] = []

        # 优先 qwen VL 直连（用户在 api.json 中管理的图片模型）
        qwen_cfg = _load_qwen_vision_cfg(self.workspace)
        if qwen_cfg.get("api_key") and qwen_cfg.get("model"):
            try:
                outputs = self._chat_with_images_qwen(message, selected, qwen_cfg, max_tokens)
            except Exception as exc:
                logger.warning(f"[VISION] qwen vision backend failed: {exc}")
                outputs = []
            if outputs:
                return "\n\n".join(outputs).strip()
            logger.warning("[VISION] qwen vision returned nothing, falling back to hermes CLI")

        outputs = []
        for idx, image_path in enumerate(selected, start=1):
            prompt = (
                f"{message}\n\n"
                f"这是第 {idx}/{len(selected)} 张图片或长截图切片。请读取图片中的文字和视觉信息，"
                "不要编造看不见的内容。"
            )
            cmd = [self._hermes_executable(), "chat", "-q", prompt, "--image", image_path, "-Q"]
            if self.model:
                cmd.extend(["-m", self.model])
            if self.provider:
                cmd.extend(["--provider", self.provider])
            cmd.extend(["-t", "", "--ignore-rules", "--max-turns", "1"])
            timeout_sec = None
            started_at = time.time()
            try:
                run_kwargs = {
                    "args": cmd,
                    "capture_output": True,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "cwd": os.path.join(self.workspace, "system", "hermes_work"),
                    "env": self._build_hermes_env(),
                    "creationflags": _NTFLAGS,
                }
                if timeout_sec is not None:
                    run_kwargs["timeout"] = timeout_sec
                result = subprocess.run(**run_kwargs)
                out = self._strip_session_noise((result.stdout or "").strip())
                out = re.sub(r"(?im)^\s*⚠️?\s*Reached maximum iterations.*(?:\n|$)", "", out).strip()
                err = (result.stderr or "").strip()
                elapsed_ms = int((time.time() - started_at) * 1000)
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": 1,
                    "purpose": purpose,
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": elapsed_ms,
                    "returncode": result.returncode,
                    "status": "ok" if result.returncode == 0 and out else "failed",
                    "model": self.model,
                    "provider": self.provider,
                    "message_chars": len(prompt),
                    "prompt_tokens_est": self._estimate_tokens(prompt),
                    "completion_tokens_est": self._estimate_tokens(out),
                    "total_tokens_est": self._estimate_tokens(prompt) + self._estimate_tokens(out),
                    "stdout_preview": out[:500],
                    "stderr_preview": err[:500],
                    "message_preview": prompt[:500],
                    "image_path": image_path,
                })
                if result.returncode == 0 and out:
                    outputs.append(f"## 图片{idx}\n{out}")
            except Exception as exc:
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": 1,
                    "purpose": purpose,
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "returncode": None,
                    "status": "exception",
                    "model": self.model,
                    "provider": self.provider,
                    "message_chars": len(prompt),
                    "prompt_tokens_est": self._estimate_tokens(prompt),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(prompt),
                    "error": str(exc),
                    "message_preview": prompt[:500],
                    "image_path": image_path,
                })
        return "\n\n".join(outputs).strip() or USER_FRIENDLY_PROGRESS_REPLY


    def _chat_with_images_qwen(
        self,
        message: str,
        selected: list[str],
        cfg: dict,
        max_tokens: int = None,
    ) -> list[str]:
        """直连阿里云百炼 qwen VL（OpenAI 兼容端点），逐张分析图片。

        单张失败即返回空列表，由调用方整体回退到 Hermes CLI 多模态。
        """
        import urllib.error
        import urllib.request
        import io
        from PIL import Image

        outputs: list[str] = []
        base = (cfg.get("base_url") or "").rstrip("/")
        model = cfg.get("model") or ""
        headers = {
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        }
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for idx, image_path in enumerate(selected, start=1):
            try:
                # 统一缩放到 1200 内（dashscope 限制 ≤8000x8000，实测 1200 宽稳定）
                im = Image.open(image_path)
                w, h = im.size
                scale = min(1.0, 1200 / max(w, h))
                if scale < 1.0:
                    im = im.resize((int(w * scale), int(h * scale)))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, format="JPEG", quality=85)
                b64 = base64.b64encode(buf.getvalue()).decode()
            except Exception as exc:
                logger.warning(f"[VISION] qwen image prepare failed for {image_path}: {exc}")
                return []
            prompt = (
                f"{message}\n\n"
                f"这是第 {idx}/{len(selected)} 张图片或长截图切片。请读取图片中的文字和视觉信息，"
                "不要编造看不见的内容。"
            )
            # (2026-10-19) 本地 ollama 视觉（_load_qwen_vision_cfg 返回
            # api_key="ollama-local"）：qwen3-vl:30b 必须走原生 /api/chat，
            # 图片用 images:[base64]，顶层 think:false 关思考——OpenAI 兼容
            # /v1/chat/completions 在 0.40.6 下关不掉 qwen3 thinking（实测
            # content 空、仅 reasoning）。
            _is_ollama_vision = (str(qwen_cfg.get("api_key") or "") == "ollama-local")
            if _is_ollama_vision:
                payload = {
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": prompt,
                        "images": [b64],
                    }],
                    "num_predict": max_tokens or 2048,
                    "temperature": 0.1,
                    "stream": False,
                    "think": False,
                }
                url = f"{base}/api/chat"
            else:
                payload = {
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                            {"type": "text", "text": prompt},
                        ],
                    }],
                    "max_tokens": max_tokens or 2048,
                    "temperature": 0.1,
                    "stream": False,
                }
                url = f"{base}/chat/completions"
            started_at = time.time()
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                resp = opener.open(req, timeout=180)
                data = json.loads(resp.read().decode("utf-8"))
                if _is_ollama_vision:
                    content = str((data.get("message") or {}).get("content") or "").strip()
                else:
                    content = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()
                elapsed_ms = int((time.time() - started_at) * 1000)
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": 1,
                    "purpose": "vision",
                    "timeout_sec": 120,
                    "elapsed_ms": elapsed_ms,
                    "returncode": 200,
                    "status": "ok" if content else "failed",
                    "model": model,
                    "provider": "qwen",
                    "message_chars": len(prompt),
                    "prompt_tokens_est": self._estimate_tokens(prompt),
                    "completion_tokens_est": self._estimate_tokens(content),
                    "total_tokens_est": self._estimate_tokens(prompt) + self._estimate_tokens(content),
                    "stdout_preview": content[:500],
                    "stderr_preview": "",
                    "message_preview": prompt[:500],
                    "image_path": image_path,
                })
                if content:
                    outputs.append(f"## 图片{idx}\n{content}")
                    try:
                        from ..api_log import append_api_call
                        append_api_call("qwen", model=model, base_url=base, purpose="vision",
                                        status="ok", elapsed_ms=elapsed_ms,
                                        prompt_chars=len(prompt), response_chars=len(content),
                                        prompt_tokens=int((data.get('usage') or {}).get('prompt_tokens') or 0),
                                        completion_tokens=int((data.get('usage') or {}).get('completion_tokens') or 0),
                                        total_tokens=int((data.get('usage') or {}).get('total_tokens') or 0),
                                        workspace_root=_workspace_root_from_path(self.workspace),
                                        instance=getattr(self,'instance_id','') or os.path.basename(self.workspace.rstrip("/")),
                                        task_id=getattr(self,'task_id',''), project_id=getattr(self,'project_id',''), event_type=getattr(self,'event_type','vision'))
                    except Exception:
                        pass
                else:
                    return []
            except Exception as exc:
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "attempt": 1,
                    "purpose": "vision",
                    "timeout_sec": 120,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "returncode": None,
                    "status": "failed",
                    "model": model,
                    "provider": "qwen",
                    "message_chars": len(prompt),
                    "prompt_tokens_est": self._estimate_tokens(prompt),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(prompt),
                    "error": str(exc),
                    "message_preview": prompt[:500],
                    "image_path": image_path,
                })
                logger.warning(f"[VISION] qwen image {idx} failed: {exc}")
                try:
                    from ..api_log import append_api_call
                    append_api_call("qwen", model=model, base_url=base, purpose="vision",
                                    status="failed", error=str(exc),
                                    elapsed_ms=int((time.time() - started_at) * 1000),
                                    prompt_chars=len(prompt),
                                    workspace_root=_workspace_root_from_path(self.workspace),
                                    instance=getattr(self,'instance_id','') or os.path.basename(self.workspace.rstrip("/")),
                                    task_id=getattr(self,'task_id',''), project_id=getattr(self,'project_id',''), event_type=getattr(self,'event_type','vision'))
                except Exception:
                    pass
                return []
        return outputs



class CustomEndpointHermesAdapter(HermesAdapter):
    """Hermes adapter pinned to an OpenAI-compatible endpoint.

    Hermes reads custom provider base_url/api_key from config.yaml.  This
    adapter patches the per-instance Hermes home before each call so the
    caller can safely switch a single instance to a local/remote Ollama
    endpoint without changing the user's global Hermes config.
    """

    def __init__(
        self,
        workspace_path: str,
        model: Optional[str] = None,
        provider: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: str = "ollama",
    ):
        super().__init__(workspace_path, model=model, provider=provider or "custom")
        self.base_url = (base_url or os.getenv("PARTNER_DYNAMIC_OLLAMA_BASE_URL") or "").rstrip("/")
        self.api_key = api_key or "ollama"

    def _build_hermes_env(self) -> dict:
        env = super()._build_hermes_env()
        if self.base_url:
            self._patch_hermes_config(
                os.path.join(self.workspace, "system", "hermes_home"),
                model=self.model or "",
                provider=self.provider or "custom",
                base_url=self.base_url,
                api_key=self.api_key,
            )
        return env

    @staticmethod
    def _patch_hermes_config(
        hermes_home: str,
        model: str,
        provider: str,
        base_url: str,
        api_key: str,
    ) -> None:
        os.makedirs(hermes_home, exist_ok=True)
        path = os.path.join(hermes_home, "config.yaml")
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                text = ""
        else:
            text = ""

        lines = text.splitlines()
        out = []
        in_model = False
        saw_model = saw_default = saw_provider = saw_base = saw_key = False
        for line in lines:
            stripped = line.strip()
            top_level = line and not line.startswith((" ", "\t"))
            if top_level and stripped == "model:":
                in_model = True
                saw_model = True
                out.append(line)
                continue
            if in_model and top_level and stripped != "model:":
                if not saw_default:
                    out.append(f"  default: {model}")
                if not saw_provider:
                    out.append(f"  provider: {provider}")
                if not saw_base:
                    out.append(f"  base_url: {base_url}")
                if not saw_key:
                    out.append(f"  api_key: {api_key}")
                in_model = False
            if in_model and line.startswith("  "):
                key = stripped.split(":", 1)[0]
                if key == "default":
                    out.append(f"  default: {model}")
                    saw_default = True
                    continue
                if key == "provider":
                    out.append(f"  provider: {provider}")
                    saw_provider = True
                    continue
                if key == "base_url":
                    out.append(f"  base_url: {base_url}")
                    saw_base = True
                    continue
                if key == "api_key":
                    out.append(f"  api_key: {api_key}")
                    saw_key = True
                    continue
            out.append(line)

        if in_model:
            if not saw_default:
                out.append(f"  default: {model}")
            if not saw_provider:
                out.append(f"  provider: {provider}")
            if not saw_base:
                out.append(f"  base_url: {base_url}")
            if not saw_key:
                out.append(f"  api_key: {api_key}")
        if not saw_model:
            out = [
                "model:",
                f"  default: {model}",
                f"  provider: {provider}",
                f"  base_url: {base_url}",
                f"  api_key: {api_key}",
                *out,
            ]
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(out).rstrip() + "\n")
        except OSError as exc:
            logger.warning(f"failed to patch Hermes custom endpoint config: {exc}")


class DynamicOllamaProjectAdapter(AgentAdapter):
    """Use Ollama for configured lightweight/project work when responsive.

    Selection is intentionally based on a small real completion rather than
    only static GPU numbers.  If a remote server is busy and Ollama falls back
    to CPU, the probe times out and the project run falls back to the primary
    API-backed agent.
    """

    def __init__(self, primary: AgentAdapter, workspace_path: str):
        self.primary = primary
        self.workspace = workspace_path
        config = _load_agent_config(workspace_path).get("dynamic_ollama", {})
        if not isinstance(config, dict):
            config = {}
        self.base_url = _env_or_config(
            "PARTNER_DYNAMIC_OLLAMA_BASE_URL",
            config,
            "base_url",
            "",
        ).rstrip("/")
        self.candidates = [
            m.strip()
            for m in _env_or_config(
                "PARTNER_DYNAMIC_OLLAMA_MODELS",
                config,
                "models",
                "",  # (问题53) 零硬编码：模型列表一律来自 env/config
            ).split(",")
            if m.strip()
        ]
        self.probe_timeout_sec = float(
            _env_or_config("PARTNER_DYNAMIC_OLLAMA_PROBE_TIMEOUT_SEC", config, "probe_timeout_sec", "20")
        )
        self.unavailable_cooldown_sec = int(
            _env_or_config("PARTNER_DYNAMIC_OLLAMA_COOLDOWN_SEC", config, "cooldown_sec", "300")
        )
        self._unavailable_until = 0.0

    def name(self) -> str:
        return f"{self.primary.name()}+dynamic_ollama"

    def search_web(self, query: str) -> List[SearchResult]:
        return self.primary.search_web(query)

    def execute_task(self, prompt: str) -> str:
        return self.chat(prompt, purpose="project")

    def _status_path(self) -> str:
        state_dir = os.path.join(self.workspace, "state")
        os.makedirs(state_dir, exist_ok=True)
        return os.path.join(state_dir, "dynamic_ollama_status.json")

    def _write_status(self, payload: dict) -> None:
        try:
            payload = {"ts": datetime.now().isoformat(), **payload}
            with open(self._status_path(), "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            _refresh_runtime_cost_summary(self.workspace)
        except Exception as exc:
            logger.debug(f"failed to write dynamic Ollama status: {exc}")

    @staticmethod
    def _api_root(base_url: str) -> str:
        return base_url[:-3] if base_url.endswith("/v1") else base_url

    def _available_models(self) -> set:
        import urllib.request

        tags_url = self._api_root(self.base_url) + "/api/tags"
        with urllib.request.urlopen(tags_url, timeout=self.probe_timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {
            item.get("name") or item.get("model")
            for item in data.get("models", [])
            if item.get("name") or item.get("model")
        }

    def _probe_model(self, model: str) -> tuple[bool, str]:
        import time
        import urllib.error
        import urllib.request

        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "只回复 OK"}],
            "stream": False,
            "temperature": 0,
            "max_tokens": 4,
        }
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer ollama"},
            method="POST",
        )
        started = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.probe_timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            reply = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            elapsed_ms = int((time.time() - started) * 1000)
            if reply.strip():
                return True, f"probe_ok:{elapsed_ms}ms"
            return False, "empty_probe_reply"
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
            return False, f"{type(exc).__name__}: {str(exc)[:160]}"

    def _select_model(self, purpose: str = "project") -> Optional[str]:
        try:
            from ..ollama_pool import select_ollama

            selected = select_ollama(self.workspace, purpose)
            if selected:
                self.base_url = selected.api_base_url
                self._write_status({
                    "selected": selected.model,
                    "endpoint": selected.name,
                    "fallback": "",
                    "reason": selected.reason,
                    "base_url": selected.api_base_url,
                    "mode": selected.mode,
                    "purpose": purpose,
                })
                return selected.model
        except Exception as exc:
            logger.debug(f"ollama pool selection failed for {purpose}: {exc}")

        import time

        if not self.base_url or not self.candidates:
            self._write_status({
                "selected": "",
                "fallback": "primary_agent",
                "reason": "dynamic Ollama not configured",
                "base_url": self.base_url,
                "candidates": self.candidates,
            })
            return None
        now = time.time()
        if now < self._unavailable_until:
            self._write_status({
                "selected": "",
                "fallback": "primary_agent",
                "reason": "cooldown_after_unavailable",
                "base_url": self.base_url,
                "candidates": self.candidates,
            })
            return None
        try:
            available = self._available_models()
        except Exception as exc:
            self._unavailable_until = now + self.unavailable_cooldown_sec
            self._write_status({
                "selected": "",
                "fallback": "primary_agent",
                "reason": f"model_list_failed: {str(exc)[:160]}",
                "base_url": self.base_url,
                "candidates": self.candidates,
            })
            return None

        probe_results = []
        for model in self.candidates:
            if model not in available:
                probe_results.append({"model": model, "ok": False, "reason": "model_not_installed"})
                continue
            ok, reason = self._probe_model(model)
            probe_results.append({"model": model, "ok": ok, "reason": reason})
            if ok:
                self._write_status({
                    "selected": model,
                    "fallback": "",
                    "reason": reason,
                    "base_url": self.base_url,
                    "candidates": self.candidates,
                    "probe_results": probe_results,
                })
                return model

        self._unavailable_until = now + self.unavailable_cooldown_sec
        self._write_status({
            "selected": "",
            "fallback": "primary_agent",
            "reason": "all_candidates_unresponsive_or_missing",
            "base_url": self.base_url,
            "candidates": self.candidates,
            "probe_results": probe_results,
        })
        return None

    def _event_execution_profile(self, message: str) -> dict:
        text = message or ""
        event_type = ""
        match = re.search(r"(?m)^event_type[：:]\s*([A-Za-z0-9_.-]+)\s*$", text)
        if match:
            event_type = match.group(1).strip()
        heavy_events = {
            "data_fetch",
            "data_analysis",
            "visualization",
            "artifact_build",
            "pdf_report",
            "web_search",
            "web_capture",
            "project",
            "content_digest",
            "literature_review",
        }
        input_chars = len(text)
        if event_type in heavy_events or input_chars > 7000:
            return {
                "try_ollama": False,
                "event_type": event_type,
                "difficulty": "heavy",
                "reason": "event_or_large_context",
                "input_chars": input_chars,
            }
        if event_type:
            return {
                "try_ollama": False,
                "event_type": event_type,
                "difficulty": "event",
                "reason": "event_execution_requires_primary",
                "input_chars": input_chars,
            }
        return {
            "try_ollama": input_chars <= 1200,
            "event_type": event_type,
            "difficulty": "simple" if input_chars <= 1200 else "non_event_long",
            "reason": "simple_direct_reply" if input_chars <= 1200 else "long_reply_requires_primary",
            "input_chars": input_chars,
        }

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        profile = self._event_execution_profile(message)
        if purpose not in {"chat", "interaction"}:
            self._write_status({
                "selected": "",
                "fallback": "primary_agent",
                "reason": "ollama_only_simple_direct_reply",
                "purpose": purpose,
                "event_type": profile.get("event_type", ""),
                "difficulty": profile.get("difficulty", ""),
                "input_chars": profile.get("input_chars", 0),
            })
            return self.primary.chat(message, max_tokens=max_tokens, purpose=purpose)
        if not profile.get("try_ollama"):
            self._write_status({
                "selected": "",
                "fallback": "primary_agent",
                "reason": f"event_policy:{profile.get('reason')}",
                "purpose": purpose,
                "event_type": profile.get("event_type", ""),
                "difficulty": profile.get("difficulty", ""),
                "input_chars": profile.get("input_chars", 0),
            })
            return self.primary.chat(message, max_tokens=max_tokens, purpose=purpose)
        selected = self._select_model(purpose)
        if selected:
            local = CustomEndpointHermesAdapter(
                self.workspace,
                model=selected,
                provider="custom",
                base_url=self.base_url,
                api_key="ollama",
            )
            reply = local.chat(message, max_tokens=max_tokens, purpose=purpose)
            if reply and reply != USER_FRIENDLY_PROGRESS_REPLY:
                return reply
        return self.primary.chat(message, max_tokens=max_tokens, purpose=purpose)

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        # Vision support depends on model capabilities.  Use the primary
        # backend by default; HybridLiteAdapter may try Ollama vision first.
        return self.primary.chat_with_images(message, image_paths, max_tokens=max_tokens, purpose=purpose)


class CodexAdapter(AgentAdapter):
    """Adapter for OpenAI Codex CLI."""

    def __init__(self, workspace_path: str, model: Optional[str] = None,
                 provider: Optional[str] = None):
        self.workspace = workspace_path
        self.model = model
        self.provider = provider

    def _log_chat_attempt(self, payload: dict):
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "codex_chat.jsonl")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.warning(f"failed to write Codex chat log: {exc}")
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "agent_runs.jsonl")
            row = {
                "ts": payload.get("ts") or datetime.now().isoformat(),
                "backend": "codex",
                "purpose": payload.get("purpose", ""),
                "status": payload.get("status") or ("ok" if payload.get("returncode") == 0 else "failed"),
                "elapsed_ms": payload.get("elapsed_ms"),
                "timeout_sec": payload.get("timeout_sec"),
                "returncode": payload.get("returncode"),
                "model": payload.get("model"),
                "provider": payload.get("provider"),
                "message_chars": payload.get("message_chars"),
                "prompt_tokens_est": payload.get("prompt_tokens_est"),
                "completion_tokens_est": payload.get("completion_tokens_est"),
                "total_tokens_est": payload.get("total_tokens_est"),
                "stdout_preview": payload.get("stdout_preview", ""),
                "stderr_preview": payload.get("stderr_preview", ""),
                "error": payload.get("error", ""),
            }
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            _refresh_runtime_cost_summary(self.workspace)
        except Exception as exc:
            logger.warning(f"failed to write agent run log: {exc}")

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        if not text:
            return 0
        return max(1, int(len(text) / 2.2))

    def name(self) -> str:
        return "codex"

    @staticmethod
    def detect_installation() -> dict:
        executable = shutil.which("codex")
        candidates = []
        home = os.path.expanduser("~")
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                os.path.join(appdata, "npm", "codex.cmd"),
                os.path.join(appdata, "npm", "codex.ps1"),
                os.path.join(appdata, "npm", "codex"),
                os.path.join(localappdata, "Programs", "Codex", "codex.exe"),
                os.path.join(home, ".local", "bin", "codex"),
                os.path.join(home, ".npm-global", "bin", "codex"),
                "/usr/local/bin/codex",
                "/usr/bin/codex",
            ]
        )
        if not executable:
            executable = next((p for p in candidates if p and os.path.exists(os.path.expandvars(p))), "")
        info = {"available": bool(executable), "path": executable or "", "version": "", "issues": []}
        if executable:
            try:
                result = subprocess.run(
                    [executable, "--version"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=_NTFLAGS,
                )
                info["version"] = (result.stdout or result.stderr or "").strip().splitlines()[0].strip()
                if result.returncode != 0:
                    info["issues"].append(f"version check exited {result.returncode}")
            except Exception as exc:
                info["issues"].append(str(exc))
        return info

    @classmethod
    def is_available(cls) -> bool:
        return bool(cls.detect_installation().get("available"))

    def search_web(self, query: str) -> List[SearchResult]:
        prompt = (
            f"Search the web for: {query}\n"
            f"Return up to 5 items in plain text, each item on one line as:\n"
            f"title | url | snippet"
        )
        result = self.execute_task(prompt)
        rows = []
        for line in (result or "").splitlines():
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 3:
                rows.append(SearchResult(title=parts[0], url=parts[1], snippet=" | ".join(parts[2:])))
            if len(rows) >= 5:
                break
        snippet = (result or "").strip()
        if len(snippet) > 200:
            snippet = snippet[:199].rstrip() + "…"
        return rows or [SearchResult(title="Search Result", url="", snippet=snippet)]

    def execute_task(self, prompt: str) -> str:
        return self.chat(prompt, purpose="project")

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        import subprocess
        import tempfile
        import time

        timeout_sec = None
        if purpose == "classify":
            timeout_sec = _agent_optional_timeout(self.workspace, "PARTNER_CLASSIFY_TIMEOUT_SEC", "classify_timeout_sec", 90)
        elif purpose == "interaction":
            timeout_sec = _env_optional_timeout("PARTNER_INTERACTION_TIMEOUT_SEC", None)
        elif purpose == "project":
            timeout_sec = _project_timeout_sec(self.workspace)
        elif purpose == "report":
            timeout_sec = _env_optional_timeout("PARTNER_REPORT_TIMEOUT_SEC", None)

        out_dir = os.path.join(self.workspace, "99_temp")
        os.makedirs(out_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix="codex_last_", suffix=".txt", dir=out_dir, delete=False) as tf:
            output_path = tf.name

        executable = str(self.detect_installation().get("path") or "codex")
        cmd = [
            executable, "exec",
            "--skip-git-repo-check",
            "--color", "never",
            "--sandbox", "workspace-write",
            "--output-last-message", output_path,
            "-C", self.workspace,
        ]
        if self.model:
            cmd.extend(["-m", self.model])
        if purpose == "classify":
            cmd.extend(["-c", "model_reasoning_effort=\"low\""])
        elif purpose == "report":
            cmd.extend(["-c", "model_reasoning_effort=\"low\""])
        elif purpose == "project":
            cmd.extend(["-c", "model_reasoning_effort=\"medium\""])
        cmd.append(message)

        started_at = time.time()
        try:
            run_kwargs = {
                "args": cmd,
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "cwd": self.workspace,
                "creationflags": _NTFLAGS,
                "stdin": subprocess.DEVNULL,
            }
            if timeout_sec is not None:
                run_kwargs["timeout"] = timeout_sec
            result = _run_subprocess_tree(run_kwargs)
            elapsed_ms = int((time.time() - started_at) * 1000)
            reply = ""
            if os.path.exists(output_path):
                try:
                    with open(output_path, "r", encoding="utf-8") as f:
                        reply = f.read().strip()
                except OSError:
                    reply = ""
            out = (result.stdout or "").strip()
            err = (result.stderr or "").strip()
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "timeout_sec": timeout_sec,
                "elapsed_ms": elapsed_ms,
                "returncode": result.returncode,
                "status": "ok" if result.returncode == 0 and reply else "failed",
                "model": self.model,
                "provider": self.provider,
                "message_chars": len(message),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": self._estimate_tokens(reply),
                "total_tokens_est": self._estimate_tokens(message) + self._estimate_tokens(reply),
                "stdout_preview": out[:500],
                "stderr_preview": err[:500],
                "reply_preview": reply[:500],
                "message_preview": message[:500],
            })
            if result.returncode == 0 and reply:
                return reply
            combined = f"{out}\n{err}\n{reply}".strip()
            if "429" in combined or "Too many requests" in combined:
                return USER_FRIENDLY_PROGRESS_REPLY
            return reply or USER_FRIENDLY_PROGRESS_REPLY
        except subprocess.TimeoutExpired:
            killed_tools = _cleanup_workspace_tool_processes(self.workspace)
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "timeout_sec": timeout_sec,
                "elapsed_ms": int((time.time() - started_at) * 1000),
                "returncode": None,
                "status": "timeout",
                "model": self.model,
                "provider": self.provider,
                "message_chars": len(message),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": 0,
                "total_tokens_est": self._estimate_tokens(message),
                "message_preview": message[:500],
                "error": f"workspace_tool_processes_killed={killed_tools}" if killed_tools else "",
            })
            logger.warning(f"codex exec timeout ({timeout_sec}s)")
            return USER_FRIENDLY_PROGRESS_REPLY
        except FileNotFoundError:
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "timeout_sec": timeout_sec,
                "elapsed_ms": int((time.time() - started_at) * 1000),
                "returncode": None,
                "status": "backend_not_available",
                "model": self.model,
                "provider": self.provider,
                "message_chars": len(message),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": 0,
                "total_tokens_est": self._estimate_tokens(message),
                "error": "codex executable not found",
                "message_preview": message[:500],
            })
            return USER_FRIENDLY_PROGRESS_REPLY
        except Exception as e:
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "timeout_sec": timeout_sec,
                "elapsed_ms": int((time.time() - started_at) * 1000),
                "returncode": None,
                "status": "exception",
                "model": self.model,
                "provider": self.provider,
                "message_chars": len(message),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": 0,
                "total_tokens_est": self._estimate_tokens(message),
                "status": "exception",
                "error": str(e),
                "message_preview": message[:500],
            })
            logger.warning(f"codex exec exception: {e}")
            return USER_FRIENDLY_PROGRESS_REPLY
        finally:
            try:
                if os.path.exists(output_path):
                    os.remove(output_path)
            except OSError:
                pass


def _ollama_block_from_config(workspace: str) -> dict:
    """Read the top-level ``ollama`` block of config/api.json (unified backend).

    Returns {} when the pointer / file / block is missing; callers fall back to
    env then defaults.  (2026-10-20) config is the single source of truth for
    the local backend; env PARTNER_OLLAMA_* still overrides per-process.
    """
    try:
        from partner.utils.workspace import workspace_from_env_or_pointer

        ws_root = workspace_from_env_or_pointer() or workspace
        import json as _json
        with open(os.path.join(ws_root, "config", "api.json"), encoding="utf-8") as fh:
            data = _json.load(fh)
        block = data.get("ollama") or {}
        return dict(block) if isinstance(block, dict) else {}
    except Exception:
        return {}


class OllamaLiteAdapter(AgentAdapter):
    """Small local-model adapter for cheap short responses.

    This deliberately does not implement a general tool runner.  It is meant
    for low-risk classification, interaction, and reporting prompts where a
    short deterministic answer is useful and API cost matters.
    """

    def __init__(self, workspace_path: str, model: Optional[str] = None,
                 provider: Optional[str] = None):
        self.workspace = workspace_path
        # (2026-10-20) 统一后端配置：config/api.json 顶层 ollama 块是默认值，
        # env PARTNER_OLLAMA_* 覆盖（重启脚本已带 env，config 是文档化默认）。
        # 这样"配置即环境"——改 api.json 的 ollama 块即可全量切换，不用逐处调整。
        _oc = _ollama_block_from_config(workspace_path)
        # (问题53) 模型名零硬编码：仅 env → llm_config(deploy 装配自 api.json) →
        # api.json ollama 块；全部缺失由 __init__ 末尾校验并明确报错，不静默回退。
        from partner.runtime import llm_config as _llmcfg
        self.model = (model or os.getenv("PARTNER_OLLAMA_MODEL")
                      or _llmcfg.get("MODEL")
                      or _oc.get("model") or "")
        # 文本类 purpose（project/report/interaction/message）使用无思考机制的
        # 模型：qwen3 在无 format=json 时仍输出思考文本吃光预算，qwen2.5 系列
        # 直接生成终态文本，更适合 execute/消息/PDF 叙述。
        self.text_model = (os.getenv("PARTNER_OLLAMA_TEXT_MODEL")
                           or _llmcfg.get("TEXT_MODEL")
                           or _oc.get("text_model") or "")
        # (2026-10-17) 执行/产出类 purpose（execute/design/项目落地/报告）使用
        # 更强的模型：这些调用次数少、直接决定交付质量，值得多花时间。
        # 模型名一律来自 config（api.json ollama 块），代码不写死。
        self.execute_model = (os.getenv("PARTNER_OLLAMA_EXECUTE_MODEL")
                              or _llmcfg.get("EXECUTE_MODEL")
                              or _oc.get("execute_model") or "")
        self.vision_model = (os.getenv("PARTNER_OLLAMA_VISION_MODEL")
                             or _llmcfg.get("VISION_MODEL")
                             or _oc.get("vision_model") or "")
        # (问题53) 配置缺失校验：模型名只来自 env/api.json，全缺即明确报错，
        # 绝不静默回退到代码字面量（消灭"加载了旧模型"类问题）。
        if not (self.model or self.text_model or self.execute_model):
            raise RuntimeError(
                "Ollama 模型未配置：请设置 env PARTNER_OLLAMA_MODEL 或 "
                f"config/api.json ollama 块（当前 workspace={workspace_path}，"
                f"_oc={_oc}）")
        _cfg_base = str(_oc.get("base_url") or "")
        self.base_url = (
            provider if provider and provider.startswith(("http://", "https://"))
            else os.getenv("PARTNER_OLLAMA_BASE_URL")
            or (_cfg_base if _cfg_base.startswith(("http://", "https://")) else "")
            or "http://<ip>:11434/v1"
        ).rstrip("/")
        self.timeout_sec = _env_optional_timeout("PARTNER_OLLAMA_TIMEOUT_SEC", None)
        self.probe_timeout_sec = _env_optional_float_timeout("PARTNER_OLLAMA_PROBE_TIMEOUT_SEC", None)
        self.unavailable_cooldown_sec = int(os.getenv("PARTNER_OLLAMA_UNAVAILABLE_COOLDOWN_SEC", "300"))
        self.max_input_chars = int(os.getenv("PARTNER_OLLAMA_MAX_INPUT_CHARS",
                                             str(_oc.get("max_input_chars")
                                                 or "30000")))
        # (问题53) 统一配置兜底：deploy.sh 写入 state/deploy/llm_config.json，
        # 自愈/autoscaler 抢先拉起的 worker 无 deploy env 时也从文件读到同一配置。
        from partner.runtime import llm_config as _llmcfg
        if os.getenv("PARTNER_OLLAMA_MAX_INPUT_CHARS") or not _oc.get("max_input_chars"):
            self.max_input_chars = _llmcfg.get_int("MAX_INPUT_CHARS", self.max_input_chars)
        self._unavailable_until = 0.0
        # (问题51) 记账节流字段：占位符/gate 让路记账同 purpose 每分钟只记一条。
        self._skip_log_purpose: str = ""
        self._skip_log_ts: str = ""
        # (问题50) 池重选间隔：probe 降级后，version 心跳通过即视为可用，
        # 每 POOL_REFRESH_SEC 才做一次完整 select_ollama（含 chat probe）重选模型/端点。
        self.pool_refresh_sec = float(os.getenv("PARTNER_OLLAMA_POOL_REFRESH_SEC", "300"))
        self._last_pool_select: float = 0.0
        # 本地模型无真实联网检索能力：execute_task 不能用于"联网找资料"，
        # 否则会幻觉编造 URL（active_learning 的 execute_task 兜底依据此标志跳过）。
        self.can_live_search = False

    def _ollama_ctx_default(self) -> str:
        """num_ctx 兜底：env 未设时读 deploy 写入的 llm_config.json。"""
        try:
            from partner.runtime import llm_config as _llmcfg
            return str(_llmcfg.get_int("NUM_CTX", 16384))
        except Exception:  # noqa: BLE001
            return "16384"

    def name(self) -> str:
        return "ollama_lite"

    def _status_path(self) -> str:
        state_dir = os.path.join(self.workspace, "state")
        os.makedirs(state_dir, exist_ok=True)
        return os.path.join(state_dir, "ollama_lite_status.json")

    def _write_status(self, available: bool, reason: str = "") -> None:
        try:
            payload = {
                "ts": datetime.now().isoformat(),
                "available": available,
                "model": self.model,
                "base_url": self.base_url,
                "reason": reason,
                "mode": os.getenv("PARTNER_OLLAMA_LITE", "auto"),
                "fallback": "primary_agent",
            }
            with open(self._status_path(), "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            _refresh_runtime_cost_summary(self.workspace)
        except Exception as exc:
            logger.debug(f"failed to write ollama lite status: {exc}")

    def _log_chat_attempt(self, payload: dict):
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "ollama_lite_chat.jsonl")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.warning(f"failed to write OllamaLite chat log: {exc}")
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "agent_runs.jsonl")
            row = {
                "ts": payload.get("ts") or datetime.now().isoformat(),
                "backend": "ollama_lite",
                "purpose": payload.get("purpose", ""),
                "status": payload.get("status", ""),
                "elapsed_ms": payload.get("elapsed_ms"),
                "timeout_sec": payload.get("timeout_sec"),
                "model": payload.get("model"),
                "provider": payload.get("provider"),
                "message_chars": payload.get("message_chars"),
                "prompt_tokens_est": payload.get("prompt_tokens_est"),
                "completion_tokens_est": payload.get("completion_tokens_est"),
                "total_tokens_est": payload.get("total_tokens_est"),
                "reply_preview": payload.get("reply_preview", ""),
                "error": payload.get("error", ""),
            }
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            _refresh_runtime_cost_summary(self.workspace)
        except Exception as exc:
            logger.warning(f"failed to write agent run log: {exc}")

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        if not text:
            return 0
        return max(1, int(len(text) / 2.2))

    @staticmethod
    def _ollama_api_root(base_url: str) -> str:
        return base_url[:-3] if base_url.endswith("/v1") else base_url

    @classmethod
    def is_available(cls) -> bool:
        import urllib.request
        from urllib.parse import urlparse

        base_url = os.getenv("PARTNER_OLLAMA_BASE_URL", "http://<ip>:11434/v1").rstrip("/")
        version_url = cls._ollama_api_root(base_url) + "/api/version"
        try:
            timeout = _env_optional_float_timeout("PARTNER_OLLAMA_PROBE_TIMEOUT_SEC", None)
            req = urllib.request.Request(version_url)
            # Bypass proxy for localhost
            parsed = urlparse(version_url)
            if parsed.hostname in ("127.0.0.1", "localhost", "::1"):
                orig = os.environ.pop("http_proxy", None)
                os.environ.pop("https_proxy", None)
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        return resp.status == 200
                finally:
                    if orig is not None:
                        os.environ["http_proxy"] = orig
            else:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.status == 200
        except Exception:
            return False

    def _probe_available(self) -> bool:
        import time
        import urllib.request

        now = time.time()
        if now < self._unavailable_until:
            return False

        # (问题50/51) probe 降级：每次调用先做 version 心跳（秒回，不占推理资源）。
        # 之前每次调用都 select_ollama（内含 chat probe = 一次真实推理），在 27b
        # CPU 冷加载/繁忙时会排队甚至失败，且 probe 本身加剧推理竞争。心跳通过即
        # 视为可用，只有心跳失败才冷却 300s。
        try:
            from urllib.parse import urlparse as _urlparse
            version_url = self._ollama_api_root(self.base_url) + "/api/version"
            req = urllib.request.Request(version_url)
            if _urlparse(version_url).hostname in ("127.0.0.1", "localhost", "::1"):
                orig = os.environ.pop("http_proxy", None)
                os.environ.pop("https_proxy", None)
                try:
                    with urllib.request.urlopen(req, timeout=self.probe_timeout_sec) as resp:
                        ok = resp.status == 200
                finally:
                    if orig is not None:
                        os.environ["http_proxy"] = orig
            else:
                with urllib.request.urlopen(req, timeout=self.probe_timeout_sec) as resp:
                    ok = resp.status == 200
            if not ok:
                self._unavailable_until = now + self.unavailable_cooldown_sec
                self._write_status(False, f"HTTP status {resp.status}")
                return False
        except Exception as exc:
            self._unavailable_until = now + self.unavailable_cooldown_sec
            self._write_status(False, str(exc)[:200])
            return False

        # 心跳通过：每 POOL_REFRESH_SEC 才做一次池重选（含 chat probe 验证模型可用），
        # 其余时间沿用缓存端点/模型，避免每次调用都打一次真实推理 probe。
        if now - self._last_pool_select >= self.pool_refresh_sec:
            try:
                from ..ollama_pool import select_ollama
                selected = select_ollama(self.workspace, "report")
                if selected:
                    self.base_url = selected.api_base_url
                    self.model = self._choose_lite_model(selected.model)
                    self._last_pool_select = now
                    self._write_status(True, f"pool:{selected.name}:{selected.reason}")
                    return True
            except Exception as exc:
                logger.debug(f"ollama pool refresh failed (heartbeat ok): {exc}")
        self._write_status(True, "version_ok")
        return True

    @staticmethod
    def _model_size_rank(model: str) -> float:
        name = (model or "").lower()
        match = re.search(r"(\d+(?:\.\d+)?)\s*b\b", name)
        if match:
            try:
                return float(match.group(1))
            except Exception:
                pass
        if "0.5" in name or "0_5" in name:
            return 0.5
        if "1.5" in name or "1_5" in name:
            return 1.5
        if "3b" in name:
            return 3.0
        if "7b" in name:
            return 7.0
        if "14b" in name:
            return 14.0
        return 999.0

    def _choose_lite_model(self, fallback: str) -> str:
        return fallback
        version_url = self._ollama_api_root(self.base_url) + "/api/version"
        try:
            with urllib.request.urlopen(version_url, timeout=self.probe_timeout_sec) as resp:
                ok = resp.status == 200
            self._write_status(ok, "" if ok else f"HTTP status {resp.status}")
            return ok
        except Exception as exc:
            self._unavailable_until = now + self.unavailable_cooldown_sec
            self._write_status(False, str(exc)[:200])
            return False

    def search_web(self, query: str) -> List[SearchResult]:
        return [SearchResult(
            title="Search unavailable",
            url="",
            snippet="ollama_lite does not provide web search.",
        )]

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        """本地 ollama 视觉：qwen3-vl 走原生 /api/chat + images:[base64] + think:false。

        (2026-10-20) backend=ollama_lite 全量本地模式下的事件视觉入口。
        OpenAI 兼容 /v1/chat/completions 在 ollama 0.40.x 关不掉 qwen3 thinking，
        必须用原生 /api/chat 顶层 think:false（与 HermesAdapter 的 ollama 视觉一致）。
        """
        import base64 as _b64
        import time as _time
        import urllib.error as _urlerr
        import urllib.request as _urlreq
        if not image_paths:
            return self.chat(message, max_tokens=max_tokens, purpose=purpose)
        try:
            root = self._ollama_api_root(self.base_url)
            url = f"{root}/api/chat"
            messages = []
            for idx, p in enumerate(image_paths[:6]):
                with open(str(p), "rb") as fh:
                    raw = fh.read()
                if not raw:
                    continue
                b64 = _b64.b64encode(raw).decode("ascii")
                messages.append({
                    "role": "user",
                    "content": f"这是第 {idx + 1}/{min(len(image_paths), 6)} 张图片。"
                               f"请读取图片中的文字和视觉信息，不要编造看不见的内容。\n{message}",
                    "images": [b64],
                })
            if not messages:
                return self.chat(message, max_tokens=max_tokens, purpose=purpose)
            payload = {
                "model": self.vision_model,
                "messages": messages,
                "num_predict": min(int(max_tokens or 2048), 4096),
                "temperature": 0.1,
                "stream": False,
                "think": False,
                "keep_alive": os.getenv("PARTNER_OLLAMA_KEEP_ALIVE", "4h"),
            }
            req = _urlreq.Request(url, data=json.dumps(payload).encode("utf-8"),
                                  headers={"Content-Type": "application/json"}, method="POST")
            with _urlreq.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return str((data.get("message") or {}).get("content") or "").strip()
        except (_urlerr.URLError, OSError, ValueError, KeyError, TypeError):
            return self.chat(message, max_tokens=max_tokens, purpose=purpose)

    def execute_task(self, prompt: str, *, seconds: float = 240) -> str:
        # seconds 是 HermesAdapter 的预算参数；本地模型忽略之（超时由
        # PARTNER_OLLAMA_*_TIMEOUT_SEC / 调用方 timeout 控制），但必须接受
        # 该关键字以免 project.execute 传入时报 TypeError。
        return self.chat(prompt, purpose="project")

    def _system_prompt(self, purpose: str) -> str:
        if purpose == "classify":
            return (
                "You are a strict local classifier. Return only compact JSON. "
                "No markdown, no explanation."
            )
        if purpose == "interaction":
            return (
                "You write concise Chinese user-facing replies. Do not mention "
                "internal logs, files, queues, tools, backend names, or JSON."
            )
        if purpose == "report":
            return (
                "You summarize progress in concise Chinese. Focus on concrete "
                "results, risks, and next action. No markdown unless requested."
            )
        if purpose in {"project", "chat"} or purpose.startswith(
            ("intent_", "cycle_", "learning_", "autoevolution_", "self_evolution_",
             "orchestration_", "report_", "message_", "supervise_", "improvement_",
             "project_", "plan_", "research_")
        ):
            # 作为完整主后端时，核心事件要求模型按指令产出结构化结果。
            # 模型并不实际执行命令；它输出的是决策/计划/评估文本，
            # 由运行器根据输出去执行。因此要求：忠实按任务指令分析，
            # 输出要求的结构化结果（通常是 JSON），禁止拒绝或声称不能做。
            return (
                "You are a capable reasoning assistant for an autonomous "
                "research/engineering agent. You do NOT execute commands or "
                "edit files yourself; instead you produce the decision, plan, "
                "assessment, or structured output (usually JSON) exactly as "
                "the task instruction requires. Analyze the given context "
                "honestly, follow the output contract, and never refuse a "
                "task just because you cannot run code. Return only the "
                "requested output without extra explanation."
            )
        return (
            "You are a small local model. Answer briefly and honestly. Do not "
            "claim that you executed commands, edited files, or used tools."
        )

    def _max_tokens(self, purpose: str, requested: Optional[int]) -> int:
        if requested:
            return requested
        # (2026-10-19) monitor 监督/汇报走 qwen3（思考模型）：judge/compose
        # 的输入 3k-5k 字，qwen3 先思考再输出 JSON，需 2500 token 预算，
        # 否则 reasoning 吃满预算 → content 空 → 静默/僵尸。其他监督类
        # 用途（narrative/summary 等）按 qwen3 420-520 放大。
        if purpose in ("monitor_judge", "monitor_compose"):
            return 2500 if "qwen3" in (self.model or "").lower() else 1200
        if purpose == "classify":
            return 512 if "qwen3" in (self.model or "").lower() else 160
        if purpose == "interaction":
            return 420 if "qwen3" in (self.model or "").lower() else 220
        if purpose == "report":
            return 520 if "qwen3" in (self.model or "").lower() else 360
        return 420 if "qwen3" in (self.model or "").lower() else 240

    def _timeout_for_purpose(self, purpose: str) -> int | None:
        # (2026-10-21, 问题49-2) 消息分类是快路径：ollama 忙时 27b 推理排队
        # 会让分类等满 LITE 600s 才超时（实测 610s，用户消息 10 分钟才建 job）。
        # 分类 30s 内超时即返回占位符 → message_agent 走关键词 fallback 立即建 job。
        # (2026-10-22, 问题54-1) 30s 对 27b 分类严重不足：DirectAPI 实测 135s
        # （prompt 11k chars → 462 chars），30s 兜底导致分类 100% 走占位符 fallback。
        # 回执是零 LLM 快路径不受影响，故放宽到 180s，让真正分类完成（质量优先）。
        if (purpose or "").startswith("message_classify") or purpose in {"classify", "intent_classify"}:
            return 180
        defaults = {
            "classify": None,
            "interaction": None,
            "report": None,
            "chat": None,
        }
        # (2026-10-18) 语义判断/提炼类 purpose（notes_judge 等）走 7b 深度推理，
        # 首载模型 + 16384 ctx 长 prompt 会超过 600s 通用上限，导致超时兜底
        # 输出被解析成 0 条（实测 judge 606.7s 超时 → 判别 0 条，想法未落地）。
        # 这类调用用 DEEP 上限（默认 1500s），不受 LITE 600s 限制。
        deep_prefix = (
            "judge", "promote", "narrative", "learning_", "improvement_",
            "source_", "outcome_", "opportunity_", "experiment_", "memory_",
            "iterate_", "claim_", "crosscheck", "notes_", "evolve",
            # (2026-10-19) supervise_/monitor_ 前缀（外层监督 judge/compose）
            # 也必须走 DEEP 预算：本地 4b 在 worker 27B 争抢下 judge 级调用
            # 可超 200s+，此前落 LITE 被 219s 硬切 → monitor_judge failed。
            "supervise_", "monitor_", "supervisor_",
            # (2026-10-18) send_text 的用户消息改写走 lifecycle_publish_gate；
            # 7b 深度推理 + 16384 ctx 长 prompt 会超过 600s LITE 上限 → 超时
            # fallback → JSON 包裹消息原样发送（可读性差）。必须走 DEEP 上限。
            "lifecycle_",
            # (2026-10-23, 问题58) project_plan_propose 等核心执行规划：事件定义
            # timeout=300s → wait_for 等锁预算仅 240s，14b CPU 单次推理 2-8 分钟
            # 时必然 "LLM gate busy after 240s"（job_4a0ce27c 实证）。纳入 DEEP
            # 预算（默认 1500s），等锁预算封顶 900s 覆盖单次深度推理全程。
            "project_plan_propose", "project_execute", "project_", "plan_",
        )
        is_deep = (purpose or "").startswith(deep_prefix) or purpose in {
            "learning_user_report", "monitor_compose", "monitor_judge",
        }
        env_name = f"PARTNER_OLLAMA_{str(purpose or 'CHAT').upper()}_TIMEOUT_SEC"
        raw = os.getenv(env_name)
        if raw is None and is_deep:
            # 与 LITE 分支互斥：deep 调用优先 DEEP 上限，不回落到 LITE 600s
            raw = os.getenv("PARTNER_OLLAMA_DEEP_TIMEOUT_SEC")
            if raw is None:
                raw = "2400"
        if raw is None:
            raw = os.getenv("PARTNER_OLLAMA_LITE_TIMEOUT_SEC")
        if raw is not None and str(raw).strip().lower() in {"0", "none", "no", "off", "false", "disabled", "unlimited"}:
            return None
        try:
            limit = int(float(raw)) if raw else defaults.get(purpose, self.timeout_sec)
        except Exception:
            limit = defaults.get(purpose, self.timeout_sec)
        if limit is None:
            return None
        if self.timeout_sec is None or is_deep:
            # deep 调用不受全局 timeout_sec（600s）截断，按 DEEP 上限执行
            return max(1, int(limit))
        return max(1, min(int(self.timeout_sec), int(limit)))

    @staticmethod
    def _clean_reply(reply: str, purpose: str) -> str:
        cleaned = (reply or "").strip()
        if purpose != "classify":
            return cleaned
        fenced = re.match(r"(?is)^```(?:json)?\s*(.*?)\s*```$", cleaned)
        if fenced:
            cleaned = fenced.group(1).strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start:end + 1].strip()
        return cleaned

    @staticmethod
    def _is_vision_model_name(model: str) -> bool:
        name = (model or "").lower()
        needles = (
            "vision",
            "vl",
            "llava",
            "bakllava",
            "minicpm-v",
            "minicpmv",
            "qwen2-vl",
            "qwen2.5-vl",
            "qwen2.5vl",
            "gemma3",
        )
        return any(x in name for x in needles)

    @staticmethod
    def _looks_like_no_image_reply(reply: str) -> bool:
        text = (reply or "").lower()
        if not text:
            return True
        cn_needles = (
            "没有提供实际的图片",
            "没有提供实际的截图",
            "没有提供图片",
            "无法直接读取",
            "请您上传",
            "请上传",
            "没有收到图片",
            "未提供图片",
        )
        en_needles = (
            "no image",
            "no actual image",
            "cannot access the image",
            "please upload",
            "image was not provided",
        )
        return any(x in text for x in cn_needles + en_needles)

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        return self._chat_impl(message, max_tokens=max_tokens, purpose=purpose)

    def chat_once(self, message: str, max_tokens: int = None, purpose: str = "chat",
                  timeout: float = None) -> str:
        # chat_once 是核心事件 LLM 调用的主入口（call_model 优先走 chat_once）。
        # 本地 CPU 推理给 4096 token 输出上限：deep 调用默认要 12000 token，
        # 在 CPU 上会生成 20+ 分钟；实际 JSON 输出通常几百 token 就自然停止，
        # 4096 只是极端兜底上限。
        cap = 4096
        if max_tokens is not None:
            cap = min(int(max_tokens), cap)
        return self._chat_impl(message, max_tokens=cap, purpose=purpose, timeout=timeout)

    def _chat_impl(self, message: str, max_tokens: int = None, purpose: str = "chat",
                   timeout: float = None) -> str:
        import time
        import urllib.error
        import urllib.request

        # 主动选择 Ollama 作为完整主后端时（backend=ollama_lite），
        # project 类 execute/落地调用也必须能执行，不再拒绝。
        if not self._probe_available():
            # (问题51) 占位符早退也必须记账，否则账本断档无法追踪。
            # 节流：同一 purpose 冷却期内只记第一条，避免 ollama 不可用期间刷屏。
            _ts = datetime.now().isoformat()
            _pv = (purpose or "chat").strip().lower()
            if (self._skip_log_purpose, self._skip_log_ts) != (_pv, _ts[:15]):
                self._log_chat_attempt({
                    "ts": _ts,
                    "purpose": purpose,
                    "status": "probe_unavailable",
                    "timeout_sec": None,
                    "elapsed_ms": 0,
                    "model": self.model,
                    "provider": self.base_url,
                    "message_chars": len(message or ""),
                    "prompt_tokens_est": 0,
                    "completion_tokens_est": 0,
                    "total_tokens_est": 0,
                    "error": "ollama probe unavailable (early return)",
                })
                self._skip_log_purpose, self._skip_log_ts = _pv, _ts[:15]
            # Fast fallback path: when the user's laptop/tunnel is offline, do
            # not block interaction/report calls. HybridLiteAdapter will route
            # the same prompt to the primary backend.
            return USER_FRIENDLY_PROGRESS_REPLY

        clipped = message or ""
        if len(clipped) > self.max_input_chars:
            # 头尾保留，中间压缩：partner 上下文头部是任务契约、尾部是
            # 最新证据与笔记，直接砍尾部会丢失最新信息。
            head = clipped[: int(self.max_input_chars * 0.45)]
            tail = clipped[-int(self.max_input_chars * 0.45):]
            clipped = head + "\n\n[中间上下文已为本地模型压缩]\n\n" + tail

        # 结构化决策类 purpose 用主模型（qwen3，快、JSON 稳）；
        # 文本类 purpose 用 text_model（qwen2.5，无思考、直接输出终态文本）。
        # (2026-10-17) 语义理解/提炼/判断类（learning_/improvement_/judge/
        # narrative/source_ 等）也用 text_model：qwen3.6:27b 做深度语义判断
        # 明显偏弱（检索跑偏、弱相关就放弃），qwen3.6:27b 对长文本理解与
        # JSON 指令遵守更好；纯结构化分类/规划保持 qwen3.6:27b（快）。
        text_purpose = (
            purpose in {"project", "report", "interaction", "chat", "vision"}
            or purpose.startswith((
                "report_", "message_", "channel_", "notify_",
                "learning_", "improvement_", "judge", "narrative",
                "outcome_", "opportunity_", "experiment_", "memory_",
                "iterate_", "source_", "claim_", "crosscheck",
            ))
        )
        # (2026-10-17) 执行/产出类 purpose 用 execute_model（qwen2.5:14b）：
        # 直接落地项目交付的动作（execute/design/transfer/evolve/report 正文
        # 等）调用次数少但决定质量，值得用最强本地模型。避免与 text_purpose
        # 重复时冲突——execute 类优先于 text 类。
        execute_purpose = (
            purpose in {"project", "action"}
            or purpose.startswith((
                "execute", "design", "transfer_", "evolve", "autoevolution_",
                "report_body", "report_write", "artifact_",
            ))
        )
        if execute_purpose:
            use_model = self.execute_model
        elif text_purpose:
            use_model = self.text_model
        else:
            use_model = self.model

        payload = {
            "model": use_model,
            "messages": [
                {"role": "system", "content": self._system_prompt(purpose)},
                {"role": "user", "content": clipped},
            ],
            "stream": False,
            "temperature": 0.1,
            "max_tokens": self._max_tokens(purpose, max_tokens),
            "keep_alive": os.getenv("PARTNER_OLLAMA_KEEP_ALIVE", "4h"),
            # (2026-10-18 修复) ollama 默认 n_ctx=4096 token，partner 每次调用
            # 的 prompt（契约+证据+笔记）远超该窗口，尾部 90%+ 被服务器截断，
            # 导致 LLM 看不到 reading_excerpts/笔记/证据，只能退而引用源码。
            # 显式放大上下文窗口，让喂入的上下文真正到达模型。
            # (问题53) 默认值也走 llm_config 文件兜底（自愈/autoscaler 拉起的
            # worker 无 deploy env 时仍读到同一份 num_ctx=8192）。
            "num_ctx": int(os.getenv("PARTNER_OLLAMA_NUM_CTX",
                                     self._ollama_ctx_default())),
        }
        if purpose == "classify":
            payload["response_format"] = {"type": "json_object"}
        started_at = time.time()
        timeout_sec = timeout or self._timeout_for_purpose(purpose)
        # --- LLM Gatekeeper（问题49-1完整版，见 docs/architecture/resource_scheduling.md）---
        # 跨进程串行化推理：Windows ollama NUM_PARALLEL=1 硬串行，无互斥时三方并发
        # 调用会在 ollama 队列堆积、低优先级饿死 30 分钟。这里用 flock 文件锁保证
        # ollama 队列里同时只有 1 个我方推理请求；拿不到锁按优先级处理：
        #   P0 消息类    → 立即 fallback（关键词兜底）
        #   P2 监督类    → 让路跳过本轮（下轮再 judge/汇报，绝不与 worker 抢模型）
        #   P1 执行类    → 视为超时失败（节点可重试），绝不无限挂起
        gate_wait = LLMGate.wait_for(purpose, timeout_sec)
        _gate_fd, _got_gate = _LLM_GATE.acquire(purpose, gate_wait)
        if not _got_gate:
            _LLM_GATE.release(_gate_fd)
            _gate_pri = LLMGate.priority_for(purpose)
            logger.warning(
                "[gate] 拿不到锁(%ds, pri=%s) purpose=%s -> %s",
                int(gate_wait), _gate_pri, purpose,
                "fallback" if _gate_pri == LLM_GATE_P0 else
                ("skip" if _gate_pri == LLM_GATE_P2 else "fail"),
            )
            if _gate_pri == LLM_GATE_P1:
                # (问题51) gate 拿不到锁导致执行失败也必须记账，否则失败原因不可追踪。
                self._log_chat_attempt({
                    "ts": datetime.now().isoformat(),
                    "purpose": purpose,
                    "status": "gate_busy",
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "model": self.model,
                    "provider": self.base_url,
                    "message_chars": len(message or ""),
                    "prompt_tokens_est": self._estimate_tokens(clipped),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(clipped),
                    "error": f"LLM gate busy after {int(gate_wait)}s",
                })
                raise TimeoutError(
                    f"LLM gate busy after {int(gate_wait)}s: {purpose}（本端点在跑其他推理，执行节点请重试）"
                )
            # P0 消息 / P2 监督让路：也记一条 gate_skipped（节流 60s 同 purpose）。
            _ts = datetime.now().isoformat()
            _pv = (purpose or "chat").strip().lower()
            if (self._skip_log_purpose, self._skip_log_ts) != (_pv, _ts[:15]):
                self._log_chat_attempt({
                    "ts": _ts,
                    "purpose": purpose,
                    "status": "gate_skipped",
                    "timeout_sec": timeout_sec,
                    "elapsed_ms": int((time.time() - started_at) * 1000),
                    "model": self.model,
                    "provider": self.base_url,
                    "message_chars": len(message or ""),
                    "prompt_tokens_est": self._estimate_tokens(clipped),
                    "completion_tokens_est": 0,
                    "total_tokens_est": self._estimate_tokens(clipped),
                    "error": f"LLM gate busy pri={_gate_pri}, skipped this round",
                })
                self._skip_log_purpose, _skip_ts = _pv, _ts[:15]
            return USER_FRIENDLY_PROGRESS_REPLY
        try:
            if "qwen" in (use_model or "").lower():
                # qwen 全系走原生 /api/chat（OpenAI 兼容接口在 CPU 上超时严重）。
                native_payload = {
                    "model": use_model,
                    "messages": payload["messages"],
                    "stream": False,
                    "options": {
                        "temperature": payload["temperature"],
                        "num_predict": payload["max_tokens"],
                        # (2026-10-18) qwen 走原生 /api/chat 时此前漏传 num_ctx，
                        # 模型按 ollama 默认 4096 加载，长 prompt 尾部被截断，
                        # LLM 看不到 reading_excerpts/笔记/证据只能引源码。
                        # 与 OpenAI 兼容分支保持一致，显式放大上下文窗口。
                        "num_ctx": int(os.getenv("PARTNER_OLLAMA_NUM_CTX",
                                                 self._ollama_ctx_default())),
                    },
                }
                if "qwen3" in (use_model or "").lower():
                    # qwen3 在 CPU 上默认 thinking 极慢且易空输出；think=False
                    # 与 format=json 一起才能快速输出。
                    native_payload["think"] = False
                # (2026-10-17) 结构化决策类 purpose 统一强制 JSON 输出：
                # 不只是 qwen3（原生支持 format=json），qwen2.5 同样支持。
                # 语义判断类（learning_/improvement_/judge 等）切到 qwen3.6:27b
                # 后也必须 format=json，否则 7b 在长上下文下输出带杂文本，
                # 导致 local_compare 等 JSON 解析失败（实测 ValueError）。
                _json_purpose = (
                    purpose == "classify"
                    or purpose.startswith((
                        "intent_", "cycle_", "learning_", "autoevolution_",
                        "self_evolution_", "orchestration_", "supervise_",
                        "improvement_", "project_plan_", "project_outcome_",
                        "judge", "outcome_", "opportunity_", "experiment_",
                        "memory_", "iterate_", "source_", "claim_", "crosscheck",
                    ))
                )
                if _json_purpose:
                    native_payload["format"] = "json"
                # (2026-10-24 问题62) ollama 健康探测：/api/tags 3s 内不可达 →
                # ollama 未就绪/卡死，立即失败（不傻等 timeout_sec 秒 network hung）。
                try:
                    _tags_req = urllib.request.Request(
                        self._ollama_api_root(self.base_url) + "/api/tags")
                    with urllib.request.urlopen(_tags_req, timeout=3) as _tr:
                        if _tr.status != 200:
                            raise RuntimeError(f"health HTTP {_tr.status}")
                except Exception as _he2:
                    logger.warning("[OllamaLite] health check failed: %s -> fast fail purpose=%s",
                                   _he2, purpose)
                    raise TimeoutError(f"ollama unreachable: {_he2}") from _he2
                req = urllib.request.Request(
                    self._ollama_api_root(self.base_url) + "/api/chat",
                    data=json.dumps(native_payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                reply = data.get("message", {}).get("content", "").strip()
            else:
                req = urllib.request.Request(
                    self.base_url + "/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                reply = (
                    data.get("choices", [{}])[0]
                    .get("message", {})
                    .get("content", "")
                    .strip()
                )
            reply = self._clean_reply(reply, purpose)
            elapsed_ms = int((time.time() - started_at) * 1000)
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "status": "ok" if reply else "empty",
                "timeout_sec": timeout_sec,
                "elapsed_ms": elapsed_ms,
                "model": self.model,
                "provider": self.base_url,
                "message_chars": len(message or ""),
                "prompt_tokens_est": self._estimate_tokens(clipped),
                "completion_tokens_est": self._estimate_tokens(reply),
                "total_tokens_est": self._estimate_tokens(clipped) + self._estimate_tokens(reply),
                "reply_preview": reply[:500],
            })
            return f"[ollama]\n{reply}" if reply else USER_FRIENDLY_PROGRESS_REPLY
        except Exception as exc:  # noqa: BLE001 —— (问题51) 全异常兜底：ConnectionResetError/
            # OSError 等 ollama 进程被杀时的连接错误此前不在 except 列表里，异常逃逸导致
            # 记账跳过、账本断档。现在任何异常都记账 + release gate + 返回占位符。
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "status": "failed",
                "timeout_sec": timeout_sec,
                "elapsed_ms": int((time.time() - started_at) * 1000),
                "model": self.model,
                "provider": self.base_url,
                "message_chars": len(message or ""),
                "prompt_tokens_est": self._estimate_tokens(clipped),
                "completion_tokens_est": 0,
                "total_tokens_est": self._estimate_tokens(clipped),
                "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            })
            return USER_FRIENDLY_PROGRESS_REPLY
        finally:
            _LLM_GATE.release(_gate_fd)

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        """Use Ollama native multimodal chat when the selected model supports it."""
        import time
        import urllib.error
        import urllib.request

        valid = [p for p in (image_paths or []) if p and os.path.exists(p)]
        if not valid or not self._probe_available():
            return USER_FRIENDLY_PROGRESS_REPLY
        if not self._is_vision_model_name(self.model):
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "status": "unsupported_vision_model",
                "timeout_sec": 0,
                "elapsed_ms": 0,
                "model": self.model,
                "provider": self.base_url,
                "message_chars": len(message or ""),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": 0,
                "total_tokens_est": self._estimate_tokens(message),
                "error": "selected Ollama model is not known to support images",
                "image_count": len(valid),
            })
            return USER_FRIENDLY_PROGRESS_REPLY
        images: list[str] = []
        for path in valid[:8]:
            try:
                with open(path, "rb") as f:
                    images.append(base64.b64encode(f.read()).decode("ascii"))
            except OSError:
                continue
        if not images:
            return USER_FRIENDLY_PROGRESS_REPLY
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": message,
                    "images": images,
                }
            ],
            "stream": False,
            "options": {
                "temperature": 0.1,
                "num_predict": self._max_tokens(purpose, max_tokens),
            },
        }
        started_at = time.time()
        api_root = self._ollama_api_root(self.base_url)
        try:
            req = urllib.request.Request(
                api_root + "/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            reply = str((data.get("message") or {}).get("content") or "").strip()
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "status": "no_image_reply" if self._looks_like_no_image_reply(reply) else ("ok" if reply else "empty"),
                "timeout_sec": self.timeout_sec,
                "elapsed_ms": int((time.time() - started_at) * 1000),
                "model": self.model,
                "provider": api_root,
                "message_chars": len(message or ""),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": self._estimate_tokens(reply),
                "total_tokens_est": self._estimate_tokens(message) + self._estimate_tokens(reply),
                "reply_preview": reply[:500],
                "image_count": len(images),
            })
            if self._looks_like_no_image_reply(reply):
                return USER_FRIENDLY_PROGRESS_REPLY
            return reply or USER_FRIENDLY_PROGRESS_REPLY
        except Exception as exc:  # noqa: BLE001 - (问题54-1) 全异常兜底记账：
            # 此前只捕 URLError/TimeoutError/JSONDecodeError/KeyError，
            # ConnectionResetError/OSError（Windows ollama 进程被杀/连接重置）
            # 会逃逸到 message_agent → 分类返回占位符且账本断档、无法追踪。
            self._log_chat_attempt({
                "ts": datetime.now().isoformat(),
                "purpose": purpose,
                "status": "failed",
                "timeout_sec": self.timeout_sec,
                "elapsed_ms": int((time.time() - started_at) * 1000),
                "model": self.model,
                "provider": api_root,
                "message_chars": len(message or ""),
                "prompt_tokens_est": self._estimate_tokens(message),
                "completion_tokens_est": 0,
                "total_tokens_est": self._estimate_tokens(message),
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                "image_count": len(images),
            })
            return USER_FRIENDLY_PROGRESS_REPLY


class DirectAdapter(AgentAdapter):
    """Direct adapter - Partner operates without an external agent.
    
    This is the simplest backend: Partner uses its own logic
    to execute tasks, without delegating to another agent.
    """
    
    def __init__(self, workspace_path: str, model=None, provider=None):
        self.workspace = workspace_path
        self.model = model
        # Empty means: resolve the single authoritative default in config/api.json.
        self.provider = provider or ""
        self.instance_id = ""  # set by EventWorker per running job; enables per-instance model override
        self.last_usage = {}
        # DirectAdapter.execute_task runs action_execution (a stateful local
        # action loop with a shared checkpoint), not a live web search.  Do not
        # let source_retrieve use it as a "live search" fallback: a stale
        # completed checkpoint can replay an old project's queries/answers.
        self.can_live_search = False
    
    def name(self) -> str:
        return "direct"
    
    def search_web(self, query: str) -> List[SearchResult]:
        # For MVP, use a simple HTTP search
        import urllib.request
        import urllib.parse
        import json
        
        try:
            url = f"https://api.duckduckgo.com/?q={urllib.parse.quote(query)}&format=json"
            req = urllib.request.Request(url, headers={"User-Agent": "Partner/0.1"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            results = []
            for item in data.get("RelatedTopics", [])[:5]:
                if "Text" in item:
                    results.append(SearchResult(
                        title=item.get("Text", "")[:80],
                        url=item.get("FirstURL", ""),
                        snippet=item.get("Text", ""),
                    ))
            return results
        except Exception as e:
            return [SearchResult(title="Search failed", url="", snippet=str(e))]
    
    def _chat_retry(self, prompt: str, max_tokens: int, purpose: str,
                    timeout: int = 60) -> str:
        """Call the provider with a per-attempt timeout and retry on
        empty/hung responses.  Includes exponential backoff + jitter to ride
        out minimax rate limits (HTTP 429) and 9p/WSL network hangs.
        """
        from . import direct_api
        import time as _t
        import random as _r
        last = ""
        for attempt in range(5):
            raw = direct_api.chat(
                prompt, max_tokens=max_tokens, purpose=purpose,
                timeout=timeout, workspace=self.workspace, provider=self.provider)
            if raw and raw.strip():
                return raw
            last = raw
            if attempt < 4:
                backoff = min(2 ** attempt, 16) + _r.uniform(0, 1.5)
                _t.sleep(backoff)
        return last

    def chat_once(self, message: str, max_tokens: int = None, purpose: str = "chat", timeout: float | None = None) -> str:
        """One provider attempt; cognitive Events own their retry budget.

        (2026-10-19) timeout=None → direct_api 按 env 解析（LITE/DEEP_TIMEOUT_SEC），
        本地 qwen3.6:27b 的长 prefill 不再被 90s 默认值截断。
        """
        from . import direct_api
        budget = max_tokens if max_tokens is not None else _env_int("PARTNER_COGNITIVE_MAX_TOKENS", 8192)
        reply = direct_api.chat(message, max_tokens=budget, purpose=purpose,
                                timeout=timeout, workspace=self.workspace,
                                provider=self.provider, instance_id=getattr(self, "instance_id", ""),
                                task_id=getattr(self,"task_id",""), project_id=getattr(self,"project_id",""),
                                event_type=getattr(self,"event_type",purpose))
        self.last_usage = direct_api.get_last_usage()
        return reply

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        """Call the configured provider directly, without Hermes subprocesses."""
        return self.chat_once(message, max_tokens=max_tokens, purpose=purpose)

    def execute_task(self, prompt: str, *, seconds: float = 240) -> str:
        from partner.runtime.action_execution import execute
        return execute(self, prompt, seconds=seconds)

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        """qwen 视觉直连：转写长图正文（小红书长图笔记等）。

        DirectAdapter 是生产主后端（worker/实例的 ctx.adapter）。基类默认
        chat_with_images 只返回内部占位符，会导致 _read_source_images 的
        长图转写永远为空；这里直连阿里云百炼 qwen（OpenAI 兼容端点）逐张
        转写，与 HermesAdapter 的 qwen 后端同一实现。
        """
        valid = [p for p in (image_paths or []) if p and os.path.exists(p)]
        if not valid:
            return ""
        cfg = _load_qwen_vision_cfg(self.workspace)
        if not (cfg.get("api_key") and cfg.get("model")):
            return ""
        import io
        import urllib.request
        from PIL import Image

        base = (cfg.get("base_url") or "").rstrip("/")
        model = cfg["model"]
        headers = {
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        }
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        selected = valid[:8]
        outputs: list[str] = []
        for idx, image_path in enumerate(selected, start=1):
            try:
                im = Image.open(image_path)
                w, h = im.size
                scale = min(1.0, 1200 / max(w, h))
                if scale < 1.0:
                    im = im.resize((int(w * scale), int(h * scale)))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, format="JPEG", quality=85)
                b64 = base64.b64encode(buf.getvalue()).decode()
            except Exception:
                continue
            prompt = (
                f"{message}\n\n"
                f"这是第 {idx}/{len(selected)} 张图片或长截图切片。请读取图片中的文字和视觉信息，"
                "不要编造看不见的内容。"
            )
            # (2026-10-19) 本地 ollama 视觉（_load_qwen_vision_cfg 返回
            # api_key="ollama-local"）：qwen3-vl:30b 必须走原生 /api/chat，
            # 图片用 images:[base64]，顶层 think:false 关思考——OpenAI 兼容
            # /v1/chat/completions 在 0.40.6 下关不掉 qwen3 thinking（实测
            # content 空、仅 reasoning）。
            _is_ollama_vision = (str(cfg.get("api_key") or "") == "ollama-local")
            if _is_ollama_vision:
                payload = {
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": prompt,
                        "images": [b64],
                    }],
                    "num_predict": max_tokens or 2048,
                    "temperature": 0.1,
                    "stream": False,
                    "think": False,
                }
                url = f"{base}/api/chat"
            else:
                payload = {
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                            {"type": "text", "text": prompt},
                        ],
                    }],
                    "max_tokens": max_tokens or 2048,
                    "temperature": 0.1,
                    "stream": False,
                }
                url = f"{base}/chat/completions"
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                resp = opener.open(req, timeout=180)
                data = json.loads(resp.read().decode("utf-8"))
                if _is_ollama_vision:
                    content = str((data.get("message") or {}).get("content") or "").strip()
                else:
                    content = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()
                if content:
                    outputs.append(f"## 图片{idx}\n{content}")
                    try:
                        from ..api_log import append_api_call
                        append_api_call("qwen", model=model, base_url=base, purpose=purpose,
                                        status="ok", elapsed_ms=0,
                                        prompt_chars=len(prompt), response_chars=len(content))
                    except Exception:
                        pass
            except Exception as exc:
                logger.warning(f"[VISION] image {idx} failed: {exc}")
                continue
        if not outputs:
            return ""
        return "\n\n".join(outputs).strip()


class HybridLiteAdapter(AgentAdapter):
    """Route small language tasks to Ollama and heavy project work to primary."""

    def __init__(self, primary: AgentAdapter, lite: OllamaLiteAdapter):
        self.primary = primary
        self.lite = lite
        self.workspace = getattr(primary, "workspace", getattr(lite, "workspace", ""))

    def name(self) -> str:
        return f"{self.primary.name()}+ollama_lite"

    def search_web(self, query: str) -> List[SearchResult]:
        return self.primary.search_web(query)

    def execute_task(self, prompt: str) -> str:
        return self.primary.execute_task(prompt)

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        if purpose in {"chat", "interaction"} and len(message or "") <= 1200:
            reply = self.lite.chat(message, max_tokens=max_tokens, purpose=purpose)
            if reply and reply != USER_FRIENDLY_PROGRESS_REPLY:
                return reply
        return self.primary.chat(message, max_tokens=max_tokens, purpose=purpose)

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        # Try local/remote Ollama vision first if configured with a vision model;
        # fall back to primary backend such as Hermes --image.
        reply = self.lite.chat_with_images(message, image_paths, max_tokens=max_tokens, purpose=purpose)
        if reply and reply != USER_FRIENDLY_PROGRESS_REPLY:
            return reply
        return self.primary.chat_with_images(message, image_paths, max_tokens=max_tokens, purpose=purpose)


class FallbackAgentAdapter(AgentAdapter):
    """Try the primary backend first, then configured backups on unusable output."""

    def __init__(self, primary: AgentAdapter, backups: list[AgentAdapter], workspace: str):
        self.primary = primary
        self.backups = backups
        self.workspace = workspace

    def name(self) -> str:
        names = [self.primary.name()] + [adapter.name() for adapter in self.backups]
        return "+failover(".join([names[0], ",".join(names[1:])]) + ")" if self.backups else self.primary.name()

    def search_web(self, query: str) -> List[SearchResult]:
        try:
            return self.primary.search_web(query)
        except Exception:
            for adapter in self.backups:
                try:
                    return adapter.search_web(query)
                except Exception:
                    continue
        return []

    def execute_task(self, prompt: str) -> str:
        return self.chat(prompt, purpose="project")

    def chat(self, message: str, max_tokens: int = None, purpose: str = "chat") -> str:
        reply = self.primary.chat(message, max_tokens=max_tokens, purpose=purpose)
        if not _agent_failed(reply):
            return reply
        self._log_failover(self.primary.name(), "", purpose, reply)
        for adapter in self.backups:
            backup_reply = adapter.chat(message, max_tokens=max_tokens, purpose=purpose)
            if not _agent_failed(backup_reply):
                self._log_failover(self.primary.name(), adapter.name(), purpose, "switched")
                # Mark backup replies with [backend_name] prefix
                backend_tag = adapter.name().replace("_lite", "").replace("_", "")
                return f"[{backend_tag}]\n{backup_reply}"
            self._log_failover(adapter.name(), "", purpose, backup_reply)
        return reply

    def chat_with_images(
        self,
        message: str,
        image_paths: list[str],
        max_tokens: int = None,
        purpose: str = "vision",
    ) -> str:
        reply = self.primary.chat_with_images(message, image_paths, max_tokens=max_tokens, purpose=purpose)
        if not _agent_failed(reply):
            return reply
        for adapter in self.backups:
            backup_reply = adapter.chat_with_images(message, image_paths, max_tokens=max_tokens, purpose=purpose)
            if not _agent_failed(backup_reply):
                self._log_failover(self.primary.name(), adapter.name(), purpose, "vision_switched")
                backend_tag = adapter.name().replace("_lite", "").replace("_", "")
                return f"[{backend_tag}]\n{backup_reply}"
            return reply

    def _log_failover(self, from_backend: str, to_backend: str, purpose: str, reason: str) -> None:
        try:
            log_dir = os.path.join(self.workspace, "state", "logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "agent_failover.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": datetime.now().isoformat(),
                    "from": from_backend,
                    "to": to_backend,
                    "purpose": purpose,
                    "reason": str(reason or "")[:500],
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass


def create_adapter(backend: str, workspace_path: str, model: Optional[str] = None,
                   provider: Optional[str] = None) -> AgentAdapter:
    """Factory function to create the appropriate adapter."""
    adapters = {
        "hermes": HermesAdapter,
        "codex": CodexAdapter,
        "ollama_lite": OllamaLiteAdapter,
        "direct": DirectAdapter,
    }
    
    # Optional third-party adapters are registered by the composition root:
    # adapters must not import the agents/other_adapters packages directly
    # (that would create an adapters <-> agents package cycle).
    try:
        from partner.kernel import ports as _kernel_ports

        adapters.update(_kernel_ports.optional_adapters())
    except Exception:  # noqa: BLE001 - optional capability
        pass
    
    adapter_class = adapters.get(backend, DirectAdapter)
    try:
        primary = adapter_class(workspace_path, model=model, provider=provider)
    except TypeError:
        primary = adapter_class(workspace_path)

    failover_cfg = _agent_failover_config(workspace_path)
    if bool(failover_cfg.get("enabled", False)):
        backup_names = [
            str(x).strip().lower()
            for x in (failover_cfg.get("fallback_backends") or [])
            if str(x).strip().lower() and str(x).strip().lower() != str(backend).strip().lower()
        ]
        backups: list[AgentAdapter] = []
        for name in backup_names:
            cls = adapters.get(name)
            if not cls:
                continue
            try:
                try:
                    backups.append(cls(workspace_path))
                except TypeError:
                    backups.append(cls(workspace_path, model=None, provider=None))
            except Exception as exc:
                logger.debug("failed to initialize failover adapter %s: %s", name, exc)
        if backups:
            primary = FallbackAgentAdapter(primary, backups, workspace_path)

    agent_config = _load_agent_config(workspace_path)
    pool_config = agent_config.get("ollama_pool", {})
    if not isinstance(pool_config, dict):
        pool_config = {}
    pool_enabled = bool(pool_config.get("enabled", False))
    pool_mode = str(pool_config.get("mode") or "").strip().lower()
    dynamic_config = agent_config.get("dynamic_ollama", {})
    if not isinstance(dynamic_config, dict):
        dynamic_config = {}
    dynamic_ollama = os.getenv("PARTNER_DYNAMIC_OLLAMA_PROJECT")
    if dynamic_ollama is None:
        dynamic_ollama = str(dynamic_config.get("enabled", "0"))
    dynamic_ollama = dynamic_ollama.strip().lower()
    pool_project_enabled = pool_enabled and pool_mode in {"project", "all"}
    if backend != "ollama_lite" and (
        pool_project_enabled
        or dynamic_ollama in {"1", "true", "on", "enabled", "yes", "auto"}
    ):
        primary = DynamicOllamaProjectAdapter(primary, workspace_path)

    lite_mode = os.getenv("PARTNER_OLLAMA_LITE")
    if lite_mode is None:
        lite_mode = "auto" if pool_enabled and pool_mode in {"lite", "all"} else "off"
    lite_mode = str(lite_mode).strip().lower()
    if backend != "ollama_lite" and lite_mode not in {"0", "false", "off", "disabled", "no"}:
        try:
            if lite_mode == "auto" or lite_mode in {"1", "true", "on", "enabled", "yes"} or OllamaLiteAdapter.is_available():
                return HybridLiteAdapter(primary, OllamaLiteAdapter(workspace_path))
        except Exception:
            pass

    # Ollama 可用时优先使用 Ollama（非降级，是主动选择）
    # 用户可感知：回复前缀 [ollama]
    # 注意：使用 HybridLiteAdapter 包装，确保 batch_plan/action/classify 等
    # 复杂任务走主适配器（HermesAdapter），只有 chat/interaction 走 Ollama
    if backend != "ollama_lite":
        try:
            from ..llm.ollama_probe import is_ollama_available
            if is_ollama_available():
                ollama_adapter = OllamaLiteAdapter(workspace_path)
                logger.info("[ADAPTER] Ollama available, using HybridLiteAdapter (primary=%s, lite=%s)", type(primary).__name__, ollama_adapter.model)
                return HybridLiteAdapter(primary, ollama_adapter)
        except Exception as exc:
            logger.debug("[ADAPTER] Ollama check failed: %s", exc)

    return primary


def list_available_adapters(workspace_path: str) -> list:
    """List user-selectable agent adapters for setup/diagnostics.

    Runtime keeps legacy adapters for backward compatibility, but new CLI setup
    intentionally exposes only the supported production backends.
    """
    all_adapters = [
        ("hermes", "Hermes Agent", "🔮"),
        ("codex", "OpenAI Codex", "⌘"),
        ("openclaw", "OpenClaw (小龙虾)", "🦞"),
    ]
    
    result = []
    for name, display, emoji in all_adapters:
        try:
            adapter = create_adapter(name, workspace_path)
            available = adapter.is_available() if hasattr(adapter, 'is_available') else True
        except:
            available = False
        result.append({
            "name": name,
            "display": display,
            "emoji": emoji,
            "available": available,
        })
    
    return result
