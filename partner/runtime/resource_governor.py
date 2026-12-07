"""Outer-layer resource governor (动态资源调控).

在 partner 外层（监督环内，每轮 scan 开头）识别本地资源并输出动态调控决策，
供 worker 槽位调度 / ollama 运行管理 / dashboard 消费：

1. 资源识别（真实读数，失败降级为 None/0）：
   - CPU：nproc、1min load average
   - 内存：available（free -g / /proc/meminfo）
   - ollama：/api/ps（当前加载模型、expires、是否推理活跃）、/api/version（存活）
   - 队列：jobs 的 running / queued / dispatched 深度
   - worker：当前存活的 shared_worker 槽位

2. 动态调控决策：
   - recommended_workers：服务当前 job 量所需 worker 数。
     * 基础 = running + ceil(queued/2)，clamp [min_workers, max_workers]
     * ollama 推理活跃（/api/ps 有活跃模型）时压缩到 running 数——多余的 worker
       在 gate 锁上排队等推理没有任何产出，只会空占内存；这是"资源利用不彻底/
       竞争"的直接治理。
     * CPU load 高 / 内存低 → 压到下限。
   - ollama_memory_action：
     * 空闲（无推理且无 running job）超过 unload_idle_minutes → suggest_unload
       （建议卸载常驻模型释放内存，下个调用冷加载可接受）
     * 否则 → keep（保持 keep_alive 60m，避免频繁冷加载）
   - gate_mode：当前 LLM 串行策略快照（P0 消息 > P1 执行 > P2 监督）。

3. 输出：
   - state/resource_governance.json（最新决策快照，dashboard/readiness 读）
   - state/logs/resource_governance.jsonl（历史，追加）

决策只做"建议/调节"，不越权执行卸载等高风险动作；槽位启停由
worker_autoscaler.py 消费 recommended_workers 执行。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

WORKSPACE = Path("~/partner_workspace")
JOBS_DIR = WORKSPACE / "state/application/jobs"
STATE_FILE = WORKSPACE / "state/resource_governance.json"
LEDGER = WORKSPACE / "state/logs/resource_governance.jsonl"
OLLAMA_PS_URL = "http://<ip>:11434/api/ps"
OLLAMA_API_ROOT = "http://<ip>:11434"

# 决策常量（可被 env 覆盖）
MIN_WORKERS = int(os.getenv("PARTNER_RES_MIN_WORKERS", "1"))   # 问题60：空闲 1 槽，worker 数与 job 匹配；多实例时经 env 上调
MAX_WORKERS = int(os.getenv("PARTNER_RES_MAX_WORKERS", "0"))   # 0 → 默认 min(nproc//2,8)
LOAD_RATIO = float(os.getenv("PARTNER_RES_LOAD_RATIO", "0.8"))
MIN_MEM_GB = float(os.getenv("PARTNER_RES_MIN_MEM_GB", "3.0"))
UNLOAD_IDLE_MIN = int(os.getenv("PARTNER_RES_UNLOAD_IDLE_MIN", "20"))
IDLE_GRACE_S = 300  # 从有推理到判定空闲的宽限（防冷加载边缘抖动）
# 模型驻留余量（GB）：驻留模型总大小 > 可用内存 + 该余量 → 卸载多余模型
MODEL_RESIDENCY_MARGIN_GB = float(os.getenv("PARTNER_RES_MODEL_MARGIN_GB", "4.0"))


def _now() -> str:
    return datetime.now().isoformat()


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _nproc() -> int:
    try:
        return int(subprocess.run(["nproc"], capture_output=True, text=True,
                                  check=True).stdout.strip() or "1")
    except Exception:  # noqa: BLE001
        return 1


def _load_avg() -> float:
    try:
        return float(os.getloadavg()[0])
    except Exception:  # noqa: BLE001
        return 0.0


def _mem_available_gb() -> float:
    try:
        for line in subprocess.run(["free", "-g"], capture_output=True, text=True,
                                   check=True).stdout.splitlines():
            if line.startswith("Mem:"):
                parts = line.split()
                if len(parts) >= 7:
                    return float(parts[6])
    except Exception:  # noqa: BLE001
        pass
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return float(line.split()[1]) / (1024 * 1024)
    except Exception:  # noqa: BLE001
        pass
    return 0.0


def _ollama_snapshot() -> dict:
    """ollama 存活 + 当前加载模型 + 推理活跃度。失败降级为空快照。"""
    snap = {"alive": False, "models": [], "busy": False, "loaded_at": None}
    try:
        import urllib.request
        with urllib.request.urlopen(OLLAMA_PS_URL, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        snap["alive"] = True
        for m in data.get("models", []):
            name = m.get("name") or m.get("model") or ""
            expires = m.get("expires_at") or ""
            size = m.get("size_vram", 0) or m.get("size", 0)
            snap["models"].append({"name": name, "expires_at": expires,
                                   "size_gb": round(size / 1e9, 1)})
        # busy ≈ 有模型且 expires 在未来 60s 内被刷新（keep_alive 窗口）→ 活跃
        snap["busy"] = bool(snap["models"])
        snap["loaded_at"] = datetime.now().isoformat()
    except Exception as exc:  # noqa: BLE001
        snap["error"] = f"{type(exc).__name__}: {str(exc)[:150]}"
    return snap


def _job_depth() -> tuple[int, int, int]:
    """返回 (running, queued, dispatched)。"""
    running = queued = dispatched = 0
    try:
        for path in JOBS_DIR.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                status = str(data.get("status") or "")
                if status == "running":
                    running += 1
                elif status == "queued":
                    queued += 1
                elif status == "dispatched":
                    dispatched += 1
            except Exception:  # noqa: BLE001
                continue
    except OSError:
        pass
    return running, queued, dispatched


def _live_workers() -> list[int]:
    live: list[int] = []
    try:
        out = subprocess.run(["pgrep", "-af", "shared_worker"], capture_output=True,
                             text=True).stdout
        for line in out.splitlines():
            if "--slot-index" in line:
                try:
                    live.append(int(line.split("--slot-index")[-1].strip().split()[0]))
                except (IndexError, ValueError):
                    continue
    except Exception:  # noqa: BLE001
        pass
    return sorted(set(live))


def decide(now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    nproc = _nproc()
    load = _load_avg()
    mem = _mem_available_gb()
    ollama = _ollama_snapshot()
    running, queued, dispatched = _job_depth()
    live = _live_workers()

    max_workers = MAX_WORKERS or max(3, min(nproc // 2, 8))
    min_workers = max(1, min(MIN_WORKERS, max_workers))

    # 基础需求：running + ceil((queued+dispatched)/2)
    demand = running + (queued + dispatched + 1) // 2
    desired = max(min_workers, min(max_workers, demand))

    reasons: list[str] = []
    # ollama 推理活跃：多余 worker 只会等 gate 锁，压缩到 running 数（不低于下限）
    if ollama.get("busy") and desired > running:
        desired = max(min_workers, running)
        reasons.append(f"ollama_busy: worker 压缩到 running={running}")
    # CPU 高负载：压到下限
    if load > LOAD_RATIO * nproc and desired > min_workers:
        desired = min_workers
        reasons.append(f"load {load:.2f} > {LOAD_RATIO}*{nproc}")
    # 内存紧张：压到下限
    if mem < MIN_MEM_GB and desired > min_workers:
        desired = min_workers
        reasons.append(f"mem {mem:.1f}G < {MIN_MEM_GB}G")
    desired = max(min_workers, min(max_workers, desired))

    # ollama 内存治理：空闲（无活跃模型且无 running job）超过阈值 → 建议卸载
    ollama_memory_action = "keep"
    idle_minutes = 0.0
    last_busy_ts = _read_json(WORKSPACE / "state/resource_last_busy.json").get("last_busy_ts")
    if last_busy_ts:
        try:
            idle_minutes = (now - datetime.fromisoformat(last_busy_ts).timestamp()) / 60.0
        except Exception:  # noqa: BLE001
            idle_minutes = 0.0
    if not ollama.get("busy") and running == 0 and idle_minutes >= UNLOAD_IDLE_MIN:
        ollama_memory_action = "suggest_unload"
        reasons.append(f"idle {idle_minutes:.0f}m >= {UNLOAD_IDLE_MIN}m -> suggest_unload")
    elif ollama.get("busy"):
        _write_json(WORKSPACE / "state/resource_last_busy.json",
                    {"last_busy_ts": _now(), "source": "resource_governor"})

    # (2026-10-23, 问题53) 模型驻留治理：多模型同时驻留会挤爆 32GB 机器内存
    # （实测 27b 18GB + 14b 9.8GB 双驻留 → 可用内存 0.9GB → 一切推理换页挂起）。
    # 守护规则：驻留模型总大小超过"可用内存 - 驻留余量"时，除最近活跃模型外
    # 全部列为 unload 候选，由 supervisor 环执行卸载（低风险可逆：文件保留，
    # 下次调用冷加载自动恢复）。余量不足时连活跃模型也提示（由调用方决定）。
    model_residency_action = "keep"
    unload_candidates: list[str] = []
    models = [m for m in ollama.get("models", []) if m.get("size_gb", 0) > 0]
    if len(models) >= 2:
        total_model_gb = round(sum(m["size_gb"] for m in models), 1)
        active_name = ""
        if models:
            active_name = sorted(models, key=lambda m: m.get("expires_at") or "",
                                 reverse=True)[0].get("name") or ""
        if mem >= 0 and total_model_gb > mem + MODEL_RESIDENCY_MARGIN_GB:
            for m in models:
                if m.get("name") and m["name"] != active_name:
                    unload_candidates.append(m["name"])
            model_residency_action = "unload_extra" if unload_candidates else "over_capacity"
            reasons.append(
                f"model_residency: 驻留 {total_model_gb}G > 可用 {mem}G + 余量 "
                f"{MODEL_RESIDENCY_MARGIN_GB}G -> unload {unload_candidates or '全部超限'}")
    elif len(models) == 1 and mem >= 0 and models[0]["size_gb"] > mem + MODEL_RESIDENCY_MARGIN_GB:
        model_residency_action = "over_capacity"
        reasons.append(f"model_residency: 单模型 {models[0]['size_gb']}G 亦超可用 {mem}G")

    decision = {
        "ts": _now(),
        "resources": {
            "nproc": nproc,
            "load_avg_1min": round(load, 2),
            "mem_available_gb": round(mem, 1),
            "ollama": ollama,
        },
        "workload": {
            "running_jobs": running,
            "queued_jobs": queued,
            "dispatched_jobs": dispatched,
        },
        "workers": {
            "live_slots": live,
            "min_workers": min_workers,
            "max_workers": max_workers,
            "demand_workers": demand,
            "recommended_workers": desired,
        },
        "ollama_memory_action": ollama_memory_action,
        "model_residency_action": model_residency_action,
        "model_unload_candidates": unload_candidates,
        "idle_minutes": round(idle_minutes, 1),
        "gate_mode": "flock_serialized P0消息>P1执行>P2监督",
        "reasons": reasons,
    }
    _write_json(STATE_FILE, decision)
    try:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with open(LEDGER, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": decision["ts"],
                                "recommended_workers": desired,
                                "running": running, "queued": queued,
                                "load": round(load, 2), "mem_gb": round(mem, 1),
                                "ollama_busy": ollama.get("busy"),
                                "ollama_models": [m["name"] for m in ollama.get("models", [])],
                                "memory_action": ollama_memory_action,
                                "residency_action": model_residency_action,
                                "unload_candidates": unload_candidates,
                                "reasons": reasons}, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return decision


def main() -> int:
    decision = decide()
    print(json.dumps(decision, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
