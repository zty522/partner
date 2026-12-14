"""Direct API adapter with an explicit provider boundary.

Avoids the subprocess.PIPE deadlock on WSL (Python 3.13 parent, Python 3.11 child)
by using simple HTTP requests.
"""
import json, os, time, logging, threading, uuid
import requests
import concurrent.futures
from typing import Optional, List

logger = logging.getLogger(__name__)
_usage_local = threading.local()


def get_last_usage() -> dict:
    """Return provider-reported usage for the current calling thread."""
    return dict(getattr(_usage_local, "value", {}) or {})

# Load API key from Hermes env
def _load_deepseek_key():
    env_file = os.path.expanduser("~/.hermes/.env")
    if os.path.exists(env_file):
        for line in open(env_file):
            line = line.strip()
            if line.startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ.get("DEEPSEEK_API_KEY", "")

API_KEY = _load_deepseek_key()
API_BASE = "https://api.deepseek.com"
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
# ``config/api.json`` is authoritative.  Qwen is only the bootstrap default
# used when that file is unavailable; alternate providers require an explicit
# caller/config selection and are never silent fallbacks.
DEFAULT_PROVIDER = os.environ.get("PARTNER_DEFAULT_PROVIDER", "qwen")


def _resolve_api_json(provider: str = "", allow_ollama: bool = True) -> dict:
    """从 workspace config/api.json 读取 provider 配置（统一管理入口）。

    默认读取 api.json.default_provider（当前为 Qwen）。其他 provider 只能由
    调用方显式指定，绝不作为 fallback。

    解析顺序：~/.partner_workspace 指针 → workspace_root/config/api.json。
    任何失败都返回空 dict，调用方回退到环境变量 / 模块默认值。

    (2026-10-19) Windows-ollama mode: PARTNER_OLLAMA_BASE_URL 优先于 api.json。
    这是"方案 A"的真实开关：设置该 env 后，partner 的短 LLM 调用走
    Windows 原生 ollama（核显 GPU）。长上下文事件（preflight/design/execute/
    audit/PDF/monitor 等，Windows 核显 prefill 极慢 180s+ 跑不完）由 chat()
    传 allow_ollama=False 改走云端 qwen（本月 token 充足）。
    ollama 不需要真实 api_key（占位即可通过非空检查）。
    """
    if allow_ollama:
        _ollama_base = os.environ.get("PARTNER_OLLAMA_BASE_URL", "").strip()
        if _ollama_base:
            # (问题53) 零硬编码：模型名一律走 llm_config（env → api.json ollama 块），
            # 代码不写默认模型字面量；配置缺失返回空，由上层调用校验报错。
            from partner.runtime import llm_config as _llmcfg
            _m = os.environ.get("PARTNER_OLLAMA_MODEL") or _llmcfg.get("MODEL")
            _t = os.environ.get("PARTNER_OLLAMA_TEXT_MODEL") or _llmcfg.get("TEXT_MODEL") or _m
            _e = os.environ.get("PARTNER_OLLAMA_EXECUTE_MODEL") or _llmcfg.get("EXECUTE_MODEL") or _m
            return {
                "api_key": "ollama-local",
                "base_url": _ollama_base.rstrip("/").removesuffix("/v1"),
                "model": _m,
                "cognitive_model": _t,
                "execute_model": _e,
                "_provider": "ollama",
                "enable_thinking": False,
                "cognitive_thinking": False,
            }
    try:
        pointer = os.path.expanduser("~/.partner_workspace")
        ws_root = None
        if os.path.exists(pointer):
            raw = open(pointer, encoding="utf-8", errors="replace").read().strip()
            norm = raw.replace("\\", "/")
            if os.path.isabs(norm):
                ws_root = norm
            elif len(norm) >= 2 and norm[1] == ":":
                ws_root = "/mnt/" + norm[0].lower() + norm[2:]
        if not ws_root:
            return {}
        api_path = os.path.join(ws_root, "config", "api.json")
        if not os.path.exists(api_path):
            return {}
        with open(api_path, encoding="utf-8") as f:
            data = json.load(f)
        apis = data.get("apis", {}) or {}
        requested = str(provider or "").strip().lower()
        # (2026-09-14) 默认 provider 优先读 config/api.json 顶层 default_provider 字段，
        # 其次回退到 PARTNER_DEFAULT_PROVIDER env，最后才是模块常量 "qwen"。
        # 这样 operator 只需改 config 就能切换默认 LLM，不用动 env 或代码。
        cfg_default = str(data.get("default_provider") or "").strip().lower()
        selected_name = requested if requested else (cfg_default or DEFAULT_PROVIDER)
        primary = apis.get(selected_name, {}) or {}
        if not (str(primary.get("api_key") or "").strip() and str(primary.get("base_url") or "").strip()):
            return {}
        out = {}
        for k in ("api_key", "model", "base_url", "cognitive_model"):
            v = str(primary.get(k) or "").strip()
            if v:
                out[k] = v
        # Provider-specific OpenAI-compatible request controls remain explicit
        # operator config. In particular, Qwen 3.8 Flash defaults to extended
        # thinking, which is inappropriate for short typed Event JSON unless
        # the operator deliberately enables it.
        if isinstance(primary.get("enable_thinking"), bool):
            out["enable_thinking"] = primary["enable_thinking"]
        if isinstance(primary.get("cognitive_thinking"), bool):
            out["cognitive_thinking"] = primary["cognitive_thinking"]
        # base_url 剥掉尾部 /v1：chat() 内部固定拼 /v1/chat/completions，
        # 避免双 /v1 404。
        b = out.get("base_url", "")
        if b.endswith("/v1"):
            out["base_url"] = b[:-3]
        out["_provider"] = selected_name
        # Per-instance model overrides (e.g. {"02": "qwen3.8-max"}) survive the
        # whitelist so chat() can A/B different instances on flash vs pro.
        if isinstance(primary.get("instance_models"), dict) and primary["instance_models"]:
            out["instance_models"] = dict(primary["instance_models"])
        return out
    except Exception:
        return {}

