"""Deadline-bound command execution with durable, replay-safe receipts."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


def command_budget(command: str, default: float, remaining: float) -> float:
    """An explicit shell timeout may use the remaining bounded action budget."""
    requested = default
    for amount, unit in re.findall(r'(?:^|&&|\n)\s*timeout\s+([0-9]+(?:\.[0-9]+)?)([smh]?)\b', command):
        requested = max(requested, float(amount) * {'':1, 's':1, 'm':60, 'h':3600}[unit])
    return min(requested, remaining)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    with tmp.open('w', encoding='utf-8') as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    tmp.replace(path)
    from partner.kernel import storage as _storage
    _storage.register_runtime(path, value)



_DSML = "\uff5c\uff5cDSML\uff5c\uff5c"
_DSML_INVOKE = re.compile(
    r"<" + re.escape(_DSML) + r"\s*invoke\s+name=\"([^\"]*)\"[^>]*>(.*?)</"
    + re.escape(_DSML) + r"\s*invoke>", re.S)
_DSML_PARAM = re.compile(
    r"<" + re.escape(_DSML) + r"\s*parameter\s+name=\"([^\"]*)\"[^>]*>(.*?)</"
    + re.escape(_DSML) + r"\s*parameter>", re.S)


def _dsml_calls(raw: str) -> list[tuple[str, dict[str, str], str]]:
    """Parse native DSML tool calls into (name, params, body) triples."""
    calls: list[tuple[str, dict[str, str], str]] = []
    text = str(raw or "")
    for match in _DSML_INVOKE.finditer(text):
        name = (match.group(1) or "").strip().lower()
        body = match.group(2) or ""
        params = {key.strip(): value.strip() for key, value in _DSML_PARAM.findall(body)}
        calls.append((name, params, body))
    return calls


def _dsml_write_command(path: str, content: str) -> str:
    """Write ``content`` to ``path`` through a base64 heredoc (no quoting issues)."""
    import base64
    encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
    target = str(path or "").strip()
    if not target:
        return ""
    return (
        "python3 - <<'PYEOF'\n"
        "import base64, pathlib\n"
        f"p = pathlib.Path({target!r})\n"
        "p.parent.mkdir(parents=True, exist_ok=True)\n"
        f"p.write_bytes(base64.b64decode({encoded!r}))\n"
        "print('wrote', p, p.stat().st_size)\n"
        "PYEOF"
    )


def _dsml_to_commands(raw: str, work: Path) -> list[str]:
    """Convert DSML bash/write_file invokes into shell commands for this action."""
    commands: list[str] = []
    for name, params, body in _dsml_calls(raw):
        if name in ("bash", "shell", "run", "execute", "exec_command", "run_command",
                    "shell_command", "terminal", "command", "cmd"):
            command = (params.get("command") or params.get("cmd") or params.get("script")
                       or params.get("code") or body.strip())
            if command.strip():
                commands.append(command)
            continue
        if name in ("write_file", "write_files"):
            files: list[dict] = []
            if params.get("files"):
                try:
                    import json as _json
                    files = _json.loads(params["files"])
                except Exception:  # noqa: BLE001 - fall back to a single file
                    files = []
            if not files and params.get("path"):
                files = [{"path": params.get("path"), "content": params.get("content", "")}]
            if not files and "content" in params:
                files = [{"path": params.get("file") or params.get("filename") or "",
                          "content": params.get("content", "")}]
            for row in files:
                if not isinstance(row, dict):
                    continue
                command = _dsml_write_command(str(row.get("path") or ""),
                                              str(row.get("content") or ""))
                if command:
                    commands.append(command)
            continue
    return commands


def _business_data_checks(checks: list[dict]) -> list[dict]:
    """Artifacts strong enough to recover an execution terminal.

    Plain logs, prose and source files prove activity, not completion of a
    scientific action.  Recovery therefore requires parseable structured data.
    """
    suffixes = {'.json', '.jsonl', '.csv', '.tsv', '.parquet', '.npz', '.npy',
                '.sdf', '.pdb', '.pdbqt'}
    return [row for row in checks if row.get('valid')
            and Path(str(row.get('path') or '')).suffix.lower() in suffixes
            and Path(str(row.get('path') or '')).name != 'execution_contract.json']


def _unbounded_workspace_scan(command: str, workspace: str) -> bool:
    """Reject recursive scans rooted at the whole runtime workspace.

    The resource catalogue and the project context are the discovery layer.
    Walking ``partner_workspace`` recursively is both needlessly expensive on
    9p-backed storage and likely to mix unrelated jobs into one Event.
    """
    root = re.escape(str(Path(workspace).resolve()).rstrip('/'))
    return bool(
        re.search(rf"\bos\.walk\(\s*['\"]{root}/?['\"]", command)
        or re.search(rf"\bglob\.glob\(\s*f?['\"]{root}/?\*\*", command)
        or re.search(rf"\bfind\s+['\"]?{root}/?['\"]?(?:\s|$)", command)
        or re.search(rf"\brglob\(.*{root}", command)
    )


def _job_id_from_prompt(prompt: str) -> str:
    """Extract only Partner's canonical job identifier from surrounding prose."""
    match = re.search(r'Job ID=(job_[A-Za-z0-9_-]+)', str(prompt or ''))
    return match.group(1) if match else ''


