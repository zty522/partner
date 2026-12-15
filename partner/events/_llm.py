"""Shared bounded model port for cognitive Events."""
from __future__ import annotations

from typing import Any
import hashlib
import json
import re
from pathlib import Path
import json
from datetime import datetime


def _write_token_ledger(ctx, purpose: str, usage: dict):
    """立即写入 token ledger（未脱敏），供 token_aggregate 聚合"""
    try:
        workspace = getattr(ctx, 'workspace', None)
        job_id = getattr(ctx, 'job_id', None)
        if not workspace or not job_id:
            return
        
        ledger_path = Path(workspace) / 'state' / 'run_logs' / job_id / 'token_ledger.jsonl'
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        
        entry = {
            'timestamp': datetime.now().isoformat(),
            'job_id': job_id,
            'purpose': purpose,
            'call_id': usage.get('call_id', ''),
            'model': usage.get('model', ''),
            'prompt_tokens': usage.get('prompt_tokens', 0),
            'completion_tokens': usage.get('completion_tokens', 0),
            'total_tokens': usage.get('total_tokens', 0),
            'status': usage.get('status', 'success'),
            'elapsed_ms': usage.get('elapsed_ms', 0)
        }
        
        with open(ledger_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except Exception:
        pass  # 写入失败不影响主流程




def _minimal_json_repair(value: str) -> Any:
    """Repair common provider truncation without a mandatory extra package."""
    candidate = re.sub(r",\s*([}\]])", r"\1", value.strip())
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in candidate:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and stack and char == stack[-1]:
            stack.pop()
    if in_string:
        candidate += '"'
    candidate += "".join(reversed(stack))
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
    return json.loads(candidate)


def call_model(ctx: Any, *, purpose: str, prompt: str, inject_notes: bool = True) -> tuple[str, dict[str, Any]]:
    adapter = getattr(ctx, "adapter", None) or getattr(ctx, "model", None)
    if adapter is None:
        raise RuntimeError("cognitive Event requires a configured model adapter")
    # Capability-seam audit: record that a model request is about to happen
    # (no prompt text; only purpose/length/hash).  Never model-visible.
    try:
        from partner.events.cap_events import emit_llm_request

        emit_llm_request(ctx, purpose=str(purpose or ""), prompt=str(prompt or ""),
                         model=str(getattr(adapter, "model", "") or ""))
    except Exception:  # noqa: BLE001 - audit is best effort
        pass
    # Mind-notes injection hook: every LLM call automatically carries the
    # relevant long-term notes + open pending rendered by notes.recall,
    # so the note system is actually *used* instead of occupying space.
    # Appended to the TAIL: the oversized-prompt compressor keeps head+tail,
    # so a large note block survives (prepend used to get cut mid-prompt).
    # Outer-monitor calls (supervise_*) run on a slow local backend with a
    # tight supervisor deadline; the full note block pushed their prompt past
    # the budget and degraded the verdict to an empty/template result.  The
    # monitor works off incremental traces + snapshot, not long-term notes, so
    # notes injection is skipped for supervise_* purposes.
    if inject_notes and not purpose.startswith("supervise_"):
        try:
            from partner.mind_lab.notes import notes_injection
            injected = notes_injection(ctx)
            if injected and injected not in prompt:
                prompt = prompt + "\n" + injected
        except Exception:
            pass
    import time
    import random
    last_error = "empty response"
    retry_budget = None
    # One attempt here means one HTTP call for DirectAdapter; no nested retries.
    deadline = getattr(ctx, "event_deadline", None)
    deep = (purpose.startswith(('intent_', 'cycle_', 'learning_', 'autoevolution_',
                                'self_evolution_', 'orchestration_',
                                'report_', 'message_factcheck',
                                'supervise_', 'improvement_'))
            or purpose in {'project_plan_propose', 'project_outcome_reflect',
                           'message_critic', 'cycle_memory_lesson',
                           'cycle_memory_growth', 'cycle_memory_habit',
                           'cycle_problem_portfolio_update', 'cycle_assess',
                           'cycle_input_eligibility'})
    # (2026-10-19) deep 调用给 3 次尝试：瞬时 ConnectionError（provider 端点
    # 偶发拒绝连接，quick/curl 均通）只重试 1 次会误杀整个 job；3 次 + deep
    # 30s 恢复窗口能扛过短暂网络抖动，同时仍受 event deadline 硬约束。
    # (2026-10-31 B3) report_draft 长草稿在 qwen 拥堵时单次可 1500s 超时；
    # 3 次重试 = 单节点 50-80min 卡点（job_ed252df0 / SPEED_A3 实测）。降为
    # 2 次尝试，配合 direct_api 的 report_draft 短上限 600s 与 presentation
    # 的草稿降级路径，保住 PDF 必达（A2 三条件）。
    attempts = 1 if purpose == 'cycle_partner_audit' else (
        2 if purpose == 'report_draft' else (3 if deep else 2))
    for attempt in range(attempts):
        # (2026-10-24 问题62) 事件已被 runner 超时取消：立即失败退出线程，
        # 释放 gate 与 HTTP 连接，不进入新一轮 480-2400s 挂起。
        if getattr(ctx, "event_cancelled", False):
            raise TimeoutError("cognitive Event cancelled by runner timeout")
        remaining = deadline - time.monotonic() - 2 if deadline else (300 if deep else 120)
        if remaining <= 0:
            raise TimeoutError("cognitive Event deadline exhausted")
        try:
            if hasattr(adapter, "chat_once"):
                # Deep cognitive calls get a generous first-pass output budget:
                # 4096 tokens truncates long JSON + thinking and made deep calls
                # look shallow.  Retries (finish_reason=length) double it up to 16k.
                # supervise_monitor_compose only composes <=3 short user messages
                # (<=300 chars each), so a 12000-token budget on a slow local
                # backend (qwen2.5:7b @ ~10 tok/s) blew the 540s supervisor
                # deadline and fell back to the canned template. 2048 tokens is
                # plenty for 3 short messages and keeps the call inside budget.
                # supervise_monitor_judge emits a verdict JSON (updates/problems/
                # message_plan/summary) — typically 1-3k tokens; 6000 keeps it
                # inside the deadline while still allowing a full diagnosis.
                if purpose == "supervise_monitor_compose":
                    budget = 2048
                elif purpose == "supervise_monitor_judge":
                    budget = 6000
                elif purpose == "round_plan":
                    # (2026-10-24 问题61/62) 轮级规划只输出规划 JSON
                    # (goal/flows/acceptance/stop_conditions)，正常 800-1500 tokens；
                    # 4096 在 14b CPU 上生成 ~20-40min 触发事件超时熔断。
                    # B方案再压 2000→1000：14b 生成 <5min，规划仍完整。
                    # (2026-10-24 问题64) 1000→700 + call_cap 480：输入已砍半
                    # （judgment 8k+obs 2k），700 tokens 生成 ~4-5min，480s cap
                    # 内完成；失败 fallback 不阻塞 flow（flow 内 notes_recall+plan 兜底）。
                    budget = 700
                elif purpose in ("project_plan_propose", "project_plan"):
                    # (2026-10-24 问题62 B方案) plan 输出预算 3500 → 1500：
                    # 14b CPU 实测 ~2 tok/s，3500 tokens 仍要 ~15-25min；
                    # 规划 JSON（目标+事件流+承诺）正常 1000-2000 tokens，
                    # 1500 上限提示模型只列关键路径与验收判据。
                    # (2026-10-24 问题64) 1500 → 1000：prompt 已改为只输出
                    # selected 单动作（不列 candidates 列表），1000 tokens
                    # 足够，生成时间 ~5-8min（此前 1500 ~10-12min 常超 720s）。
                    budget = 1000
                elif purpose == "project_execute":
                    # (2026-10-24 问题62 B方案) execute 正文直出 6000 → 3000：
                    # 14b 生成 3000 tokens ~15-20min，正文只写核心结论+关键论据，
                    # PDF 由报告层从要点展开，不要求一次长文。
                    budget = 3000
                elif purpose == "report_draft":
                    # (2026-10-24 问题62 B方案) PDF 草稿走默认 12000 在 14b 上
                    # 必超 1h 窗口；2500 tokens（~1800 字）足够"结论+证据+下一步"
                    # 结构，正文要点来自 execute 的 调研结论.md。
                    budget = 2500
                else:
                    budget = 12000 if deep else 4096
                options = {"max_tokens": retry_budget if retry_budget is not None
                           else budget}
                from partner.kernel.ports import direct_adapter_class

                if isinstance(adapter, direct_adapter_class()):
                    # A larger output budget also needs bounded generation time;
                    # retaining the 8k timeout made 16k truncation retries futile.
                    # D1 fed larger contexts into deep calls; qwen then exceeded
                    # the old 300s read timeout (observed 298s timeouts on
                    # cycle_round_design). 480s leaves headroom for long generations.
                    call_cap = 240 if purpose == 'cycle_partner_audit' else (
                        240 if purpose == "supervise_monitor_compose" else (
                            540 if purpose == "supervise_monitor_judge" else (
                                480 if purpose == "round_plan" else (
                                    600 if purpose == "report_draft" else (
                                    720 if purpose in ("project_plan_propose", "project_plan",
                                                       "project_execute") else (
                                        480 if deep or (retry_budget or 8192) > 8192 else 120))))))
                    options["timeout"] = min(call_cap,
                                             remaining)
                active_prompt = prompt
                # Compress oversized prompts on the FIRST attempt, not only after
                # a provider timeout: an oversized request reliably exceeds the
                # read timeout, so replaying it unchanged wastes the whole budget.
                # Threshold raised for qwen3.8-max (large context); note block
                # survives because it is appended to the tail and tail is kept.
                # (2026-10-24 问题62 C) 提速：本地 14b CPU prefill 时间 ∝ 输入长度，
                # 实测 30k tokens（~9 万字符）输入 prefill 10-15min/节点，1h 窗口
                # 内完整链路必超。阈值 120k → 30k 字符（~15k tokens），压缩后
                # 头尾各 15k：保留契约头（request/understand 输出）+ notes 尾
                # （notes_injection 挂 tail，压缩后仍存活），中间重复上下文截掉。
                if len(active_prompt) > 24000:
                    active_prompt = (active_prompt[:12000]
                                     + '\n[中间重复上下文已由运行器压缩]\n'
                                     + active_prompt[-12000:])
                if attempt and len(active_prompt) > 18000:
                    # A provider timeout is not repaired by replaying the same
                    # oversized request.  Preserve the contract header and the
                    # newest evidence tail for one compact recovery call.
                    # (2026-10-24 问题64) 重试压缩 24k→18k（头尾 9k），
                    # 14b CPU prefill 再减 25%。
                    active_prompt = (active_prompt[:9000]
                                     + '\n[中间重复上下文已由运行器压缩]\n'
                                     + active_prompt[-9000:])
                raw = adapter.chat_once(active_prompt, purpose=purpose, **options)
            elif callable(adapter):
                raw = adapter(prompt, purpose=purpose)
            elif hasattr(adapter, "chat"):
                raw = adapter.chat(prompt, purpose=purpose)
            else:
                raise RuntimeError("model adapter has no callable/chat port")
            usage = dict(getattr(adapter, "last_usage", {}) or {})
            text = re.sub(r"<(think|analysis)>.*?</\1>", "", str(raw or ""),
                          flags=re.IGNORECASE | re.DOTALL).strip()
            if usage.get("finish_reason") == "length":
                last_error = "output truncated (finish_reason=length)"
                retry_budget = min(16384, max(8192, int(usage.get("completion_tokens") or 8192)) * 2)
            elif re.search(r"</?(think|analysis)>", text, re.IGNORECASE):
                last_error = "model reasoning block was not closed"
            elif text:
                # 立即写入 token ledger（未脱敏），供 token_aggregate 聚合
                _write_token_ledger(ctx, purpose, usage)
                return text, usage
            else:
                last_error = usage.get("error") or "model returned an empty result after removing reasoning"
        except Exception as exc:
            last_error = str(exc)[:200]
        if attempt < attempts - 1:
            # qwen 拥堵特征：deep 调用 hard timeout 后 2-3s 立即重试仍落在
            # 拥堵窗口内（观察：03/04 hard timeout、02/05 round_design 双双
            # 480s 超时）。deep 调用给 30-60s 恢复窗口再重试，让端点喘息；
            # 短调用保持指数退避。deadline 仍硬约束总预算。
            if deep:
                delay = 30 * (attempt + 1) + random.uniform(0, 5)
            else:
                delay = 2 ** (attempt + 1) + random.uniform(0, 1.5)
            time.sleep(max(0, min(delay, deadline - time.monotonic() - 2)) if deadline else delay)
    raise RuntimeError(f"model failed after {attempts} attempts: {last_error}")


def _collect_number_facts(data: Any, result: dict, prefix: str = "", depth: int = 0) -> None:
    """深度有限遍历 JSON 数值产物，把 数值+语义标签 收进 fact_table。"""
    result.setdefault("facts", [])
    result.setdefault("numbers", [])
    if depth > 4 or len(result["numbers"]) >= 80:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            label = f"{prefix} {k}" if prefix else str(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                value = float(v)
                if abs(value) >= 1e-6:  # 过滤 0 / 占位噪声
                    num = str(v) if isinstance(v, int) else repr(value)
                    if "." in num:
                        num = num.rstrip("0").rstrip(".")
                    result["facts"].append({"label": label, "value": value})
                    result["numbers"].append(num)
            elif isinstance(v, str) and ("age" in str(k).lower() or "group" in str(k).lower()):
                # (2026-11-01 A14 组名错位残留) 组名是字符串字段
                # （如 age_group="21-30 internal"），非数值不进 facts，
                # 这里直接把核心区间收进 group_labels 供断言。
                result.setdefault("group_labels", [])
                for _g in re.findall(r'(?<!\d)((?:1[1-9]|[2-9]\d)(?:-(?:1[1-9]|[2-9]\d)|\+))(?!\d)', v):
                    if _g not in result["group_labels"]:
                        result["group_labels"].append(_g)
            elif isinstance(v, (dict, list)):
                _collect_number_facts(v, result, label, depth + 1)
    elif isinstance(data, list):
        for i, v in enumerate(data[:40]):
            _collect_number_facts(v, result, f"{prefix}[{i}]", depth + 1)


def number_fact_table(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """A1 数字事实表：从当前 flow 目录确定性读取 execute 数值型产物
    （grouped_metrics*.json 等），提取「数字+语义标签」事实，供消息/收尾
    LLM 引用。消息正文出现的数字必须 ⊆ 本表，杜绝 LLM 自由发挥数字。

    返回 {"files": [...], "facts": [{"label","value"}...], "numbers": [...]}。
    读取失败/无产物时返回空表，调用方不注入约束（保持原行为）。
    """
    result: dict[str, Any] = {"files": [], "facts": [], "numbers": []}
    flow_id = params.get("flow_id")
    ws = getattr(ctx, "workspace", None)
    job_id = getattr(ctx, "job_id", None)
    # (2026-11-01 A15D 实证) pdf 子 flow 无 execute 节点，但 materialize 的
    # sources 会携带本轮主链 execute 的 grouped_metrics.json（execute 按用户
    # 口径重算的真实产物，如 age_group=18-25/26-40）。事实表优先消费它，
    # 与 finalize md 重建/PDF 正文同一口径，杜绝"消息 21-30、PDF 18-25"
    # 的口径分裂（项目根 grouped_metrics 可能停留在上一轮旧口径）。
    _material_gm = None
    try:
        import os as _osm
        _msem = ((params.get("flow_outputs") or {}).get("materialize") or {}).get("semantic_output") or {}
        for _s in _msem.get("sources") or []:
            _sp = str(_s.get("path") or "")
            if _sp.endswith("grouped_metrics.json") and _osm.path.exists(_sp):
                with open(_sp, encoding="utf-8") as _fh:
                    _mdata = json.load(_fh)
                result["files"].append(_osm.path.basename(_sp))
                _collect_number_facts(_mdata, result, prefix=_osm.path.basename(_sp))
                if isinstance(_mdata, list):
                    _samples = [int(g.get("sample_count")) for g in _mdata
                                if isinstance(g, dict) and isinstance(g.get("sample_count"), (int, float))]
                    if len(_samples) >= 2:
                        _total = sum(_samples)
                        result["facts"].append({"label": f"{_osm.path.basename(_sp)} 总样本数(派生)", "value": float(_total)})
                        result["numbers"].append(str(_total))
                _material_gm = _sp
                break
    except Exception:  # noqa: BLE001 —— 事实表失败不阻断消息链
        _material_gm = None
    # (2026-10-31 A9/A10/A11 实证) 事实表必须包含业务项目根 grouped_metrics
    # ——A9 起 pdf 子 job（report flow 无 execute 节点）sem 恒 None，项目根
    # 扫描此前放在 flow 目录扫描之后被提前 return 拦死 → no_fact_table、
    # 消息数字无约束（LLM 自由发挥 9.8/0.220）。项目根扫描只依赖 ws 与
    # 请求文本，独立于 flow 产物，放最前（materialize sources 命中时跳过，
    # 避免新旧口径混用）。
    if _material_gm is None and ws:
        try:
            import re as _re
            _candidates = [params.get("request"), params.get("original_request"),
                           (params.get("intent_contract") or {}).get("original_request")]
            _cfg_root = str((params.get("intent_contract") or {}).get("project_root") or "")
            _project_root: Any = None
            for _req in [str(c) for c in _candidates if c]:
                _m = _re.search(r'(/mnt/e/work/projects/[A-Za-z0-9_\-.]+|E:/work/projects/[A-Za-z0-9_\-.]+)', _req)
                if _m:
                    _raw = _m.group(1)
                    if _raw.startswith("E:"):
                        _raw = "/mnt/e" + _raw[2:].replace("\\", "/")
                    _p = Path(_raw)
                    if _p.is_dir():
                        _project_root = _p
                        break
            if _project_root is None and _cfg_root and Path(_cfg_root).is_absolute() and Path(_cfg_root).is_dir():
                _project_root = Path(_cfg_root)
            if _project_root is not None:
                import glob as _glob0
                import os as _os0
                for fp in sorted(_glob0.glob(str(_project_root / "grouped_metrics*.json")))[:2]:
                    try:
                        with open(fp, encoding="utf-8") as fh:
                            data = json.load(fh)
                    except (OSError, ValueError, TypeError):
                        continue
                    result["files"].append(_os0.path.basename(fp))
                    _collect_number_facts(data, result, prefix=_os0.path.basename(fp))
                    if isinstance(data, list):
                        _samples = [int(g.get("sample_count")) for g in data
                                    if isinstance(g, dict) and isinstance(g.get("sample_count"), (int, float))]
                        if len(_samples) >= 2:
                            _total = sum(_samples)
                            result["facts"].append({"label": f"{_os0.path.basename(fp)} 总样本数(派生)", "value": float(_total)})
                            result["numbers"].append(str(_total))
        except Exception:  # noqa: BLE001 —— 事实表失败不阻断消息链
            pass
    # (2026-11-01 A14 组名错位残留) 事实表额外携带 age_group 组名集合：
    # 来源一：_collect_number_facts 对 age_group 字符串字段的直接提取；
    # 来源二：facts label（如 "grouped_metrics.json[0] mae"）本身不含组名，
    # 仅作补充。两处合并去重，供 number_consistency_check 断言消息组名必须
    # ∈ 事实表（拦截 "18-25" 这类用户口径标签套事实数字）。
    _groups = list(result.get("group_labels") or [])
    for _f in result.get("facts") or []:
        for _g in re.findall(r'(?<!\d)((?:1[1-9]|[2-9]\d)(?:-(?:1[1-9]|[2-9]\d)|\+))(?!\d)',
                             str(_f.get("label") or "")):
            if _g not in _groups:
                _groups.append(_g)
    result["group_labels"] = _groups
    if not (flow_id and ws and job_id):
        return result
    try:
        from partner.event_fabric import EventFlowStore
        store = EventFlowStore(ws).load(flow_id)
        sem = ((store.node_outputs or {}).get("execute") or {}).get("semantic_output")
        if not isinstance(sem, dict):
            return result
        import glob as _glob
        import os as _os
        work_dir = _os.path.join(ws, "event_runtime", "work", str(job_id), flow_id)
        seen = set()
        for pattern in ("grouped_metrics*.json", "*metrics*.json", "*comparison*.json",
                        "*attribution*.json", "*summary*.json"):
            for fp in sorted(_glob.glob(_os.path.join(work_dir, pattern)))[:6]:
                if fp in seen:
                    continue
                seen.add(fp)
                try:
                    with open(fp, encoding="utf-8") as fh:
                        data = json.load(fh)
                except (OSError, ValueError, TypeError):
                    continue
                result["files"].append(_os.path.basename(fp))
                _collect_number_facts(data, result, prefix=_os.path.basename(fp))
    except Exception:  # noqa: BLE001 —— 事实表失败不阻断消息链
        pass
    unique: list[str] = []
    for n in result["numbers"]:
        if n not in unique:
            unique.append(n)
    result["numbers"] = unique
    # flow 目录扫描可能追加 facts/组名，合并去重（复用上方提取逻辑）
    _groups = list(result.get("group_labels") or [])
    for _f in result.get("facts") or []:
        for _g in re.findall(r'(?<!\d)((?:1[1-9]|[2-9]\d)(?:-(?:1[1-9]|[2-9]\d)|\+))(?!\d)',
                             str(_f.get("label") or "")):
            if _g not in _groups:
                _groups.append(_g)
    result["group_labels"] = _groups
    return result


def number_consistency_check(message: str, fact_table: dict[str, Any]) -> dict[str, Any]:
    """A1 数字一致性断言：消息中的数字必须 ⊆ 事实表数字集合。

    匹配口径（防误伤）：只断言「小数」与「绝对值 ≥100 的整数」——
    年份/轮次/短计数（第3轮、90字）不拦截；允许 max(0.01, 1.5%×|a|)
    容差（LLM 写 7.7 而事实表 7.731、或 -2.4 vs -2.372 视为一致）。空表不约束。

    (2026-11-01 A14 组名错位残留) 增加组名断言：消息中出现的年龄组名
    （"41-60"/"61+" 等，匹配 (11-99)-(11-99) 或 (11-99)+）必须 ∈
    fact_table.group_labels（事实表 age_group 核心区间），否则判
    unmatched_group——拦截 "18-25 岁组 MAE 5.93"（组名无事实数据）这类
    用户口径标签套事实数字的错位。group_labels 为空时不约束（兼容旧表）。
    返回 {"ok", "unmatched": [...], "matched": [...], "unmatched_groups": [...]}。
    """
    allowed: set[float] = set()
    for n in fact_table.get("numbers") or []:
        try:
            allowed.add(float(n))
        except (TypeError, ValueError):
            continue
    if not allowed:
        return {"ok": True, "unmatched": [], "matched": [], "reason": "no_fact_table",
                "unmatched_groups": []}
    candidates = re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])", str(message))
    matched: list[str] = []
    unmatched: list[str] = []
    for token in candidates:
        try:
            value = float(token)
        except ValueError:
            continue
        if "." not in token and abs(value) < 100:
            continue  # 小整数：轮次/短计数，不断言
        if any(abs(value - a) <= max(0.01, 0.015 * abs(a)) for a in allowed):
            matched.append(token)
        else:
            unmatched.append(token)
    groups = fact_table.get("group_labels") or []
    unmatched_groups: list[str] = []
    if groups:
        for g in re.findall(r'(?<!\d)((?:1[1-9]|[2-9]\d)(?:-(?:1[1-9]|[2-9]\d)|\+))(?!\d)',
                            str(message)):
            if g not in groups and g not in unmatched_groups:
                unmatched_groups.append(g)
    return {"ok": not (unmatched or unmatched_groups), "unmatched": unmatched,
            "matched": matched, "unmatched_groups": unmatched_groups}


def json_object(raw: str) -> dict[str, Any]:
    value = str(raw or "").strip()
    if value.startswith("```"):
        value = value.split("\n", 1)[-1].rsplit("```", 1)[0]
    start = value.find("{")
    decoder = json.JSONDecoder()
    try:
        parsed, _ = decoder.raw_decode(value[start:]) if start >= 0 else ({}, 0)
    except (json.JSONDecodeError, ValueError):
        # Providers occasionally return a truncated quote/comma while the
        # surrounding semantic object is intact.  Repair syntax only; every
        # caller still validates required fields and allowed decisions.
        fragment = value[start:] if start >= 0 else value
        try:
            from json_repair import repair_json
        except ModuleNotFoundError:
            parsed = _minimal_json_repair(fragment)
        else:
            parsed = repair_json(fragment, return_objects=True)
    if not isinstance(parsed, dict):
        raise ValueError("expected a JSON object")
    return parsed


def event_facts(params: dict, *, max_chars: int = 25000) -> str:
    """Prioritize actual terminals over recursively duplicated upstream prompts."""
    outputs = params.get('flow_outputs') or params.get('parent_flow_outputs') or {}
    facts = {'original_user_request':(params.get('intent_contract') or {}).get('original_request') or params.get('request'),
             'project_id':params.get('project_id'),
             'execution_constraints':(params.get('intent_contract') or {}).get('execution_constraints') or {}}
    recalled=(outputs.get('recall') or {}).get('semantic_output') or {}
    facts['memory_context']={k:recalled.get(k,[]) for k in ('lessons','active_habits','preferences')}
    if outputs.get('assess'):
        facts['cycle_assessment'] = outputs['assess'].get('semantic_output') or {}
    executed = (outputs.get('execute') or {}).get('semantic_output') or {}
    answer_status = (outputs.get('answer',{}).get('semantic_output') or {}).get('runtime_status')
    if answer_status:
        facts['answer_runtime_receipts'] = answer_status
    if executed.get('child_flow_id'):
        facts['executed_child_flow'] = {'flow_id':executed['child_flow_id'],
            'status':executed.get('child_status'), 'lineage':executed.get('child_lineage',{}),
            'source':'runtime parent/child resume receipt, not a model proposed next step'}
    inspected = (outputs.get('inspect') or {}).get('semantic_output', {})
    documents = {}
    for item in inspected.get('local_input_context') or []:
        for doc in item.get('documents') or []:
            documents[str(doc.get('path') or len(documents))] = doc
    context = {
        'operator_feedback':inspected.get('operator_feedback') or {},
        'verified_artifact_index':inspected.get('verified_artifact_index') or {},
        # 2026-10-24 问题60 提速：14b CPU prefill 时间随输入线性增长，
        # 各字段大幅截断（保留核心 JSON 结构，execute 正文直出不受影响）。
        'project_documents':json.dumps(list(documents.values()), ensure_ascii=False)[:8000],
        'continuation_request':str(params.get('request') or '')[:5000],
        'attachments':params.get('attachments') or [],
        'recent_execution':json.dumps(inspected.get('recent_execution', []), ensure_ascii=False)[:6000],
        'evidence_inputs':json.dumps(inspected.get('attached_evidence', []), ensure_ascii=False)[:4000]}
    # Latest execution/verification must survive the context budget.
    for key in ('init','execute','verify','reflect','route','select','critic','hypothesis','understand_3','inspect','recall','synthesize'):
        if key == 'select':
            facts.update(context)  # Sources before planning, after real terminals.
        value = outputs.get(key)
        if value:
            clean = {k:v for k,v in value.items() if k not in ('model_output','upstream','flow_outputs')}
            if key == 'verify' and isinstance(clean.get('semantic_output'), dict):
                clean['semantic_output'] = {k:v for k,v in clean['semantic_output'].items() if k != 'execution'}
            if key == 'inspect':
                semantic = clean.get('semantic_output') or {}
                clean = {k:v for k,v in semantic.items() if k not in ('recent_execution','attached_evidence')}
                if clean.get('local_input_context'):
                    clean['local_input_context'] = [{k:v for k,v in item.items() if k != 'documents'}
                                                    for item in clean['local_input_context']]
            facts[key] = json.dumps(clean, ensure_ascii=False)[:4000]
    if outputs.get('claims', {}).get('ok'):
        facts['verified_report'] = str(outputs['claims'].get('content') or '')[:6000]
        facts['verified_figures'] = [{k:a.get(k) for k in ('id','caption','measured')} for a in (outputs.get('visuals',{}).get('semantic_output') or {}).get('images',[])]
    prior = params.get('previous_semantic') or (params.get('previous') or {}).get('semantic_output')
    # Other domain flows have different node names; omitting them made a
    # failed browser phase invisible to the user-facing message composer.
    for key, value in outputs.items():
        if key not in facts and isinstance(value, dict) and key not in {'compose','message_critic','deduplicate','channel','send'}:
            facts[key] = {k:v for k,v in value.items() if k in
                          {'ok','status','error','summary','requires_human','business_delta','learning_delta'}}
            if isinstance(value.get('semantic_output'), dict) and value['semantic_output'].get('notes_excerpt'):
                facts[key]['notes_excerpt'] = str(value['semantic_output']['notes_excerpt'])[:2500]
            if isinstance(value.get('semantic_output'), dict):
                _so = value['semantic_output']
                _so_text = json.dumps(_so, ensure_ascii=False)
                # Real learning/source terminals must reach downstream LLMs:
                # their findings/borrowable_cards/claims are the substance this
                # job produced; dropping them made composers hallucinate.
                if re.search(r'(findings|borrowable_cards|core_idea|key_method|unsupported_claims|source_title)', _so_text, re.I):
                    facts[key]['semantic_output'] = _so_text[:4000]
    # Preserve the deterministic final settlement facts.  The generic compact
    # projection intentionally omits semantic_output, which previously hid the
    # apply/reload/rollback result from the final message reviewer.
    final = outputs.get('final_summary') or {}
    if isinstance(final, dict) and isinstance(final.get('semantic_output'), dict):
        semantic = final['semantic_output']
        facts['final_summary_receipt'] = {k:semantic.get(k) for k in (
            'message','decision','production_effective','governance_recorded',
            'matched_verified','runtime_verified','rollback_status',
            'evidence_verified','selected_issue_id')}
    if prior and not outputs: facts['previous'] = prior
    policy = (
        "纯本地 Event 的真实文件写入、回读和哈希回执也是执行证据，不要求每个动作都经过 shell 或 recent_execution。"
        "执行政策：在本次请求的授权和预算内自主查证、尝试和推进。此前模型提出的确认问题、阈值和技术路线不是用户硬约束。"
        "信息缺失时先读取输入文件所在项目的文档、已有脚本和结果，再做可复现检查或检索；不能把向用户提问当作下一次执行动作。"
        "后台动作失败时先读取 recent_execution 中的 checkpoint 和已完成命令回执，复用其中的真实部分结果；整体失败不表示前面的每条命令都没执行。命令行入口缺失不等于库的 Python/API 接口不可用；对照实际 import/调用回执选择已可用的入口，不能反复安装已可用能力。区分未记录、未知和已被证伪；缺注释本身不能证明某结构或性质不存在。"
        "原始目标未完成时，选择一个可实际执行、能补齐关键证据的动作；不得以重复解析或写说明冒充新进展。\n"
        "不同阶段的历史观察是不可变快照：打开视频时尚未转录与后续转录完成不是矛盾，不要修改旧playback记录。正式子Flow的终态和父子绑定可证明执行归属；域目录中的已核验产物可直接消费，不需要复制到work_dir或补写已完成标志才能算执行。下一步应利用内容推进，不能只对齐元数据。\n"
        "执行能力边界：project.action_execute已是Event，它内部只能用真实库与底层工具，不能递归调用其他Event。浏览器Bridge的read_page用于读取网页，voice_transcribe不是浏览器接口。完整视频学习通过本轮真实页面来源加next_flow_request.json请求browser_video_learning子Flow，由runtime顺序执行下载、转录、画面理解和综合；选择动作时就要使用这个能力边界，不再虚构CLI或同名函数。\n"
        "没有既有 before/after 记录不代表不能开展对照实验：可从当前源码或失败测试冻结基线，再构造候选真实运行。"
        "不得把尚待执行的实验结果作为允许开始实验的循环前置条件。采集器没有返回某字段，不等于原始来源不存在相应内容。\n"
    )
    return policy + json.dumps(facts, ensure_ascii=False)[:max_chars]