def _direct_session() -> requests.Session:
    """Create one proxy-free session per request.

    A hard timeout leaves its HTTP thread alive until the socket timeout.  A
    process-global Session then lets the next Event reuse that in-flight or
    half-closed TLS connection, which caused cascades of SSL EOF/reset errors
    after one slow Qwen call.  Requests are infrequent and correctness matters
    more than keep-alive here, so every attempt owns and closes its connection.
    """
    session = requests.Session()
    session.trust_env = False
    return session


def _post_hard_timeout(url: str, headers: dict, payload: dict, proxies: dict, timeout: int):
    """requests.post 带外层硬超时。

    requests 的 timeout 在某些网络挂起条件下（连接建立后服务器不返回、DNS 偶发
    挂起等）可能不生效，导致请求无限期挂起。这里用 ThreadPoolExecutor + future
    timeout 做第二道保险，超时后放弃（后台线程会泄漏，但对长驻进程可接受，
    远好过整个事件循环被单个请求卡死）。
    """
    # (2026-09-14) read_timeout 设宽：minimax 长 prompt（autoevolution counter
    # 节点塞 audit 12 aspects + cycle 真实证据 + sources 实际源码 ≈ 30k+ token）
    # 经常 50-80s 才回，30s 太短直接 Read timed out。2026-10-09 上下文放大后
    # （event_facts 80k、supervision 每文件 20k）认知调用可达 120-250s，read_timeout
    # 上限从 180 提到 300；连接超时仍 15s（minimax 后端挂掉时不该等 60s 才建连）。
    # (2026-10-15) D1 后 design 等深调用的注入上下文再放大，qwen 生成经常 >300s，
    # 上限提到 600（与 _llm.py deep call_cap=480 的调用方预算错开一层）。
    # (2026-10-20) 问题45：本地 27b CPU 深调用实测 600-650s 仍没返回，socket
    # read timeout 600s 先于 DEEP=1500 触发（round_plan 642s / monitor_judge
    # 631s 均 read timeout）。上限提到 1500，与 DEEP env 对齐，让 future
    # timeout（timeout 参数）做最终兜底。
    def _do():
        read_timeout = max(60, min(timeout, 1500))
        hdrs = dict(headers)
        hdrs["Connection"] = "close"
        session = _direct_session()
        try:
            return session.post(url, headers=hdrs, json=payload,
                timeout=(min(15, timeout), read_timeout), proxies=proxies)
        finally:
            session.close()

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_do)
    try:
        return future.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        logger.warning("[DirectAPI] hard timeout after %ss (network hung)", timeout)
        return None
    finally:
        # Context-manager shutdown waits for the hung request, defeating the
        # caller deadline. Network requests retain their own socket timeout.
        executor.shutdown(wait=False, cancel_futures=True)