def _compact_conversation(conversation: str, cap: int = 50000) -> str:
    """Bound the growing execution conversation before each model call.

    The full conversation (prompt + every command receipt) rebuilds the whole
    prefill on each turn; on a local 27B model this is the dominant cost and
    the reason a round can run 2+ hours.  Keep the frozen prompt head and the
    most recent receipts (which carry the current state), drop the middle.
    """
    if len(conversation) <= cap:
        return conversation
    head_cap = max(12000, cap // 3)
    tail_cap = cap - head_cap
    head = conversation[:head_cap]
    tail = conversation[-tail_cap:]
    return (head
            + '\n\n[运行器：中间历史已压缩以控制上下文长度；'
              '保留开头冻结约束与最近回执，其余旧回执仅作统计，'
              '不得据此推断已完成/未完成，以最近回执为准]\n\n'
            + tail)


def _normalize_command(command: str) -> str:
    """Canonical form for exact-duplicate detection (whitespace only)."""
    return re.sub(r'\s+', ' ', str(command or '').strip())


def _work_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """size+mtime fingerprint of the owned work tree (excluding runtime audit)."""
    if not root.exists():
        return {}
    value: dict[str, tuple[int, int]] = {}
    try:
        for path in root.rglob("*"):
            if not path.is_file() or ".execution" in path.parts:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            value[str(path.resolve())] = (stat.st_size, stat.st_mtime_ns)
    except OSError:
        pass
    return value


def run_command(command: str, cwd: str, seconds: float, output_path: Path | None = None) -> dict:
    if seconds <= 0:
        return {'exit_code': None, 'timed_out': True, 'output': '', 'executed': False}
    import tempfile
    start = time.monotonic()
    capture = output_path.open('w+b') if output_path else tempfile.TemporaryFile()
    # (2026-12-08) Workers are started with an explicit interpreter path, so the
    # child shell inherited a PATH without ``python3``.  A probe command then
    # died with exit 127 ("python3: command not found") and burned one of the
    # few model turns.  Put the interpreter that runs the product first on PATH.
    env = dict(os.environ)
    interpreter_dir = str(Path(sys.executable).parent)
    sep = os.pathsep
    path_entries = [entry for entry in env.get('PATH', '').split(sep) if entry]
    if interpreter_dir and interpreter_dir not in path_entries:
        path_entries = [interpreter_dir, *path_entries]
    if os.name == 'nt':
        # Windows has no /bin/bash and no python3.exe: use Git Bash / Git sh
        # (with its usr\bin coreutils on PATH) and a python3 alias so the
        # model-authored POSIX commands actually run.  PowerShell is the
        # last-resort fallback when no POSIX shell is installed.
        from partner._compat import ensure_python_alias, find_posix_shell, posix_shell_argv

        ensure_python_alias()
        shell = find_posix_shell()
        if shell:
            shell_dir = str(Path(shell).parent)
            extra = [shell_dir]
            for sibling in ('cmd', 'mingw64/bin', 'usr/local/bin'):
                candidate = str((Path(shell_dir) / '..' / sibling).resolve())
                if os.path.isdir(candidate) and candidate not in extra:
                    extra.append(candidate)
            for item in reversed(extra):
                if item and item not in path_entries:
                    path_entries.insert(0, item)
            env['PATH'] = sep.join(path_entries)
            argv = posix_shell_argv(command, shell)
            popen_kwargs = {'cwd': cwd, 'stdout': capture, 'stderr': subprocess.STDOUT,
                            'start_new_session': True, 'env': env}
        else:
            env['PATH'] = sep.join(path_entries)
            argv = ['powershell', '-NoProfile', '-NonInteractive', '-Command',
                    "$ErrorActionPreference='Continue'; " + command]
            popen_kwargs = {'cwd': cwd, 'stdout': capture, 'stderr': subprocess.STDOUT,
                            'start_new_session': True, 'env': env}
    else:
        env['PATH'] = ':'.join(path_entries)
        argv = 'set -o pipefail\n' + command
        popen_kwargs = {'shell': True, 'executable': '/bin/bash', 'cwd': cwd,
                        'stdout': capture, 'stderr': subprocess.STDOUT,
                        'start_new_session': True, 'env': env}
    with capture:
        proc = subprocess.Popen(argv, **popen_kwargs)
        timed_out = False
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        # A shell must not leave an untracked '&' child after its receipt.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        capture.flush()
        total = capture.seek(0, os.SEEK_END)
        capture.seek(max(0, total-24000))
        output = capture.read().decode('utf-8', errors='replace')
    return {'pid': proc.pid, 'exit_code': proc.returncode, 'timed_out': timed_out,
            'executed': True, 'elapsed_seconds': time.monotonic() - start,
            'output':output, 'stdout_bytes':total,
            'output_path':str(output_path) if output_path else '', 'output_truncated':total>24000}


# ---- 56d/56e: 确定性 action 支持（write_file / arxiv_search / read_file），不依赖模型生成 shell ----
_ACTION_RE = re.compile(r'\{\s*"action"\s*:\s*"(?:write_file|arxiv_search|read_file)"')


def _extract_json_action(raw: str):
    """从模型输出提取 {"action": ...} JSON，容忍多行/前后文字/字符串内括号嵌套。"""
    for m in re.finditer(_ACTION_RE, raw or ''):
        start = m.start()
        depth = 0
        in_str = False
        esc = False
        i = start
        while i < len(raw):
            ch = raw[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(raw[start:i + 1])
                            return obj if obj.get('action') in {'write_file', 'arxiv_search', 'read_file'} else None
                        except Exception:
                            break
            i += 1
    return None


def _recover_first_file(raw: str, work: Path):
    """从被截断的 write_files JSON 提取第一个文件对象并尽量解转义落盘。

    qwen 的长 content JSON 输出在 ~300 token 处被 ollama 截断（7 次实证），
    JSON 未闭合导致 json.loads 失败、动作无法执行。提示重试无效（模型固化
    输出该格式），改为直接从残片中恢复部分内容：content 的 JSON 转义字符串
    内部只有 \\" 而无裸引号，所以第一个裸引号即 content 结束（或到 raw 结尾）。
    返回 (已落盘绝对路径, 解转义内容)；失败返回 (None, None)。
    """
    m = re.search(r'"files"\s*:\s*\[\s*\{[^{}]*?"path"\s*:\s*"([^"]+)"\s*,\s*"content"\s*:\s*"', raw)
    if not m:
        return None, None
    fp = str(m.group(1))
    body = raw[m.end():]
    i = 0
    while i < len(body):
        if body[i] == '"' and (i == 0 or body[i - 1] != '\\'):
            break
        i += 1
    content_raw = body[:i]
    content = None
    try:
        content = json.loads('"' + content_raw + '"')
    except Exception:
        pass
    if content is None:
        content = (content_raw.replace('\\n', '\n').replace('\\"', '"')
                   .replace('\\\\', '\\').replace('\\/', '/'))
    if len(str(content).strip()) < 20:
        return None, None
    try:
        dest = Path(fp).resolve()
        work_res = Path(work).resolve()
        if dest != work_res and work_res not in dest.parents:
            return None, None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(str(content), encoding='utf-8')
        return str(dest), str(content)
    except Exception:
        return None, None


def _write_file_action(obj: dict, work: Path) -> str:
    """write_file：路径必须限定在当前 job 工作目录内，防止逃逸。"""
    params = obj.get('params') if isinstance(obj.get('params'), dict) else {}
    path = str(params.get('path') or obj.get('path') or '').strip()
    content = params.get('content') if params.get('content') is not None else obj.get('content') or ''
    if not path:
        return '{"action":"write_file","error":"path missing"}'
    target = Path(path).resolve()
    work_root = Path(work).resolve()
    if not str(target).startswith(str(work_root)):
        return '{"action":"write_file","error":"path outside work dir, refused"}'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding='utf-8')
    rel = target.relative_to(work_root)
    return (f'已执行 write_file → {rel}（{len(content)} 字符）已写入并落盘，'
            f'下一轮直接读取该文件继续即可。')


def _arxiv_search_action(obj: dict, work: Path) -> str:
    """arxiv_search：确定性 arXiv API 检索，结果存 arxiv_results.json。

    (2026-10-28 修复空转检索) query 合法性闸门：文件名/路径/内部标识符
    不是研究主题，直接拒绝不发请求——R2 续轮实测 execute 拿本地文件名
    "consumption.json" 去 arXiv 检索 0 结果，浪费整轮。特征：含路径分隔符、
    常见文件后缀、job_/flow_/msg_ 前缀，或无空格的短标识符串。
    """
    import urllib.request
    import urllib.parse
    import xml.etree.ElementTree as ET
    params = obj.get('params') if isinstance(obj.get('params'), dict) else {}
    query = str(params.get('query') or obj.get('query') or '').strip()
    if not query:
        return '{"action":"arxiv_search","error":"query missing"}'
    if (re.search(r'[/\\]|\.(?:json|csv|py|txt|md|npy|h5)$', query, flags=re.I)
            or re.search(r'\b(?:job_|flow_|msg_|evt_|round_|sample_)[A-Za-z0-9_-]+', query)
            or (' ' not in query and len(query) < 40 and not re.search(r'[^\x00-\x7f]', query))):
        return ('{"action":"arxiv_search","error":"query 是文件名/路径/内部标识符特征，'
                '禁止检索文件名；应直接消费工作目录与本轮已有产物，或用研究主题'
                '（如 domain shift calibration age prediction）作为检索词"}')
    q = urllib.parse.quote(f'all:"{query}"')
    url = f'http://export.arxiv.org/api/query?search_query={q}&max_results=5'
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            xml_text = r.read().decode('utf-8', errors='replace')
    except Exception as e:
        return f'{{"action":"arxiv_search","error":"api call failed: {e}"}}'
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    root = ET.fromstring(xml_text)
    entries = []
    for e in root.findall('a:entry', ns):
        entries.append({
            'title': (e.findtext('a:title', default='', namespaces=ns) or '').strip(),
            'id': (e.findtext('a:id', default='', namespaces=ns) or '').strip(),
            'summary': (e.findtext('a:summary', default='', namespaces=ns) or '').strip()[:400],
        })
    out = work / 'arxiv_results.json'
    out.write_text(json.dumps({'query': query, 'results': entries, 'count': len(entries)},
                              ensure_ascii=False, indent=2), encoding='utf-8')
    rel = out.relative_to(work.resolve())
    return (f'已执行 arxiv_search → {len(entries)} 篇论文元数据（标题/ID/摘要）'
            f'写入 {rel}，读取该文件使用真实检索结果。')


def _read_file_action(obj: dict, work: Path) -> str:
    """read_file：读取工作目录/检索源文件内容并回填（截断到预算，支持 offset）。
    路径限定当前 job 工作目录与 sources 子目录，防止读越界。"""
    params = obj.get('params') if isinstance(obj.get('params'), dict) else {}
    path = str(params.get('path') or obj.get('path') or '').strip()
    if not path:
        return '{"action":"read_file","error":"path missing"}'
    target = Path(path).resolve()
    work_root = Path(work).resolve()
    sources_root = work_root.parent / 'sources'
    try:
        target.relative_to(work_root)
        inside = True
    except ValueError:
        inside = False
    try:
        target.relative_to(sources_root)
        inside_sources = True
    except ValueError:
        inside_sources = False
    if not (inside or inside_sources):
        return f'{{"action":"read_file","error":"path outside work dir: {path[:80]}"}}'
    if not target.is_file():
        return f'{{"action":"read_file","error":"file not found: {path[:80]}"}}'
    try:
        text = target.read_text(encoding='utf-8', errors='replace')
    except OSError as e:
        return f'{{"action":"read_file","error":"read failed: {e}"}}'
    offset = int(params.get('offset') or obj.get('offset') or 0)
    limit = min(int(params.get('limit') or obj.get('limit') or 12000), 12000)
    if offset > len(text):
        return f'{{"action":"read_file","error":"offset {offset} beyond length {len(text)}"}}'
    chunk = text[offset:offset + limit]
    rel = target.relative_to(work_root) if inside else target.relative_to(sources_root)
    return (f'已读取 {rel}（总长 {len(text)} 字符，返回 offset={offset} 起 {len(chunk)} 字符）：\n'
            f'{chunk}\n[如需读取后续内容，用 offset={offset + limit} 再次 read_file]')


def _execute_action(obj: dict, work: Path) -> str:
    a = obj.get('action')
    if a == 'write_file':
        return _write_file_action(obj, work)
    if a == 'arxiv_search':
        return _arxiv_search_action(obj, work)
    if a == 'read_file':
        return _read_file_action(obj, work)
    return f'{{"action":"{a}","error":"unsupported"}}'


def _parse_allowed_cross_job_refs(prompt: str) -> list[str]:
    """Parse bounded cross-job evidence paths without letting malformed refs raise."""

    match = re.search(r'运行器允许的跨 Job 证据路径=(\[[^\n]*\])', prompt)
    if not match:
        return []
    try:
        raw = json.loads(match.group(1))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for value in raw:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text or len(text) > 1024 or any(ch in text for ch in "\n\r`"):
            continue
        try:
            out.append(str(Path(text).resolve()))
        except (OSError, ValueError):
            continue
    return out


def execute(adapter, prompt: str, *, seconds: float = 480, max_turns: int | None = None,
            command_seconds: float = 300) -> str:
    # Four model turns were routinely consumed by input inspection and one
    # format repair before a scientific action began.  Scale the cognitive
    # allowance with the frozen wall budget while retaining a hard ceiling;
    # completed command receipts remain the actual replay boundary.
    # (2026-10-12) A 6-turn default exhausted on literature/scan actions that
    # needed fetch + parse + verify; raise the floor and tie turns to minutes.
    if max_turns is None:
        # (2026-10-23) 提速：qwen3.6:27b 本地 CPU 推理单次 4-10min，多轮循环
        # 会把 execute 拖到 1-2h。上限 24→12，普通动作 6-8 轮足够：
        # 截断恢复存档/正文直出都会立即结束循环，不需要 19 轮空转。
        max_turns = max(8, min(16, 4 + int(float(seconds) // 90)))
    from partner.kernel import ports as _ports
    # Anchor to the explicit prompt metadata line: historical execution text in
    # 已核实上下文 may contain phrases like “本工作目录：`file.json`” and must
    # never be mistaken for the work-directory declaration.
    match = re.search(r'(?m)^工作目录\s*[=:：]\s*([^\n]+)', prompt)
    work = Path(match.group(1) if match else adapter.workspace).resolve()
    work.mkdir(parents=True, exist_ok=True)
    audit_match = re.search(r'(?m)^运行时审计目录\s*[=:：]\s*([^\n]+)', prompt)
    audit_root = Path(audit_match.group(1) if audit_match else work).resolve()
    audit = audit_root / '.execution'
    audit.mkdir(parents=True, exist_ok=True)
    checkpoint = audit / 'checkpoint.json'
    saved = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    if saved.get('state') == 'completed':
        return saved['answer']
    if saved.get('inflight'):
        raise RuntimeError('interrupted command has unknown effects; automatic replay refused')
    # (2026-10-27 问题84c-9) 本地指标计算硬闸：prompt 含本轮用户目标全文，
    # 若目标明确要求计算真实指标（MAE/RMSE/误差/对照等），execute 必须直接
    # 从工作目录/项目数据读取并计算，禁止 arxiv_search 检索（flow_af65ee/
    # flow_807afb/flow_caa8 三连实证：续轮 execute 全部空转检索文件名并 0 结果，
    # 浪费 20+ 分钟/轮）。提示词软约束被 qwen 无视，改为机制级拒绝。
    # (2026-10-27 84c6e 实证) 续轮 execute 会恢复旧 checkpoint 的 conversation
    # （R2 checkpoint 累积 4269 轮），仅按 prompt 判 _force_local 会漏判——
    # 只要 prompt 或已恢复对话回看区含有指标要求，即视为本地计算轮。
    # (2026-10-28 二修) 回看窗口 8000→30000：R2 续轮实测对话尾部无 MAE/RMSE
    # 字样（尾部是最后动作回执），指标要求在前部，8000 窗口漏检导致 execute
    # 空转检索文件名。扩窗后覆盖整段核心历史。
    _history_probe = str(saved.get('conversation') or '')[-30000:]
    _force_local = bool(re.search(r'MAE|RMSE|指标|误差|对照表|分组.*(MAE|RMSE)|MAE/RMSE',
                                  prompt or '', flags=re.I)) or \
                   bool(re.search(r'MAE|RMSE|指标|误差|对照表|MAE/RMSE',
                                  _history_probe, flags=re.I))
    conversation = saved.get('conversation') or (prompt + '\n仅执行已选的一个有界动作，不完成整个项目。'
        '\n命令用 <bash>...</bash> 包裹。生成脚本后必须真正运行，并检查退出码和数据。'
        '不得用写结论、复制旧文件或文件存在冒充实验。所有新业务产物写入给定工作目录。'
        '不得把候选输出写成常量名单来代替用户要求的生成算法。种子或对照可明确标记为输入，但候选必须来自可复现的真实生成、搜索或变换，并记录来源。'
        '复用中间产物前核对来源输入、参数、坐标/索引及单位一致性，不能因文件名相同就当作当前输入的处理结果。'
        '依赖失败先依据真实 API 修复。不得用伪工具、硬造输入或替代评分冒充指定计算；简化替代必须明确方法与局限，不能借此宣称原实验通过。'
        '不要用nohup、后台&或setsid脱离任务；系统已提供后台执行和取消管理。'
        'timed_out=true 回执表示该命令进程组已被系统停止，不必再 pkill；pkill -f 匹配整条命令文本可能误杀当前 shell，阻止后续修正代码写入。'
        f'本动作总预算{seconds}秒、最多{max_turns}次模型交互，普通命令最多{command_seconds}秒；明确写timeout N的长计算可申请更长，但不得超过动作剩余总预算。大计算分小批并逐项保存结果。'
        '新管线先用一个输入跑通到最终产物并读取核验，再扩批量。相同接口/格式异常连续出现时立即停止该批并修复，不要重复几十次同一错误；已完成的结果逐项持久保存。'
        '将必要源码和环境信息批量读取，通常3次探查后应尝试主计算，不能反复列目录耗尽交互次数。'
        '调研/文献检索类任务：第一轮就直接使用下方确定性动作 arxiv_search 检索，禁止先用 ls/find/exists 探查目录——检索结果会真实写入工作目录并回填给你；随后读取检索结果并立即进入逐篇总结与落盘。'
        '文件检索限于已知项目、安装目录，禁止全盘 find /；环境检查用短 timeout。'
        '结束时写真实结果、证据路径和下一步。不要把思考过程当答案。'
        '(2026-10-25 问题83f) 不要自行生成最终 PDF 报告：报告由系统的报告节点'
        '（呈现层）在任务收尾时统一撰写与渲染（含文献风格图与逐轮迭代总结）。'
        '你只需把本轮真实结果、指标、预测、证据路径落盘为工作目录里的结构化'
        '文件（metrics.json/predictions.csv 等），报告会自动读取这些产物。'
        '(2026-10-25 问题83g) 复核/收尾类任务快速通过：若本轮任务只是核对已有'
        '产物（文件存在、哈希、行数、指标可复算），核对完成即输出复核结论'
        '（PASS/FAIL + 证据）并结束，不要反复读取同一批文件消耗模型轮次；'
        '不需要重算、不需要为新报告堆砌"新产出"。'
        + ('\n【本地计算硬约束（本轮目标要求真实指标计算）】禁止 arxiv_search 与任何文献检索：'
           '直接从工作目录和项目数据读取预测/标签文件，用 python3 bash 命令计算所需指标'
           '（MAE/RMSE 等）并把结构化结果 JSON 落盘。检索文件名/项目 ID 不是有效动作，'
           '系统会直接拒绝 arxiv_search。' if _force_local else '')
        + '\n可用确定性动作（直接输出 JSON 即可，系统会真实执行并回填结果，无需 shell）：'
        '\n1. {"action":"arxiv_search","query":"<检索词>"} → 调 arXiv API 检索论文元数据'
        '（标题/ID/摘要），结果自动保存为 工作目录/arxiv_results.json；'
        '\n2. {"action":"write_file","path":"<工作目录内绝对路径>","content":"<文本>"} → 真实落盘写文件；'
        '\n3. {"action":"read_file","path":"<工作目录/sources 内文件路径>","offset":0,"limit":12000} '
        '→ 读取已检索论文源或已生成文件的内容（长文件分多次读）；'
        '\n4. {"action_type":"write_files","files":[{"path":"<工作目录内绝对路径>","content":"<文本>"}]} '
        '→ 批量真实落盘（兼容格式）；**content 必须为短文本（≤500 字符）**，'
        '只用于 input_consumption 等小记录文件；'
        '\n写内容较多的文件（调研分析、报告正文、长 JSON）必须用 '
        '<bash> 命令：python3 - <<\'EOF\'\n...写文件代码...\nEOF\n（heredoc 方式），'
        '不要用 write_files 长 content——长 JSON 的转义字符串极易被输出截断导致文件丢失；'
        '\n其余业务动作必须用 <bash>...</bash> 命令执行并检查退出码。'
        '确定性动作执行后直接读取其生成的文件继续下一步。'
        '每次只输出一个 JSON 动作或一条 <bash> 命令，不要输出 thought/plan/多个动作；'
        '命令必须用 <bash>...</bash> 包裹（系统也会识别 {"command": "<shell 命令>"} 形式的 JSON 代码块，但优先用 <bash>）；'
        '不要输出原生工具调用标记（DSML/invoke/parameter/function_calls）；'
        '读取 .zstd 压缩文件（如 DSH 会话 session.v4.jsonl.zstd）可用 python3 的 zstandard 模块'
        '（zstandard.ZstdDecompressor().decompress(bytes)，环境已装）；'
        '命令若包含中文，把脚本写成文件（python3 - <<\'EOF\'）并在脚本首行 sys.stdout.reconfigure(encoding="utf-8", errors="replace")；'
        '当前 cwd 已是本动作的执行工作目录，直接用相对路径或绝对路径读写，'
        '不要 cd 占位路径（如 工作区/state/event_runtime/work/[任务]/[流程]/execute）；'
        '输出超过 3000 字符时，先输出最关键的落盘动作。'
        '\n正文直出模式：当本轮工作已完成、该输出的结论已经成型时，'
        '你可以直接输出最终分析正文（Markdown/纯文本，禁止 JSON 转义、禁止 bash、'
        '禁止“我将/接下来/计划”等计划口吻），系统会自动把这段正文保存为'
        ' 工作目录/调研结论.md 并视为产物完成。只有还需要读取文件、检索、执行命令等'
        '中间步骤时，才输出短 JSON 动作或 <bash> 命令。'
        '【本地模型性能约束】正文一次最多 1500 字（约 2000 tokens）；'
        '内容只写核心结论、关键论据和证据路径，不要流水账、不要重复已知信息、'
        '不要输出思考过程。写完后立即停止输出，系统会把要点展开为正式报告。')
    # (2026-10-19) 验收判据（done_when）前置注入：规划/冻结动作若已给出本轮
    # 验收标准，把它放进对话头部，让循环每轮都知道"做到什么算完成"，
    # 避免模型在无限探索中耗尽预算。
    _criteria = [ln.strip() for ln in (prompt or '').splitlines()
                 if re.search(r'验收|done_when|成功标准|acceptance|判据', ln)
                 and len(ln.strip()) < 400]
    if _criteria:
        conversation = (conversation
                        + '\n【本轮验收判据（done_when，完成标准）】\n'
                        + '\n'.join(_criteria[:8])
                        + '\n达到这些判据即输出最终结果并结束；未全部达到时继续推进真实动作，'
                          '但不要在已达成判据后重复劳动。')
    # (2026-10-27 84c6e 实证) 续轮恢复旧 checkpoint 对话时，初始构造阶段的
    # 【本地计算硬约束】段落不在已恢复的 conversation 里，LLM 无从得知。
    # _force_local 命中即把硬约束补进对话（机制层拦截仍是最终兜底）。
    if _force_local and conversation and '本地计算硬约束' not in conversation[-4000:]:
        conversation += ('\n【本地计算硬约束（本轮目标要求真实指标计算）】禁止 arxiv_search 与任何文献检索：'
                         '直接从工作目录和项目数据读取预测/标签文件，用 python3 bash 命令计算所需指标'
                         '（MAE/RMSE 等）并把结构化结果 JSON 落盘。检索文件名/项目 ID 不是有效动作，'
                         '系统会直接拒绝 arxiv_search。')
    deadline = time.monotonic() + seconds
    history = saved.get('commands', [])
    # The cycle can freeze an early arm and explicitly forbid future-round
    # work.  Enforce that boundary below the model so a long overall request
    # cannot tempt the action agent to start candidate or learning work early.
    baseline_only = (bool(re.search(r'"forbidden_future_round_execution"\s*:\s*true',prompt,re.I))
                     and bool(re.search(r'"round_number"\s*:\s*1',prompt,re.I))
                     and bool(re.search(r'baseline',prompt,re.I)))
    # Job IDs are embedded in Chinese prose.  The former delimiter based
    # expression also consumed a trailing Chinese full stop (for example
    # ``job_xxx。需要记录``), so paths owned by the *current* job were rejected
    # as foreign.  Match the actual identifier grammar instead.
    current_job_id = _job_id_from_prompt(prompt)
    allowed_cross_job_refs = _parse_allowed_cross_job_refs(prompt)
    for turn in range(max_turns):
        feedback_path = getattr(adapter, 'execution_feedback_path', '')
        if feedback_path and Path(feedback_path).is_file():
            data = Path(feedback_path).read_bytes()
            fingerprint = hashlib.sha256(data).hexdigest()
            receipt = audit / f'operator_feedback_{fingerprint}.json'
            if not receipt.exists():
                feedback = json.loads(data)
                if feedback.get('source_kind') == 'authorized_operator_feedback':
                    conversation += '\n运行期间新增监督反馈（保留原预算与已执行回执，先核实所述事实，不重复成功动作）：\n' + json.dumps(feedback, ensure_ascii=False)[:12000]
                    write_json(checkpoint, {'state':'running', 'commands':history, 'conversation':conversation, 'inflight':None})
                    write_json(receipt, {'source':feedback_path, 'sha256':fingerprint, 'observed_at':time.time(), 'feedback':feedback})
        remaining = deadline - time.monotonic() - 3
        if remaining <= 0:
            break
        raw = ''
        # One normal generation plus, only for a length-truncated response,
        # one schema-preserving retry.  The former 3 x 32 loop spent most of a
        # long run asking the model to restate shell syntax instead of making
        # research decisions.
        for attempt in range(2):
            remaining = deadline - time.monotonic() - 3
            if remaining <= 0:
                break
            live_budget = (f'\n运行器实际剩余预算：约{int(remaining)}秒，本动作尚余{max_turns-turn}次模型交互。'
                '已完成的步骤不要重做，优先完成已选动作的最小真实结果；时间不足则保留进度并如实说明未完成。')
            _ctx_for_call = _compact_conversation(conversation + live_budget)
            raw = _ports.direct_api().chat(_ctx_for_call, max_tokens=4000, purpose='action',
                timeout=min(300, remaining), workspace=adapter.workspace,
                task_id=getattr(adapter,"task_id",""), project_id=getattr(adapter,"project_id",""),
                event_type="project.action_execute")
            usage = _ports.direct_api().get_last_usage()
            text = re.sub(r'<(think|analysis)>.*?</\1>', '', raw or '', flags=re.S | re.I).strip()
            if text and not re.search(r'</?(think|analysis)>', text, re.I) and usage.get('finish_reason') != 'length':
                raw = text
                break
            raw = ''
            # A provider hard-timeout/empty response is not repaired by
            # replaying the same large prompt three times.  Fall through to
            # the compact frozen-action rescue immediately.  Only a length
            # truncation benefits from another full-context attempt.
            if usage.get('finish_reason') != 'length':
                break
            if attempt < 1:
                time.sleep(max(0, min(2 ** attempt, deadline - time.monotonic() - 3)))
        if not raw:
            # Once commands have produced a parseable artifact, an empty
            # provider response is a missing terminal narration rather than
            # a reason to spend another three 90-second calls.  The narrow
            # recovery below still requires a successful command receipt and
            # a valid artifact; downstream verify/Settlement judge meaning.
            if history:
                from partner.runtime.artifact_checks import inspect_artifacts
                if _business_data_checks(inspect_artifacts(work)):
                    break
            # Long context may consume a provider response before the first
            # command. Retry once with the frozen action only, preserving the
            # contract while dropping unrelated project memory.
            selected = re.search(r'已选动作=(\{[^\n]+\})', prompt)
            compact = (
                '执行已经冻结的单一项目动作。不要解释或规划，立即给出一个完整的动作：'
                '优先输出 {"action":"write_file",...} 这类 JSON 确定性动作（系统会真实执行并回填），'
                '否则给出一个完整的 <bash>...</bash> 命令；命令必须生成真实、可解析的业务产物。\n'
                + ('冻结动作=' + selected.group(1) + '\n' if selected else '')
                + f'工作目录={work}\n禁止修改 Partner 框架或凭据；失败时返回明确错误。'
            )
            remaining = deadline - time.monotonic() - 3
            if remaining > 5:
                # Compact recovery is the single permitted format repair.
                for rescue_attempt in range(1):
                    remaining = deadline - time.monotonic() - 3
                    if remaining <= 5:
                        break
                    rescue = _ports.direct_api().chat(_compact_conversation(compact, cap=30000),
                        max_tokens=4000, purpose='action',
                        timeout=min(300, remaining), workspace=adapter.workspace,
                        task_id=getattr(adapter,"task_id",""), project_id=getattr(adapter,"project_id",""),
                        event_type="project.action_execute")
                    raw = re.sub(r'<(think|analysis)>.*?</\1>', '', rescue or '', flags=re.S | re.I).strip()
                    if raw:
                        break
            if not raw:
                break
        # 56d/56e: 优先执行确定性 action（write_file/arxiv_search），不依赖 shell 生成
        action_obj = _extract_json_action(raw)
        if action_obj:
            action_kind = str(action_obj.get('action') or action_obj.get('action_type') or '')
            if action_kind == 'write_files':
                # (2026-10-22) qwen 常见批量落盘格式：
                # {"action_type":"write_files","files":[{"path":...,"content":...},...]}
                # 系统真实执行落盘（防路径逃逸，限定工作目录）。
                # (2026-10-23) 硬限制：qwen 的长 content JSON 输出在 ~300 token 处
                # 被 ollama 截断（转义字符串不稳定）导致文件丢失。content>500 字符
                # 的文件拒绝走 write_files，强制 LLM 改用 bash heredoc 写。
                for fi in (action_obj.get('files') or []):
                    fp = str(fi.get('path') or '')
                    content = str(fi.get('content') or '')
                    if not fp:
                        continue
                    if len(content) > 500:
                        conversation += (f'\n[content 超长] {Path(fp).name} 的内容 {len(content)} 字符'
                            ' >500，write_files 长内容会被输出截断。'
                            '请改用 <bash> 命令（python3 heredoc）写该文件，不要用 write_files。')
                        history.append({'command': 'content_too_long', 'exit_code': 1,
                                        'output': f'{Path(fp).name} too long; use bash heredoc'})
                        write_json(checkpoint, {'state':'running', 'commands':history,
                                                'conversation':conversation, 'inflight':None})
                        continue
                    try:
                        dest = Path(fp).resolve()
                        work_res = Path(work).resolve()
                        if dest != work_res and work_res not in dest.parents:
                            conversation += f'\n[路径拒绝] {fp} 在工作目录外，未写入。'
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(content, encoding='utf-8')
                        conversation += f'\n[落盘] {fp}（{dest.stat().st_size} 字节）'
                    except Exception as e:  # noqa: BLE001
                        conversation += f'\n[落盘失败] {fp}: {e}'
                history.append({'command': 'write_files', 'exit_code': 0,
                                'output': 'write_files executed'})
                write_json(checkpoint, {'state':'running', 'commands':history,
                                        'conversation':conversation, 'inflight':None})
                continue
            if action_kind not in ('write_file', 'arxiv_search', 'read_file'):
                # (2026-10-22) 旧式 action:"execute"+parameters.commands（qwen 常见
                # 输出：thought/plan 占满输出且 commands 数组被截断，导致只读不写
                # 空转）。兼容解析：把 commands 当作 bash 命令序列执行，让读/写命令
                # 真实落地；执行回填后再走下面的强制产物约束。
                legacy_cmds = ((action_obj.get('parameters') or {}).get('commands')
                               or action_obj.get('commands') or [])
                if isinstance(legacy_cmds, list) and legacy_cmds and action_kind == 'execute':
                    legacy = '\n'.join(str(c) for c in legacy_cmds if str(c).strip())
                    if legacy.strip():
                        receipt_lines = []
                        for cmd in (str(c) for c in legacy_cmds if str(c).strip()):
                            res = run_command(cmd, str(work),
                                              command_budget(cmd, command_seconds,
                                                             deadline - time.monotonic() - 3),
                                              audit / f"legacy_{len(receipt_lines):03d}.log")
                            rtext = (res.get('output') or '')[-1500:]
                            receipt_lines.append(f'$ {cmd[:300]}\n{rtext}')
                        legacy_receipt = '\n'.join(receipt_lines) or '[no output]'
                        conversation += '\n' + legacy_receipt
                        if re.search(r'cat |read_file|阅读|读取', ' '.join(str(c) for c in legacy_cmds[:2]), re.I):
                            conversation += ('\n【下一步必须产出文件】你已读取来源内容。现在必须基于读取到的内容'
                                '进行分析，并输出 write_file action 或 python/bash 命令，将调研/业务产物'
                                '（如 research_findings.json 或 结果.md）写入工作目录。未产出真实文件'
                                '不得结束本轮；禁止只说结论不落盘。')
                        history.append({'command': 'legacy_execute', 'exit_code': 0,
                                        'output': legacy_receipt[:500]})
                        write_json(checkpoint, {'state':'running', 'commands':history,
                                                'conversation':conversation, 'inflight':None})
                        continue
                # 其它未知动作：不执行，回填格式约束让 LLM 重新输出确定性动作
                conversation += ('\n[动作格式错误] action="%s" 不是确定性动作。只允许输出单个 JSON：'
                    '{"action":"write_file"|"arxiv_search"|"read_file",...}。'
                    '禁止 thought/plan/多命令/旧 execute 格式；单个 JSON 不超过 1000 字符。'
                    % action_kind[:40])
                history.append({'command': f"action:{action_kind}", 'exit_code': 1,
                                'output': 'unsupported action kind; retry with write_file/arxiv_search/read_file'})
                write_json(checkpoint, {'state':'running', 'commands':history,
                                        'conversation':conversation, 'inflight':None})
                continue
            # (2026-10-27 问题84c-9) 本地计算闸门兜底：即使 LLM 无视提示硬约束
            # 仍输出 arxiv_search，机制层也直接拒绝（不消耗 API 轮次去检索文件
            # 名/ID）。拒绝信息回填到对话，LLM 下一轮会转为本地读取+计算。
            # (2026-10-27 84c6e 实证) 拦截必须在 _execute_action 之前：
            # 原实现先执行检索再替换回执，arxiv_results.json 已真实落盘，
            # 空转产物仍会被业务闸门判为实质产出（R2/R3 连续两轮复现）。
            if _force_local and action_kind == 'arxiv_search':
                action_receipt = ('{"action":"arxiv_search","error":"本地计算硬约束：'
                    '本轮目标要求真实指标计算（MAE/RMSE 等），禁止文献检索。'
                    '检索动作已被系统直接拒绝（未消耗检索 API）。'
                    '请直接从工作目录/项目数据读取预测与标签文件，用 python3 bash 命令'
                    '计算并落盘结构化指标 JSON。"}')
            else:
                action_receipt = _execute_action(action_obj, work)
            conversation += '\n' + action_receipt
            # (2026-10-22) read_file 后强制续写产物：读来源只是中间步骤，
            # 若下一轮 LLM 只叙述"已读取"而不产出文件，execute 会再次
            # 以 business_delta=False 收尾。读取成功即注入下一步约束，
            # 让下一轮必须 write_file 落盘业务产物。
            if action_obj.get('action') == 'read_file' and ('已读取' in action_receipt or '已返回' in action_receipt):
                conversation += ('\n【下一步必须产出文件】你已读取来源内容。现在必须基于读取到的内容进行'
                    '分析，并输出 write_file action，将调研/业务产物（如 research_findings.json 或'
                    '结果.md）写入工作目录。未产出真实文件不得结束本轮；禁止只说结论不落盘。')
            history.append({'command': f"action:{action_obj.get('action')}",
                            'exit_code': 0, 'output': action_receipt[:500]})
            write_json(checkpoint, {'state':'running', 'commands':history,
                                    'conversation':conversation, 'inflight':None})
            continue
        # (2026-10-23) qwen 长 content JSON 输出必被 ollama 截断（7 次实证），
        # 提示重试无效（模型固化输出该格式）。直接做截断恢复：从残片提取
        # files[0] 的部分内容落盘为业务产物 → business_delta 可判 true，
        # verify/route 再决定续轮补齐；不进入无限重试循环。
        if re.search(r'"action(?:_type)?"\s*:\s*"(?:write_files|write_file|arxiv_search|read_file)"', raw, re.I):
            fp, content = _recover_first_file(raw, work)
            if fp and content:
                conversation += f'\n[截断恢复存档] {fp}（{Path(fp).stat().st_size} 字节，内容可能不完整）'
                history.append({'command': 'recovered_artifact', 'exit_code': 0, 'output': fp})
                write_json(checkpoint, {'state': 'completed', 'answer': raw, 'commands': history,
                                        'conversation': conversation, 'inflight': None})
                return raw
            # 无内容可恢复：不循环重试（模型不听），原样存档兜底后结束本轮
            artifact_path = work / '调研结论.md'
            try:
                artifact_path.write_text(raw, encoding='utf-8')
                conversation += f'\n[截断存档兜底] {artifact_path}（{artifact_path.stat().st_size} 字节）'
                history.append({'command': 'recovered_artifact', 'exit_code': 0,
                                'output': str(artifact_path)})
            except Exception as _e:  # noqa: BLE001
                conversation += f'\n[截断存档失败] {_e}'
            write_json(checkpoint, {'state': 'completed', 'answer': raw, 'commands': history,
                                    'conversation': conversation, 'inflight': None})
            return raw
        blocks = adapter._extract_commands(raw)
        if not blocks:
            # Models sometimes emit native tool-call markup instead of <bash>.
            # Convert it deterministically so receipts/audit still apply.
            blocks = _dsml_to_commands(raw, work)
        if any(re.search(r"(?im)^\s*</?(?:parameter|invoke|bash|command)\b", block) for block in blocks):
            blocks = []
        if not blocks and re.search(r'<(?:/?(?:bash|invoke|parameter|tool_call|function_calls))\b|```(?:bash|sh|shell)\s*\n', raw, re.I):
            conversation += ('\n上一条输出不是可执行的完整命令，也不是最终答案。'
                '请将尚未执行的命令重新输出为 <bash>纯 shell 命令</bash>，'
                '不要嵌套 parameter/invoke 标签；不要重做已取得执行回执的命令。\n错误输出：' + raw)
            write_json(checkpoint, {'state':'running', 'commands':history,
                                   'conversation':conversation, 'inflight':None})
            continue
        if not blocks:
            _system_artifacts = {'execution_contract.json', '执行结果.md',
                                 'checkpoint.json', 'artifact_read_receipt.json',
                                 'operator_feedback_*.json', 'gap_report.json',
                                 'verified_project_artifacts.json'}
            artifacts = [p for p in work.rglob('*') if p.is_file()
                         and '.execution' not in p.parts
                         and p.name not in _system_artifacts]
            planning_only = bool(re.search(r"(?i)(?:^|\n)(?:I'll|I will|Let me|Looking at|接下来|我将|让我|计划)", raw.strip())
                                           or re.search(r'(?i)\b(I will|I will now|Let me|Here is my plan|计划如下|第一步|步骤)', raw)
                                           or re.search(r'```(?:python|bash|sh|shell)', raw))
            explicit_failure = bool(re.search(r'未完成|无法|失败|阻塞|cannot|unable|blocked|failed',raw,re.I))
            # (2026-10-29 SPEED_8c 三连实证) 伪失败检测：prompt 已给出【项目数据根】
            # 与【数据根实际内容】目录清单（数据真实存在）时，LLM 正文若以
            # "数据缺失/无输入/文件不存在"为由宣告结束，是惰性放弃而非真实失败
            # （实测三次：execute 遇第一个障碍就输出 "missing required input data"
            # 并正文直出收尾，从不读取已注入清单的数据文件）。这类伪失败必须被
            # 驳回并要求继续读取数据根，不能存档为最终产物。
            _data_root_listed = '【数据根实际内容】' in (prompt or '')
            _fake_failure = bool(_data_root_listed and re.search(
                r'missing|no input|not exist|does not exist|no data|empty work|数据缺失|无输入|不存在|没有数据',
                raw, re.I))
            if not history or planning_only or (not artifacts and not explicit_failure) or _fake_failure:
                if _fake_failure:
                    conversation += ('\n【伪失败驳回】上文已提供【项目数据根】和【数据根实际内容】目录清单，'
                                     '数据文件真实存在。禁止以"数据缺失/无输入/文件不存在"为由结束本轮。'
                                     '请直接读取数据根中列出的文件（如 *prediction*.csv，表头含 '
                                     'sample_id/actual_age/predicted_age/test_source）执行分组计算，'
                                     '并把真实指标 JSON 落盘。')
                    conversation += ('\n刚才是计划性文字或没有本轮产物，不能作为完成回执。已执行命令不必重跑。')
                elif not history:
                    conversation += ('\n尚无任何实际命令执行回执。刚才是计划性文字，不能作为动作完成。')
                else:
                    conversation += ('\n刚才是计划性文字或没有本轮产物，不能作为完成回执。已执行命令不必重跑。')
                conversation += ('请直接执行剩余业务动作，输出真实 <bash>命令</bash>；不能执行则明确写未完成、实际错误和已保留证据。禁止把“I will/Let me”作为最终结果。\n'+raw)
                write_json(checkpoint, {'state':'running', 'commands':history,
                                       'conversation':conversation, 'inflight':None})
                if not history and turn >= 2:
                    raise RuntimeError('action produced no executable commands after bounded feedback')
                continue
            # (2026-10-23) 正文直出：非动作、非计划、有实质内容 → 自动存档为
            # 业务产物文件（不再是只写系统层"执行结果.md"），business_delta 由此
            # 可判 true，后续 verify/总结/PDF 读此文件取数。正文即使被截断也先
            # 保存部分内容，由"未达成 done_when → 续轮 execute"补齐。
            artifact_path = work / '调研结论.md'
            try:
                artifact_path.write_text(raw, encoding='utf-8')
                conversation += f'\n[正文已存档] {artifact_path}（{artifact_path.stat().st_size} 字节）'
                history.append({'command': 'direct_artifact', 'exit_code': 0,
                                'output': str(artifact_path)})
            except Exception as _e:  # noqa: BLE001
                conversation += f'\n[正文存档失败] {_e}'
            write_json(checkpoint, {'state': 'completed', 'answer': raw, 'commands': history,
                                   'conversation': conversation, 'inflight': None})
            return raw
        results = []
        done_commands = {_normalize_command(h.get('command') or '') for h in history
                         if h.get('exit_code') == 0 and h.get('command')}
        noop_penalties = 0
        for command in blocks:
            if _unbounded_workspace_scan(command, adapter.workspace):
                conversation += (
                    '\n此命令未执行：禁止递归扫描整个 partner_workspace。'
                    '请使用上游给出的项目根目录、已验真产物索引或 ResourceCatalog，'
                    '然后只读取命中的具体文件。')
                write_json(checkpoint, {'state':'running','commands':history,
                                        'conversation':conversation,'inflight':None})
                continue
            foreign_paths = re.findall(
                r'(/[^\s\'";|]+/state/event_runtime/work/(job_[A-Za-z0-9_-]+)/[^\s\'";|]+)',
                command)
            forbidden_foreign = [path for path, job_id in foreign_paths
                if current_job_id and job_id != current_job_id
                and not any(str(Path(path).resolve()).startswith(ref) for ref in allowed_cross_job_refs)]
            output_paths = [Path(value).expanduser() for value in re.findall(
                r'(?:--output\s+|OUTPUT_DIR\s*=\s*)["\']?(/[^\s"\']+)', command)]
            outside_outputs = [str(path) for path in output_paths
                               if not path.resolve().is_relative_to(work)]
            if forbidden_foreign or outside_outputs:
                conversation += ('\n此命令未执行：跨 Job 证据或业务输出目录不符合本 Event 的冻结边界。'
                    f' forbidden_foreign={forbidden_foreign[:3]} outside_outputs={outside_outputs[:3]}。'
                    f'只读取明确列入 evidence_refs 的跨 Job 文件，并把新业务产物写入 {work}。')
                write_json(checkpoint, {'state':'running','commands':history,
                                        'conversation':conversation,'inflight':None})
                continue
            if baseline_only and re.search(
                    r'--arm\s+candidate|ensure_edge\s*\(|\bcurl\b|\bwget\b|\bgit\s+clone\b|https?://',
                    command, re.I):
                conversation += ('\n此命令未执行：冻结的第1轮只允许 baseline，且明确禁止提前执行 candidate、'
                                 '外部检索或主动学习。请结束当前 baseline 动作；后续工作由父 Flow 调度。')
                write_json(checkpoint, {'state':'running','commands':history,
                                        'conversation':conversation,'inflight':None})
                continue
            if re.search(r'\bpython(?:\d(?:\.\d+)?)?\b[^\n|]+\.py[^\n|]*\|\s*head\b',command):
                conversation += ('\n此命令未执行：Python计算脚本不能接head管道，head提前退出会关闭输出并可能中断计算。'
                    '执行器已经保存完整日志并限制回传长度。请直接运行脚本，或将输出重定向到日志，结束后另用tail查看；不要因输出警告就判断计算失败。')
                write_json(checkpoint, {'state':'running','commands':history,'conversation':conversation,'inflight':None})
                continue
            if re.search(r'\[>[\]]?|\[<\]|\bminimax\[|<\|(?:im_end|im_start|endoftext)\|>', command):
                conversation += '\n命令含模型协议残片，未执行。请重新输出干净的完整bash命令，不附模型边界标记。'
                write_json(checkpoint, {'state':'running','commands':history,'conversation':conversation,'inflight':None})
                continue
            normalized = _normalize_command(command)
            if normalized in done_commands:
                conversation += ('\n此命令未执行：与已成功执行的命令完全重复。请直接推进到新的业务动作'
                                 '（读取不同输入、产生新产物或修改状态），或输出最终结果；不要重跑相同命令。')
                write_json(checkpoint, {'state':'running','commands':history,
                                        'conversation':conversation,'inflight':None})
                continue
            remaining = deadline - time.monotonic() - 3
            if remaining <= 0:
                break
            index = len(history)
            write_json(checkpoint, {'state':'running', 'commands':history, 'conversation':conversation,
                       'inflight':{'index':index, 'command':command}})
            before_snapshot = _work_snapshot(work)
            result = run_command(command, str(work), command_budget(command, command_seconds, remaining), audit / f"command_{index:03d}.log")
            result.update(command=command, index=index)
            history.append(result)
            write_json(audit / f'command_{index:03d}.json', result)
            results.append(json.dumps(result, ensure_ascii=False))
            # Persist immediately: completed side effects must never be replayed.
            conversation += '\n真实执行回执：\n' + results[-1]
            if result.get('exit_code') == 0:
                done_commands.add(normalized)
                # No-op detection: a successful command that changed nothing in
                # the owned work tree is empty motion (the observed production
                # failure was a contract.json re-written 10x in one job).
                if _work_snapshot(work) == before_snapshot:
                    noop_penalties += 1
                    conversation += ('\n运行时检查：该命令成功退出但工作目录没有任何变化'
                                     '（未产生新产物、未修改任何文件）。若这是校验/回读/写同一文件类动作，'
                                     '它没有推进业务状态，不要重复；请执行能产生真实变化的动作，或直接输出最终结果。')
                    if noop_penalties >= 2:
                        conversation += ('\n已连续多次出现无效果命令。现在必须停止这类空转：'
                                         '要么执行一个能改变工作目录内容的真实动作，'
                                         '要么如实输出已完成的最终结果和未完成部分。')
            if result.get('exit_code') and 'No such file or directory' in result.get('output',''):
                missing={Path(p).name for p in re.findall(r"/[^\s'\"]+\.(?:json|jsonl|csv|pdb|pdbqt|sdf|md|py)",result['output'])}
                index=work.parent/'verified_project_artifacts.json'
                try:
                    known=json.loads(index.read_text()).get('artifacts',[])
                    matches=[r['path'] for r in known if Path(r['path']).name in missing and Path(r['path']).is_file()]
                except (OSError,ValueError,KeyError,TypeError):
                    matches=[]
                if matches:
                    conversation += '\n当前证据索引中的同名文件候选（路径实际存在；仍须核查来源输入，不自动视为等价）：'+json.dumps(matches[:8],ensure_ascii=False)
            if len(history)>=3 and not any(p.is_file() and '.execution' not in p.parts for p in work.rglob('*')):
                conversation += ('\n运行时检查：至今没有本动作产物。现在必须执行一次实际读取/获取/计算并保存原始结果，'
                    '或明确返回具体阻塞。停止列目录和阅读已有工具实现；接口已在初始指令给出，不要猜list_registered_events等函数。'
                    '管道退出码不再掩盖前段错误；沿实际失败修正最小命令，不重新做一整轮环境探查。')
            write_json(checkpoint, {'state':'running', 'commands':history, 'conversation':conversation, 'inflight':None})
            if result['timed_out']:
                break
    # The model's final prose is not the execution itself.  A provider may
    # time out after all commands have finished, as happened in production
    # with Qwen.  Recover only a narrow execution terminal: at least one
    # successful command and at least one parseable data artifact owned by
    # this fresh Event directory.  Scientific/goal success remains the job of
    # the downstream verification and settlement Events.
    from partner.runtime.artifact_checks import inspect_artifacts
    checks = inspect_artifacts(work)
    valid = _business_data_checks(checks)
    successful = [row for row in history
                  if row.get('executed') and not row.get('timed_out')
                  and row.get('exit_code') == 0]
    if successful and valid:
        lines = '\n'.join(
            f"【业务产物】{row['path']} [bytes={row.get('bytes', 0)}]"
            for row in valid[:20])
        answer = (lines + '\n'
            '【执行动作】模型终端响应超时；运行器依据成功命令回执和可解析数据产物恢复执行终态。\n'
            '【真实发现】仅确认本 Event 已产生真实数据；目标和科学结论仍由后续独立验证与结算裁决。\n'
            '【未解决】模型未返回最终叙述。')
        write_json(checkpoint, {'state':'completed', 'answer':answer,
            'completion_source':'command_artifact_recovery',
            'recovery_reason':'model terminal unavailable after productive commands',
            'verified_artifacts':valid, 'commands':history,
            'conversation':conversation, 'inflight':None})
        return answer
    # (2026-12-08) A model turn budget can expire after productive commands have
    # already printed real data.  The observed failure was "budget exhausted"
    # with a successful probe receipt in hand, yet the Event raised and the
    # user received nothing.  Preserve the receipts as an execution terminal so
    # verify/settlement can judge them, while stating that no structured
    # business artifact was produced.
    receipt_rows = [row for row in successful if str(row.get('output') or '').strip()]
    if receipt_rows:
        payload = {
            'state': 'completed_with_receipts',
            'caveat': 'command receipts only; no structured business artifact was produced',
            'receipts': [{'index': row.get('index'), 'exit_code': row.get('exit_code'),
                          'timed_out': row.get('timed_out'),
                          'output': str(row.get('output') or '')[:4000]}
                         for row in receipt_rows[-8:]],
        }
        write_json(audit / 'receipts.json', payload)
        blocks = [f"【命令回执 {row.get('index')}】exit={row.get('exit_code')}\n"
                  f"{(row.get('output') or '')[:1200]}" for row in receipt_rows[-4:]]
        answer = ('\n\n'.join(blocks)
                  + '\n\n【执行动作】本动作的模型交互轮次用尽，但已有成功命令回执；'
                    '运行器保留回执并收尾。\n'
                    '【未解决】本轮未产生结构化业务产物，回执中的数据仍需下游验证。')
        write_json(checkpoint, {'state': 'completed_with_receipts', 'commands': history,
                                'conversation': conversation, 'inflight': None,
                                'completion_source': 'command_receipt_recovery',
                                'answer': answer, 'receipts_path': str(audit / 'receipts.json')})
        return answer
    write_json(checkpoint, {'state':'budget_exhausted', 'commands':history,
                           'conversation':conversation, 'inflight':None,
                           'artifact_checks':checks})
    if deadline - time.monotonic() <= 3:
        raise TimeoutError('action wall-clock deadline exhausted; command receipts and checkpoint preserved')
    if not history:
        raise RuntimeError('action model returned no executable response after bounded retries; checkpoint preserved')
    raise RuntimeError('action model-turn budget exhausted; command receipts and checkpoint preserved')