def _log_api_call(**kw):
    """记录 API 调用日志；失败不影响主流程。provider 来自统一配置。"""
    try:
        from ..api_log import append_api_call
        provider = DEFAULT_PROVIDER
        try:
            provider = _resolve_api_json().get("_provider", DEFAULT_PROVIDER)
        except Exception:
            pass
        append_api_call(provider, **kw)
    except Exception:
        pass


_LONG_GEN_PURPOSES = ("batch_plan", "action", "report", "focus_extract",
                      "project_execute")

# (2026-10-20) 短调用：快速失败语义，不受 DEEP 1500s 地板抬升（classify/
# 直复/意图分类等不该为一个坏请求等 25 分钟）。其余用途一律视为深认知。
_SHORT_PURPOSES = frozenset({
    'chat', 'direct_reply', 'classify', 'message_observe', 'message_intent',
})


def select_model_and_tokens(cfg: dict, purpose: str = "", max_tokens=None) -> tuple[str, int]:
    """模型与 max_tokens 选择（purpose 分流）。

    默认 provider：minimax（MiniMax-M3）。DeepSeek 不做隐式 fallback。
    长内容生成类 purpose（batch_plan/action/report/focus_extract）用 minimax 长生成模型；
    max_tokens ≥16000 防输出截断。
    普通对话（chat/classify/direct_reply 等）保持 api.json 配置模型。
    api.json 可加 long_gen_model / batch_plan_model 覆盖。
    """
    model = cfg.get("model") or os.environ.get("MINIMAX_MODEL") or "MiniMax-M3"
    mt = max_tokens
    if purpose in _LONG_GEN_PURPOSES:
        configured_model = str(cfg.get("model") or "").lower()
        provider = str(cfg.get("_provider") or (
            "deepseek" if configured_model.startswith("deepseek") else DEFAULT_PROVIDER
        )).lower()
        # minimax 没有"长生成"专属模型；batch_plan/action/report 都用同一型号。
        if provider == "minimax":
            provider_default = (cfg.get("model") or
                                os.environ.get("MINIMAX_LONG_GEN_MODEL") or "MiniMax-M3")
        elif provider == "deepseek":
            provider_default = (os.environ.get("DEEPSEEK_LONG_GEN_MODEL") or
                                "deepseek-v4-pro")
        elif provider == "ollama":
            # (2026-10-19) ollama: 长生成/action/report 用执行模型（7b/14b），
            # 不用 4b 默认聊天模型（4b 在 action 上下文下只会弃权/占位）。
            provider_default = (cfg.get("execute_model")
                                or os.environ.get("PARTNER_OLLAMA_EXECUTE_MODEL")
                                or cfg.get("model") or model)
        else:
            # Qwen and every other explicitly configured provider must never
            # receive a DeepSeek model name at its own endpoint.
            provider_default = cfg.get("model") or model
        model = (cfg.get("long_gen_model")
                 or (cfg.get("batch_plan_model") if purpose == "batch_plan" else "")
                 or provider_default)
        # (2026-10-24 问题62 B方案) ollama 是本地慢速推理，16384 的强制抬升
        # 会让 14b 单轮生成 1-2 小时（然后 length 截断/超时反复失败）。
        # 本地模型尊重调用方显式 max_tokens（如 execute 正文直出 4000），
        # 只有远程 API 长生成才抬到 16000 防截断。
        if provider == "ollama":
            if mt is None or mt < 256:
                mt = 256
        elif mt is None or mt < 16000:
            mt = 16000
    return model, mt


def _instance_from_workspace(workspace: str) -> str:
    path = os.path.normpath(str(workspace or ""))
    match = __import__("re").search(r"[/\\]instances[/\\](0[1-5])(?:$|[/\\])", path)
    return match.group(1) if match else ""


def _effective_timeout(timeout: int | None, purpose: str = "") -> int:
    """Resolve a chat timeout: deep purposes get at least the DEEP env floor
    (explicit small caps from _llm.py used to win and hard-timeout local 27b
    calls that legitimately take 5-25min); short purposes keep fast-fail
    semantics with the explicit value or the LITE env."""
    deep_env = int(os.environ.get("PARTNER_OLLAMA_DEEP_TIMEOUT_SEC", "2400") or 2400)
    lite_env = int(os.environ.get("PARTNER_OLLAMA_LITE_TIMEOUT_SEC", "600") or 600)
    is_deep = str(purpose or "") not in _SHORT_PURPOSES
    if timeout and timeout > 0:
        if purpose == "report_draft":
            # B3（2026-10-31）：report_draft 是 PDF 必达链路的关键节点。长草稿
            # 在 qwen 拥堵时可达 1500s 级超时，×3 重试 = 单节点 50-80min 卡点
            # （job_ed252df0 40min / SPEED_A3 实测 1586.7s + 1590.2s 两次
            # Read timed out）。不走 DEEP env 兜底，保持调用方显式上限
            # （call_model 传 600），超时快速失败走 draft 降级路径，保住 PDF。
            return int(timeout)
        if is_deep:
            # (2026-10-20) 修复：深认知调用（plan/design/reflect/judge 等）
            # 显式 120/355/480s call_cap 使 27b CPU 长调用必超。DEEP env 兜底：
            # 深调用至少 1500s，短调用保持显式快速失败。
            return max(int(timeout), deep_env)
        return int(timeout)
    return deep_env if is_deep else lite_env


def chat(prompt: str, max_tokens: int = 4096, temperature: float = 0.0,
         purpose: str = "chat", timeout: int | None = None, provider: str = "",
         *, workspace: str = "", instance_id: str = "", project_id: str = "",
         task_id: str = "", episode_id: str = "", event_type: str = "") -> str:
    """Send a chat request to the configured provider (Qwen by default).
    
    Returns the model's response text, or empty string on failure.
    """
    timeout = _effective_timeout(timeout, purpose)
    call_id = "model_" + uuid.uuid4().hex[:16]
    _usage_local.value = {"call_id": call_id, "purpose": purpose, "status": "started"}
    cfg = _resolve_api_json(provider)
    # (2026-10-19) URL 形式 provider = 显式 ollama base_url（OllamaLite 等
    # 旧调用把 self.provider 传成 base_url，导致 "No API key for provider=<URL>"）。
    # 直接构造 ollama 配置，让这些短调用正确落到本地 ollama。
    if str(provider or "").startswith(("http://", "https://")):
        _ub = str(provider).rstrip("/").removesuffix("/v1")
        # (2026-10-19) partner 常驻 WSL，而 Windows 原生 ollama 只能通过
        # WSL 网关 <ip> 访问；127.0.0.1/localhost 在 WSL 内连不通。
        # 显式 URL provider（如 Hermes 旧调用传来的 127.0.0.1）统一重写为网关。
        if "127.0.0.1" in _ub or "localhost" in _ub:
            _ub = _ub.replace("127.0.0.1", "<ip>").replace("localhost", "<ip>")
        # (问题53) 零硬编码：模型名一律走 llm_config（env → api.json ollama 块）。
        from partner.runtime import llm_config as _llmcfg2
        _m2 = os.environ.get("PARTNER_OLLAMA_MODEL") or _llmcfg2.get("MODEL")
        _t2 = os.environ.get("PARTNER_OLLAMA_TEXT_MODEL") or _llmcfg2.get("TEXT_MODEL") or _m2
        _e2 = os.environ.get("PARTNER_OLLAMA_EXECUTE_MODEL") or _llmcfg2.get("EXECUTE_MODEL") or _m2
        cfg = {
            "api_key": "ollama-local",
            "base_url": _ub,
            "model": _m2,
            "cognitive_model": _t2,
            "execute_model": _e2,
            "_provider": "ollama",
            "enable_thinking": False,
            "cognitive_thinking": False,
        }
    if not (cfg.get("api_key") and cfg.get("base_url")):
        # (2026-10-19) provider 传参错误/配置缺失（如裸 IP、未知名）时，
        # 回退到 api.json 默认 provider（当前 deepseek），保证事件链不因
        # provider 名错误而整体失败。
        _fallback = _resolve_api_json("", allow_ollama=False)
        if _fallback.get("api_key") and _fallback.get("base_url"):
            cfg = _fallback
            logger.info("[DirectAPI] cfg empty for provider=%r -> fallback default %s",
                        provider, _fallback.get("_provider"))
    # (2026-10-19) 全量 ollama：所有调用（短/长/监督）统一走本地 ollama，
    # 效果与 API 同层（enable_thinking=false 语义由模型选择保证——短调用
    # 用无思考 qwen2.5 系列，监督用 qwen3 深度判断）。旧"长上下文切云端"
    # 分流由 PARTNER_OLLAMA_ALLOW_CLOUD_SWITCH=1 显式恢复（默认关闭）。
    _ollama_short_purposes = frozenset({
        'chat', 'direct_reply', 'classify', 'message_observe', 'message_intent',
    })
    _allow_cloud_switch = os.environ.get(
        "PARTNER_OLLAMA_ALLOW_CLOUD_SWITCH", "").strip().lower() in {"1", "true", "yes", "on"}
    selected_provider = str(cfg.get("_provider") or provider or DEFAULT_PROVIDER).lower()
    if selected_provider == "ollama" and _allow_cloud_switch:
        _is_short = (str(purpose or '') in _ollama_short_purposes) or len(prompt) <= 3000
        if not _is_short:
            cfg = _resolve_api_json("", allow_ollama=False)
            _switched = str(cfg.get("_provider") or DEFAULT_PROVIDER).lower()
            logger.info("[DirectAPI] ollama->cloud switch: purpose=%s len=%d provider=%s",
                        purpose, len(prompt), _switched)
            selected_provider = _switched
    call_meta = {
        "workspace_root": workspace,
        "instance": instance_id or _instance_from_workspace(workspace),
        "project_id": project_id,
        "task_id": task_id,
        "episode_id": episode_id,
        "event_type": event_type,
    }
    selected_provider = str(cfg.get("_provider") or provider or DEFAULT_PROVIDER).lower()
    api_key = cfg.get("api_key") or (API_KEY if selected_provider == "deepseek" else "")
    model, max_tokens = select_model_and_tokens(cfg, purpose, max_tokens)
    # Per-instance model override (flash/pro A/B experiments).  api.json may
    # declare e.g. {"instance_models": {"02": "qwen3.8-max"}} so instance 02
    # runs its cognitive calls on the pro model while the rest stay on flash.
    _instance = instance_id or _instance_from_workspace(workspace)
    if _instance:
        _inst_models = cfg.get("instance_models") or {}
        if str(_instance) in _inst_models and _inst_models[str(_instance)]:
            model = str(_inst_models[str(_instance)])
    api_base = (cfg.get("base_url") or (API_BASE if selected_provider == "deepseek" else "")).rstrip("/")
    if not api_key:
        logger.error("[DirectAPI] No API key found for provider=%s", selected_provider)
        _log_api_call(**call_meta, purpose=purpose, status="failed", error="no api key", model=model)
        return ""

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    
    # Bypass any system proxy that might interfere
    proxies = {"http": None, "https": None}
    
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    if selected_provider == "qwen" and isinstance(cfg.get("enable_thinking"), bool):
        payload["enable_thinking"] = cfg["enable_thinking"]
    if selected_provider == "ollama":
        # (2026-10-19) qwen3 系默认 thinking：短事件 JSON 需要确定性直接输出。
        # 实测（ollama 0.40.6 + qwen3.6:27b）：顶层 enable_thinking /
        # options.enable_thinking / chat_template_kwargs 全部无效；唯一有效
        # 字段是顶层 "think": false（原生 /api/chat，content 直接非空）。
        payload["think"] = False
        if int(payload.get("max_tokens") or 0) < 256:
            payload["max_tokens"] = 256
    cognitive_purposes = {
        'intent_observe', 'intent_counter_read', 'intent_synthesize',
        'cycle_round_design', 'cycle_round_blueprint_critic', 'project_outcome_reflect',
        'cycle_iteration_next_decide', 'cycle_partner_audit',
        'learning_query_design', 'learning_source_select', 'learning_source_read',
        'learning_claim_crosscheck', 'learning_synthesize', 'learning_local_compare',
        'learning_local_idea_record', 'autoevolution_audit',
        'self_evolution_issue_diagnose', 'self_evolution_candidate_critic',
        'report_draft', 'message_factcheck',
        # (2026-10-30) 判定/记忆/消息检查类降 flash（无 thinking）：
        # project_plan_propose/message_critic/cycle_assess/cycle_input_eligibility/
        # cycle_problem_portfolio_update/cycle_memory_* 均为结构化短输出，
        # 走 max+thinking 使主链 plan 4min、critic 2min、promote 3min；
        # 判定正确性由闭包机制（iteration_next_decide）与 execute 契约把守。
        'autoevolution_read_plan', 'autoevolution_counter', 'autoevolution_design',
        'autoevolution_sources',
        'supervise_snapshot_round', 'supervise_expectations_update',
        'improvement_opportunity_assess', 'improvement_opportunity_select',
        'improvement_outcome_settle', 'improvement_narrative',
    }
    if (selected_provider == 'qwen' and purpose in cognitive_purposes
            and cfg.get('cognitive_thinking') is True):
        payload['enable_thinking'] = True
        cognitive_model = str(cfg.get('cognitive_model') or '').strip()
        if cognitive_model:
            payload['model'] = cognitive_model
    # (2026-10-19) ollama: 认知用途（规划/判定/审计等）直接用 text 模型（7b），
    # 4b 在这些长上下文判定上质量不足（表现为弃权/空 verdict）。
    # 扩展：ollama 模式下除纯聊天外的所有事件用途都走 7b——qwen3.6:27b 的
    # thinking 对长 prompt 不可靠（content 空只有 reasoning，被调用方判定失败）。
    if selected_provider == 'ollama':
        _ollama_purpose = str(purpose or '')
        if _ollama_purpose not in ('chat', 'direct_reply') and cfg.get('cognitive_model'):
            payload['model'] = cfg['cognitive_model']
    # Per-instance override is final: it must survive cognitive-model routing
    # above (project_plan_propose etc. would otherwise reset it to cognitive_model).
    _inst_models = cfg.get("instance_models") or {}
    if _instance and str(_instance) in _inst_models and _inst_models[str(_instance)]:
        payload['model'] = str(_inst_models[str(_instance)])
    # Keep extended reasoning for investigation and initial causal design.
    # Code serialization and source-grounded contract checks use the output
    # budget directly; independent review remains a separate model call.
    serialization_purposes = {'report_visual_plan', 'report_claim_repair', 'autoevolution_tests', 'autoevolution_test_repair', 'autoevolution_test_repair_2',
                              'autoevolution_test_review', 'autoevolution_test_confirm', 'autoevolution_test_confirm_2',
                              'autoevolution_design_confirm',
                              'autoevolution_candidate_1', 'autoevolution_candidate_2',
                              'autoevolution_design_schema_repair'}
    if selected_provider == 'minimax' and model.lower() == 'minimax-m3' and purpose in serialization_purposes:
        payload['thinking'] = {'type':'disabled'}
    if selected_provider == "deepseek":
        payload["reasoning_effort"] = "none"
    
    start = time.time()
    try:
        if purpose == "batch_plan":

            try:

                with open("/tmp/batch_plan_prompt.txt", "w") as _pf:

                    _pf.write(prompt)

            except: pass
        # (2026-10-19) ollama: /v1 OpenAI 兼容端点对 qwen3 的 enable_thinking
        # 不生效（thinking 把短 max_tokens 吃光 → content 空）。改用原生
        # /api/chat，options.enable_thinking=False 才真正生效；max_tokens
        # 映射为 num_predict，响应结构/usage 字段也走原生分支解析。
        _is_ollama = (selected_provider == "ollama")
        _endpoint = (f"{api_base}/api/chat" if _is_ollama
                     else f"{api_base}/v1/chat/completions")
        if _is_ollama:
            _np = int(payload.pop("max_tokens", 256) or 256)
            payload["num_predict"] = max(_np, 256)
            payload["stream"] = False
            # (2026-10-19 实测) 0.40.6 关闭 qwen3 thinking 的唯一有效字段：
            # 原生 /api/chat 顶层 "think": false（options.* 均无效）。
            payload["think"] = False
            # (2026-10-24 问题62) ollama 健康探测：/api/tags 3s 内不可达 →
            # ollama 未就绪/卡死/重启中，立即失败（不傻等 480s network hung）；
            # 可达但 chat 慢是真实推理，等待合理（llama-server CPU 增长佐证）。
            try:
                _probe = requests.get(f"{api_base}/api/tags", timeout=3,
                                      proxies={"http": None, "https": None})
                if _probe.status_code != 200:
                    logger.warning("[DirectAPI] ollama health check HTTP %s -> fast fail purpose=%s",
                                   _probe.status_code, purpose)
                    _usage_local.value = {"call_id": call_id, "purpose": purpose,
                                          "provider": selected_provider, "model": model,
                                          "status": "failed", "error": f"ollama health HTTP {_probe.status_code}"}
                    _log_api_call(**call_meta, model=model, purpose=purpose, status="failed",
                                  error=f"ollama health HTTP {_probe.status_code}",
                                  elapsed_ms=int((time.time() - start) * 1000),
                                  prompt_chars=len(prompt))
                    return ""
            except Exception as _he:
                logger.warning("[DirectAPI] ollama health check failed: %s -> fast fail purpose=%s",
                               _he, purpose)
                _usage_local.value = {"call_id": call_id, "purpose": purpose,
                                      "provider": selected_provider, "model": model,
                                      "status": "failed", "error": f"ollama unreachable: {_he}"}
                _log_api_call(**call_meta, model=model, purpose=purpose, status="failed",
                              error=f"ollama unreachable: {_he}",
                              elapsed_ms=int((time.time() - start) * 1000),
                              prompt_chars=len(prompt))
                return ""
        r = _post_hard_timeout(
            _endpoint,
            headers=headers,
            payload=payload,
            proxies=proxies,
            timeout=timeout,
        )
        if r is None:
            _usage_local.value = {"call_id": call_id, "purpose": purpose,
                                  "provider": selected_provider, "model": model,
                                  "status": "failed", "error": "hard timeout"}
            _log_api_call(**call_meta, model=model, purpose=purpose, status="failed",
                          error="hard timeout", elapsed_ms=int((time.time() - start) * 1000),
                          prompt_chars=len(prompt))
            return ""
        elapsed = time.time() - start
        if r.status_code == 200:
            data = r.json()
            if _is_ollama:
                _msg = data.get("message") or {}
                resp_content = str(_msg.get("content") or "")
                finish_reason = str(data.get("done_reason") or "")
                _pe = int(data.get("prompt_eval_count") or 0)
                _ec = int(data.get("eval_count") or 0)
                usage = {"prompt_tokens": _pe, "completion_tokens": _ec,
                         "total_tokens": _pe + _ec}
            else:
                resp_content = data["choices"][0]["message"].get("content") or ""
                if not resp_content and purpose not in {"title", "entry_decision", "chat", "direct_reply"}:
                    resp_content = (data["choices"][0]["message"].get("reasoning_content") or "")
                finish_reason = data["choices"][0].get("finish_reason", "")
                usage = data.get("usage") or {}
            _usage_local.value = {
                "call_id": call_id, "purpose": purpose, "status": "ok",
                "elapsed_ms": int(elapsed * 1000),
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "model": str(payload.get('model') or model), "provider": selected_provider,
                "finish_reason": finish_reason,
                "thinking_requested": (
                    "disabled" if payload.get("enable_thinking") is False else
                    "enabled" if payload.get("enable_thinking") is True else
                    payload.get('thinking', {}).get('type', 'default')
                ),
            }
            logger.info(f"[DirectAPI] {purpose} OK in {elapsed:.1f}s, prompt={len(prompt)}chars response={len(resp_content)}chars")
            thinking_requested = (
                "disabled" if payload.get("enable_thinking") is False else
                "enabled" if payload.get("enable_thinking") is True else
                payload.get('thinking', {}).get('type', 'default'))
            _log_api_call(**call_meta, model=str(payload.get('model') or model), base_url=api_base,
                          purpose=purpose, status="ok", thinking_requested=thinking_requested,
                          elapsed_ms=int(elapsed * 1000), prompt_chars=len(prompt),
                          response_chars=len(resp_content), finish_reason=finish_reason,
                          prompt_tokens=int(usage.get("prompt_tokens") or 0),
                          completion_tokens=int(usage.get("completion_tokens") or 0),
                          total_tokens=int(usage.get("total_tokens") or 0))
            # Fallback: if v4-flash returns empty on batch_plan, retry with v4-pro
            if (selected_provider == "deepseek" and purpose == "batch_plan"
                    and len(resp_content) < 10 and payload.get("model") == "deepseek-v4-flash"):
                logger.warning(f"[DirectAPI] v4-flash returned empty, falling back to v4-pro...")
                fallback_payload = dict(payload)
                fallback_payload["model"] = "deepseek-v4-pro"
                try:
                    fr = _post_hard_timeout(
                        f"{api_base}/v1/chat/completions",
                        headers=headers,
                        payload=fallback_payload,
                        proxies=proxies,
                        timeout=max(timeout, 120),
                    )
                    if fr is None:
                        logger.warning("[DirectAPI] v4-pro fallback hard timeout")
                        _log_api_call(**call_meta, model="deepseek-v4-pro", base_url=api_base, purpose=purpose,
                                      status="failed", error="fallback hard timeout",
                                      elapsed_ms=int((time.time() - start) * 1000),
                                      prompt_chars=len(prompt))
                        return ""
                    if fr.status_code == 200:
                        fb_data = fr.json()
                        fb_content = fb_data["choices"][0]["message"]["content"]
                        fb_usage = fb_data.get("usage") or {}
                        logger.info(f"[DirectAPI] v4-pro fallback OK in {time.time()-start:.1f}s, {len(fb_content)} chars")
                        _log_api_call(**call_meta, model="deepseek-v4-pro", base_url=api_base, purpose=purpose,
                                      status="ok", elapsed_ms=int((time.time() - start) * 1000),
                                      prompt_chars=len(prompt), response_chars=len(fb_content),
                                      prompt_tokens=int(fb_usage.get("prompt_tokens") or 0),
                                      completion_tokens=int(fb_usage.get("completion_tokens") or 0),
                                      total_tokens=int(fb_usage.get("total_tokens") or 0),
                                      error="fallback_from_v4_flash_empty")
                        return fb_content
                    else:
                        logger.warning(f"[DirectAPI] v4-pro fallback HTTP {fr.status_code}")
                        _log_api_call(**call_meta, model="deepseek-v4-pro", base_url=api_base, purpose=purpose,
                                      status="failed", error=f"fallback HTTP {fr.status_code}",
                                      elapsed_ms=int((time.time() - start) * 1000),
                                      prompt_chars=len(prompt))
                except Exception as fe:
                    logger.warning(f"[DirectAPI] v4-pro fallback failed: {fe}")
                    _log_api_call(**call_meta, model="deepseek-v4-pro", base_url=api_base, purpose=purpose,
                                  status="failed", error=f"fallback exception: {fe}",
                                  elapsed_ms=int((time.time() - start) * 1000),
                                  prompt_chars=len(prompt))
            return resp_content
        else:
            _usage_local.value = {"call_id": call_id, "purpose": purpose,
                                  "provider": selected_provider, "model": model,
                                  "status": "failed", "http_status": r.status_code,
                                  "elapsed_ms": int(elapsed * 1000),
                                  "error": f"HTTP {r.status_code}"}
            logger.warning(f"[DirectAPI] {purpose} HTTP {r.status_code} in {elapsed:.1f}s: {r.text[:200]}")
            _log_api_call(**call_meta, model=model, base_url=api_base, purpose=purpose, status="failed",
                          error=f"HTTP {r.status_code}: {r.text[:150]}",
                          elapsed_ms=int(elapsed * 1000), prompt_chars=len(prompt))
            return ""
    except Exception as e:
        elapsed = time.time() - start
        _usage_local.value = {"call_id": call_id, "purpose": purpose,
                              "provider": selected_provider, "model": model,
                              "status": "failed", "elapsed_ms": int(elapsed * 1000),
                              "error": type(e).__name__}
        logger.warning(f"[DirectAPI] {purpose} failed in {elapsed:.1f}s: {e}")
        _log_api_call(**call_meta, model=model, base_url=api_base, purpose=purpose, status="failed",
                      error=str(e), elapsed_ms=int(elapsed * 1000), prompt_chars=len(prompt))
        return ""
