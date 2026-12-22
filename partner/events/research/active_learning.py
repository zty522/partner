"""External-knowledge active learning Events."""
from __future__ import annotations

from typing import Any
from pathlib import Path
import json
import logging
import os
import re

from partner.event_fabric.catalog import EventDefinition
from partner.events._llm import call_model, json_object
from .quality import build_claims_table, expand_queries, synthesize_research
from partner.runtime.action_execution import write_json
from partner.adapters.search_providers import ProviderReceipt, configured_web_provider, receipt_from_stats
from .web_evidence import fetch_web_source, safe_web_url


def _semantic(params: dict[str, Any], *node_ids: str) -> dict[str, Any]:
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    for node_id in node_ids:
        row = outputs.get(node_id)
        if isinstance(row, dict):
            value = row.get("semantic_output")
            if isinstance(value, dict):
                return value
    previous = params.get("previous_semantic")
    return dict(previous) if isinstance(previous, dict) else {}


def _existing_landing_job_id(ctx: Any, action_text: str) -> str:
    """全局落地去重（问题 31 断点B 过度投递）：扫描 jobs 目录，若已存在
    "执行主动学习交接单的落地动作"且动作文本前缀相同的 job（无论是否在途），
    返回其 job_id，调用方直接复用、不再重复投递。

    实机：05 主 job 的学习环节被软编排多次执行 transfer_mapping，每次内建投递
    1 个几乎相同的落地 job（job_8ca349924a74/b94911900011/bc94717050d4/
    b1b278bda19f 等 4 个），浪费 token 并排队阻塞。route_next 的单次
    landing_submitted 去重拦不住跨次投递，必须在投递前全局查重。
    """
    try:
        jobs_dir = Path(str(getattr(ctx, 'workspace', '') or '')) / 'state' / 'application' / 'jobs'
        if not jobs_dir.is_dir():
            return ''
        key = re.sub(r'\s+', '', str(action_text or ''))[:80]
        if not key:
            return ''
        for f in jobs_dir.glob('*.json'):
            try:
                d = json.loads(f.read_text(encoding='utf-8'))
            except Exception:
                continue
            req = str(d.get('request') or '')
            if not req.startswith('执行主动学习交接单的落地动作'):
                continue
            norm = re.sub(r'\s+', '', req)[:80]
            if norm and norm[:60] == key[:60]:
                return str(d.get('job_id') or '')
    except Exception:
        return ''
    return ''


def _llm(ctx: Any, params: dict[str, Any], purpose: str, instruction: str) -> dict[str, Any]:
    # (2026-10-28 提速 15) 此前把整个 params（含 flow_outputs 全部前序节点输出，
    # read 节点常带论文/文档全文）dump 48000 字符喂给 LLM——learning_claim_crosscheck
    # 实测 31k token / 412s。改为定向瘦身：非 flow_outputs 字段原样保留（
    # question/queries 等本节点输入），flow_outputs 每个节点只保留
    # ok/status/summary/evidence_refs/urls 等结构字段 + semantic_output 截断
    # 到 3000 字符/节点，总上限 24000。绑定来源片段仍保留（3000/源足够定位）。
    slim_params = dict(params)
    flow_outputs = params.get('flow_outputs')
    if isinstance(flow_outputs, dict):
        slim = {}
        for key, node in flow_outputs.items():
            if not isinstance(node, dict):
                slim[key] = node
                continue
            compact = {'ok': node.get('ok'), 'status': node.get('status')}
            for short in ('summary', 'reason', 'question', 'error'):
                if node.get(short):
                    compact[short] = str(node[short])[:600]
            semantic = node.get('semantic_output')
            if isinstance(semantic, dict):
                kept = dict(semantic)
                for sk, sv in list(kept.items()):
                    if isinstance(sv, str) and len(sv) > 3000:
                        kept[sk] = sv[:3000]
                    elif isinstance(sv, list) and len(sv) > 12:
                        kept[sk] = sv[:12]
                compact['semantic_output'] = kept
            elif isinstance(semantic, str) and semantic:
                compact['semantic_output'] = semantic[:3000]
            slim[key] = compact
        slim_params['flow_outputs'] = slim
    raw, usage = call_model(ctx, purpose=purpose, prompt=(instruction
        + "\n只输出 JSON。知识来源必须可追溯；模型记忆不是外部证据。\n输入="
        + json.dumps(slim_params, ensure_ascii=False)[:24000]))
    value = json_object(raw)
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": str(value.get("reason") or value.get("question") or purpose),
            "token_usage": usage, "model_output": raw}


def question_formulate(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    # Gap-driven learning (2026-10-10): the learning question must target the
    # previous round's unmet evidence requirements, not a generic curiosity.
    # outcome_verify persists gap_report.json into the job working dir; the
    # active-learning child runs in the same job, so read it directly.
    gaps = []
    try:
        ws = str(getattr(ctx, 'workspace', '') or '')
        jid = str(getattr(ctx, 'job_id', '') or '')
        gap_path = Path(ws) / 'state/event_runtime/work' / jid / 'gap_report.json'
        if gap_path.is_file():
            data = json.loads(gap_path.read_text())
            for row in data.get('round_gaps') or []:
                g = str(row.get('gap') or '')
                if g:
                    gaps.append(g)
    except Exception:
        pass
    gap_note = ('\n【缺口驱动】上一轮核验未满足的缺口（学习必须优先针对这些缺口补能力，'
                'question 必须直接关联至少一条）：' + json.dumps(gaps, ensure_ascii=False)[:8000]
                if gaps else '')
    return _llm(ctx, params, "learning_question_formulate",
        ("把项目当前未知变成一个答案会改变下一行动的可证伪问题。字段 question,decision_impact,"
         "known,unknown,stop_rule。问题必须聚焦本轮真实推进缺口：读了什么、差什么、需要外部学什么。"
         + gap_note))


def source_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _llm(ctx, params, "learning_source_plan",
        "为问题设计多源检索计划，优先论文原文、官方文档和源代码。字段 "
        "queries,source_types,primary_sources,crosscheck_rule,download_plan。queries每项必须有text；"
        "primary_sources必须非空且至少含2条真实可访问的外部来源URL（arXiv论文原文、GitHub仓库或文件、"
        "官方文档均可）；即使是内部接口类问题，也必须给出相邻领域真实来源（如世界模型评估基准、"
        "typed evaluator可审计性设计、JEV类决策接口的公开资料），不得因问题偏内部就清空primary_sources。"
        "URL必须是可直接读取的精确http(s) URL，不得是通配模式、搜索语法或需要再点击的列表页。"
        "本地路径只能来自本轮已验证的输入清单；禁止从记忆猜测历史job路径，禁止通配符。"
        "download_plan可给出需要分步下载的URL，与primary_sources同样优先真实外部来源。"
        "必须遵守提示词顶部注入的用户偏好笔记（Mind Notes preference）：学习来源仅限学术文献类"
        "（arXiv/期刊会议论文/GitHub/官方文档/权威技术资料）；禁止选择小红书（xiaohongshu.com）等"
        "社交平台链接作为学习来源；若笔记注入包含其他来源约束，一并遵守。")


def _classify_source_kind(url: str) -> str:
    """Classify URL into paper/code/doc."""
    lower = url.lower()
    if any(h in lower for h in ('arxiv.org', 'pubmed', 'semanticscholar', 'aclweb', 'openreview')):
        return 'paper'
    if any(h in lower for h in ('github.com', 'gitlab.com', 'bitbucket.org')):
        return 'code'
    return 'doc'


LOCAL_TARGET_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])((?:[A-Za-z0-9_.-]+/)+|(?:[A-Za-z0-9_.-]+\.(?:md|markdown|txt|pdf|json|jsonl|csv|py|rst)))"
)
_EXTERNAL_INTENT_RE = re.compile(
    r"(?i)(https?://|arxiv|github|gitlab|最新|网上|在线|联网|检索|搜一下|查资料|找资料|调研|survey|literature)"
)
_NO_EXTERNAL_RE = re.compile(
    r"(?i)(不要|不做|不进行|无需|不需要|禁止|别|不用).{0,16}(外部|网络|网上|在线)?(检索|调研|文献|论文|arxiv|搜索)"
)


def _local_source_targets(request: str, ctx: Any, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Existing local files/directories the request explicitly names.

    A request that points at concrete local evidence (``papers/``, ``external/``,
    ``config/app.yaml``) should not be silently replaced by web search results.
    This is a scope decision, not a latency shortcut: the same rule applies to
    any flow and only to paths that actually exist in the workspace.
    """

    roots: list[Path] = []
    for value in (getattr(ctx, 'working_dir', ''),
                  getattr(ctx, 'workspace', ''),
                  params.get('workspace'),
                  Path.cwd()):
        if not value:
            continue
        candidate = Path(str(value)).expanduser()
        if candidate.is_dir() and candidate not in roots:
            roots.append(candidate)
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in LOCAL_TARGET_RE.finditer(str(request or '')):
        token = match.group(1).strip().rstrip('/')
        if not token or token in seen:
            continue
        seen.add(token)
        for root in roots:
            candidate = (root / token).resolve()
            try:
                candidate.relative_to(root.resolve())
            except ValueError:
                continue
            if candidate.is_dir():
                try:
                    children = sorted(item.name for item in candidate.iterdir()
                                      if not item.name.startswith('.'))
                except OSError:
                    children = []
                found.append({'path': str(token), 'kind': 'dir', 'resolved': str(candidate),
                              'files': children[:50], 'count': len(children)})
                break
            if candidate.is_file():
                found.append({'path': str(token), 'kind': 'file', 'resolved': str(candidate),
                              'files': [candidate.name], 'count': 1})
                break
    return found


def _expand_arxiv_url(url: str) -> str:
    """Convert arXiv abs page URL to PDF URL."""
    import re
    m = re.search(r'arxiv\.org/abs/(\d+\.\d+)', url)
    if m:
        return f'https://arxiv.org/pdf/{m.group(1)}.pdf'
    return url


def _refine_search_queries(ctx: Any, request: str) -> list[str]:
    """LLM-refine a free-form request into 1-3 concise search queries.

    Research/explain flows have no source_plan node, so the raw user request
    would otherwise be used verbatim as a query ("调研一下世界模型、自进化相关
    的文献…") — useless for both arXiv and web search.  Refine it once; on any
    LLM failure fall back to the trimmed request.
    """
    prompt = (
        "把下面的用户请求提炼成 1-3 个用于文献/网页检索的简洁查询词（关键词式，"
        "每个不超过 12 个词，可直接用于 arXiv 与搜索引擎）。"
        "只输出 JSON：{\"queries\": [\"...\", \"...\"]}。\n请求="
        + str(request)[:1500]
    )
    try:
        from partner.events._llm import call_model, json_object
        raw, _usage = call_model(ctx, purpose="source_retrieve.query_refine", prompt=prompt,
                                 inject_notes=False)
        value = json_object(raw)
        rows = value.get("queries") or []
        out = [str(q).strip() for q in rows if str(q).strip()]
        return out[:3]
    except Exception:
        return []


logger = logging.getLogger(__name__)

_CODING_AGENT_HINTS = (
    "agent", "coding", "code generation", "software", "program", "llm",
    "language model", "harness", "rsi", "self-improv", "recursive self",
)
_MEDICAL_HINTS = (
    "medical", "clinical", "radiology", "segmentation", "mri", "ct image",
    "ultrasound", "pathology", "医学", "影像", "病理",
)


def _arxiv_categories(query: str) -> list[str]:
    """Discipline categories that match the query topic.

    (2026-12-09) The URL used to be hard-coded to medical imaging
    (cs.CV/eess.IV/physics.med-ph), so a coding-agent / RSI research turn could
    never surface a relevant paper.  Medical keeps its categories; coding/agent/
    LLM topics map to AI/CL/SE/LG; anything else searches the cs.* core set.
    """
    low = str(query or "").lower()
    if any(h in low for h in _CODING_AGENT_HINTS):
        return ["cs.AI", "cs.CL", "cs.SE", "cs.LG"]
    if any(h in low for h in _MEDICAL_HINTS):
        return ["cs.CV", "eess.IV", "physics.med-ph"]
    return ["cs.AI", "cs.CL", "cs.SE", "cs.LG", "cs.CV"]


def _arxiv_search_url(query: str, max_results: int = 5) -> str:
    import urllib.parse
    q = urllib.parse.quote(str(query))
    cats = "+OR+".join(f"cat:{c}" for c in _arxiv_categories(query))
    return (f"https://export.arxiv.org/api/query?search_query=all:{q}+AND+({cats})"
            f"&start=0&max_results={max_results}&sortBy=relevance")


# (2026-12-09) arXiv 会把突发检索整段限流（HTTP 429）。一次 429 之后同一出口 IP
# 通常要等几分钟才恢复；若每个 query、每一轮还照常重试 3 次，只会把 flow 的时间
# 预算烧光，最后仍然拿不到论文（实机 conv_8b97a13045e8：两次 429 后整轮 abstain）。
# 进入冷却期后直接跳过 arXiv，改走 OpenAlex 兜底。
_ARXIV_THROTTLE_UNTIL = 0.0
_ARXIV_THROTTLE_SECONDS = 600.0


def _arxiv_throttle_active() -> bool:
    import time
    return time.time() < _ARXIV_THROTTLE_UNTIL


def _fetch_arxiv_feed(url: str) -> str:
    """Fetch the arXiv feed with https→http fallback and a bounded 429 backoff."""
    import time
    import urllib.error
    import urllib.request
    if time.time() < _ARXIV_THROTTLE_UNTIL:
        logger.info("arxiv search throttled (cooldown); skipping %s", url[:120])
        return ""
    candidates = [url]
    if url.startswith("https://"):
        candidates.append(url.replace("https://", "http://", 1))
    errors: list[str] = []
    for attempt in range(3):
        target = candidates[attempt % len(candidates)]
        try:
            req = urllib.request.Request(target, headers={"User-Agent": "Partner/0.1"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                xml = resp.read().decode("utf-8", errors="replace")
            if "<entry>" in xml or "<feed" in xml:
                return xml
            errors.append("empty arxiv feed")
            time.sleep(2)
        except urllib.error.HTTPError as exc:  # noqa: PERF203 -- explicit 429 policy
            retry_after = 0
            try:
                retry_after = int(exc.headers.get("Retry-After") or 0)
            except (TypeError, ValueError, AttributeError):
                retry_after = 0
            errors.append(f"HTTP {exc.code}: {exc.reason}"[:120])
            # arXiv throttles bursts; honour Retry-After but never stall a flow for
            # more than 20s per attempt.
            if exc.code == 429:
                # One 429 means the exit IP is blocked for a while: stop hammering
                # arXiv, let the flow fall back to OpenAlex, and cool down.
                globals()["_ARXIV_THROTTLE_UNTIL"] = time.time() + _ARXIV_THROTTLE_SECONDS
            pause = min(20, max(6, retry_after)) if exc.code == 429 else 3
            time.sleep(pause)
        except Exception as exc:  # noqa: BLE001 -- degrade to [] but leave a trace
            errors.append(f"{type(exc).__name__}: {exc}"[:200])
            time.sleep(2)
    logger.warning("arxiv search degraded url=%s errors=%s", url[:120], errors[-2:])
    return ""


_TOPIC_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "are", "was",
    "were", "will", "can", "code", "year", "want", "need", "their", "them",
    "what", "which", "should", "about", "using", "make", "more", "than",
}


def _topic_terms(text: str) -> set[str]:
    """Topic words the retrieved papers must match (empty = accept anything)."""
    low = str(text or "").lower()
    terms: set[str] = set()
    if re.search(r"\brsi\b|recursive self-improvement|递归自我改进|自我改进", low):
        terms |= {"rsi", "recursive self-improvement", "self-improvement",
                  "self-improving"}
    if re.search(r"coding agent|coding-agent|代码智能体|编程智能体|\bagent\b", low):
        terms |= {"coding agent", "coding-agent", "agent"}
    if "风险" in low or re.search(r"\brisk\b", low):
        terms |= {"risk", "safety", "guardrail"}
    terms |= {w for w in re.findall(r"[a-z][a-z0-9-]{3,}", low) if w not in _TOPIC_STOP}
    return terms


def _paper_relevant(row: dict, terms: set[str]) -> bool:
    """True when the paper title/snippet matches at least one topic term."""
    if not terms:
        return True
    hay = (str(row.get("title") or "") + " " + str(row.get("snippet") or "")).lower()
    return any(_term_in_text(term, hay) for term in terms)


def _arxiv_search(query: str, max_results: int = 5) -> list[dict]:
    """Key-less arXiv API relevance search; returns abs URL + title + snippet."""
    import re
    import html as _html
    # (2026-12-09) topic-aware categories + retry, see _arxiv_categories/_fetch_arxiv_feed.
    # 医学影像仍是其中一类，但 coding agent / RSI 主题改走 cs.AI/cs.CL/cs.SE/cs.LG。
    xml = _fetch_arxiv_feed(_arxiv_search_url(query, max_results))
    if not xml:
        return []
    entries = re.findall(r"<entry>.*?</entry>", xml, flags=re.DOTALL)
    rows: list[dict] = []
    for entry in entries[:max_results]:
        t = re.search(r"<title>(.*?)</title>", entry, flags=re.DOTALL)
        ident = re.search(r"<id>(.*?)</id>", entry, flags=re.DOTALL)
        s = re.search(r"<summary>(.*?)</summary>", entry, flags=re.DOTALL)
        published = re.search(r"<published>(.*?)</published>", entry, flags=re.DOTALL)
        if not t or not ident:
            continue
        title = _html.unescape(re.sub(r"\s+", " ", t.group(1))).strip()
        link = str(ident.group(1)).strip().replace("http://", "https://")
        snippet = (_html.unescape(re.sub(r"\s+", " ", s.group(1))).strip()[:400]
                   if s else "")
        pub_year = None
        if published:
            _m = re.search(r"(\d{4})", published.group(1))
            if _m:
                pub_year = int(_m.group(1))
        rows.append({"title": title, "url": link, "snippet": snippet,
                     "published": str(published.group(1))[:10] if published else "",
                     "published_year": pub_year})
    return rows


# (2026-12-09) Key-less paper fallback.  arXiv is the best backend for
# "调研/查文献", but it rate-limits bursts (HTTP 429) and then every retry in the
# round is wasted.  OpenAlex exposes a key-less works search that returns title /
# doi / year / reconstructable abstract, so a throttled arXiv round can still
# produce real paper evidence instead of abstaining.
_OPENALEX_API = "https://api.openalex.org/works"
_OPENALEX_SELECT = "id,doi,title,publication_year,abstract_inverted_index"


def _openalex_search_url(query: str, max_results: int = 5) -> str:
    import urllib.parse
    params = {
        "search": str(query),
        "per-page": str(max(1, min(int(max_results), 25))),
        "select": _OPENALEX_SELECT,
    }
    return _OPENALEX_API + "?" + urllib.parse.urlencode(params)


def _abstract_from_inverted_index(index: Any) -> str:
    """Rebuild the abstract text from OpenAlex's word→positions inverted index."""
    if not isinstance(index, dict) or not index:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in index.items():
        if not isinstance(positions, (list, tuple)):
            continue
        for position in positions:
            if isinstance(position, int):
                pairs.append((position, str(word)))
    pairs.sort(key=lambda item: item[0])
    return " ".join(word for _, word in pairs)[:400]


def _openalex_rows(payload: Any, max_results: int = 5) -> list[dict]:
    """Parse an OpenAlex works payload into the same row shape as _arxiv_search."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="replace")
    if isinstance(payload, str):
        try:
            value = json.loads(payload)
        except (TypeError, ValueError):
            return []
    elif isinstance(payload, dict):
        value = payload
    else:
        return []
    rows: list[dict] = []
    for work in (value.get("results") or [])[:max_results]:
        if not isinstance(work, dict):
            continue
        title = str(work.get("title") or "").strip()
        if not title:
            continue
        url = str(work.get("doi") or "").strip()
        if url and not url.startswith(("https://", "http://")):
            url = "https://doi.org/" + url.lstrip("/")
        if not url:
            work_id = str(work.get("id") or "").strip()
            if work_id:
                url = work_id if work_id.startswith(("https://", "http://")) else "https://openalex.org/" + work_id.lstrip("/")
        if not url.startswith(("https://", "http://")):
            continue
        year = work.get("publication_year")
        rows.append({
            "title": title,
            "url": url,
            "snippet": _abstract_from_inverted_index(work.get("abstract_inverted_index")),
            "published": "",
            "published_year": int(year) if isinstance(year, int) else None,
        })
    return rows


def _openalex_search(query: str, max_results: int = 5) -> list[dict]:
    """Key-less OpenAlex works search; returns [] on any failure (never raises)."""
    import urllib.error
    import urllib.request
    url = _openalex_search_url(query, max_results)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Partner/0.1 (research)"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = resp.read()
        return _openalex_rows(payload, max_results)
    except (urllib.error.URLError, OSError, ValueError, TypeError) as exc:
        logger.warning("openalex search degraded query=%s error=%s",
                       str(query)[:80], f"{type(exc).__name__}: {exc}"[:160])
        return []


def _openalex_fallback_rows(query_texts: list[str], topic_terms: set[str],
                            max_queries: int = 2, per_query: int = 10) -> tuple[list[dict], dict]:
    """OpenAlex fallback used when arXiv returned nothing (throttled or empty).

    Applies the same topic relevance gate as the arXiv branch so a fallback can
    never smuggle off-topic papers into a research turn.
    """
    import time
    stats = {"openalex_queries": 0, "openalex_rows": 0, "openalex_kept": 0,
             "openalex_relevance_filtered": 0, "openalex_seconds": 0.0,
             "openalex_used": False}
    started = time.monotonic()
    collected: list[dict] = []
    for query in [q for q in query_texts if str(q).strip()][:max_queries]:
        stats["openalex_queries"] += 1
        rows = _openalex_search(str(query), max_results=per_query)
        stats["openalex_rows"] += len(rows)
        if not rows:
            continue
        if topic_terms:
            relevant = [row for row in rows if _paper_relevant(row, topic_terms)]
            stats["openalex_relevance_filtered"] += len(rows) - len(relevant)
            rows = relevant
        collected.extend(row for row in rows[:5]
                         if str(row.get("url") or "").startswith(("https://", "http://")))
        if collected:
            break
    stats["openalex_kept"] = len(collected)
    stats["openalex_used"] = bool(collected)
    stats["openalex_seconds"] = round(time.monotonic() - started, 2)
    return collected, stats


def _crossref_fallback_rows(query_texts: list[str], topic_terms: set[str],
                            max_queries: int = 2, per_query: int = 10,
                            *, workspace: str = "") -> tuple[list[dict], dict]:
    """Crossref fallback for literature turns when arXiv/OpenAlex are empty.

    Returns DOI landing URLs plus real metadata; failures are reported in stats
    instead of being silently treated as zero results.

    Last rung (2026-12-22): when Crossref itself yields zero rows, the
    multi-source client in ``partner.knowledge.external_search`` is queried
    through ``partner.knowledge.searcher.search_external`` with Semantic
    Scholar (the one scholarly source the arXiv/OpenAlex/Crossref chain does
    not cover).  The delegation lives inside this helper so callers and tests
    that stub ``_crossref_fallback_rows`` stay untouched.
    """

    import html as _html
    import json as _json
    import re as _re
    import time
    import urllib.error
    import urllib.parse
    import urllib.request

    stats = {"crossref_queries": 0, "crossref_rows": 0, "crossref_kept": 0,
             "crossref_relevance_filtered": 0, "crossref_seconds": 0.0,
             "crossref_used": False, "crossref_errors": []}
    started = time.monotonic()
    collected: list[dict] = []
    for query in [q for q in query_texts if str(q).strip()][:max_queries]:
        stats["crossref_queries"] += 1
        url = "https://api.crossref.org/works?" + urllib.parse.urlencode({
            "query.bibliographic": str(query), "rows": max(1, per_query),
            "select": "DOI,title,abstract,URL,published,container-title",
        })
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Partner/0.1 (https://github.com/zty522/partner)"})
            with urllib.request.urlopen(req, timeout=25) as response:
                payload = _json.loads(response.read().decode("utf-8", "replace"))
            items = ((payload or {}).get("message") or {}).get("items") or []
        except Exception as exc:  # noqa: BLE001 - provider failures are data
            stats["crossref_errors"].append(str(exc)[:200])
            continue
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            doi = str(item.get("DOI") or "").strip()
            if not doi:
                continue
            title = item.get("title") or []
            title = str(title[0]) if isinstance(title, list) and title else str(title or "")
            abstract = _re.sub(r"<[^>]+>", " ", str(item.get("abstract") or ""))
            abstract = _html.unescape(_re.sub(r"\s+", " ", abstract)).strip()
            published = item.get("published") or {}
            date_parts = published.get("date-parts") if isinstance(published, dict) else None
            year = None
            if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list):
                year = date_parts[0][0] if date_parts[0] else None
            rows.append({"url": "https://doi.org/" + doi, "title": title,
                         "snippet": abstract[:800], "published": str(year or ""),
                         "published_year": year, "source_kind": "paper",
                         "provider": "crossref"})
        stats["crossref_rows"] += len(rows)
        if topic_terms:
            relevant = [row for row in rows if _paper_relevant(row, topic_terms)]
            stats["crossref_relevance_filtered"] += len(rows) - len(relevant)
            rows = relevant
        collected.extend(rows[:5])
        if collected:
            break
    # Crossref's own receipt must not claim rows that came from the final
    # Semantic Scholar rung: record its counters before delegating.
    stats["crossref_kept"] = len(collected)
    stats["crossref_used"] = bool(collected)
    stats["crossref_seconds"] = round(time.monotonic() - started, 2)
    if not collected and stats.get("crossref_rows", 0) == 0:
        _external_rows, _external_stats = _external_search_fallback_rows(
            [str(q) for q in query_texts if str(q).strip()][:max_queries],
            topic_terms, max_queries=max_queries, per_query=per_query,
            workspace=workspace)
        stats.update(_external_stats)
        collected.extend(_external_rows)
    return collected, stats


def _external_search_fallback_rows(query_texts: list[str], topic_terms: set[str],
                                   *, max_queries: int = 1, per_query: int = 6,
                                   workspace: str = "") -> tuple[list[dict], dict]:
    """Final literature fallback via the multi-source external search client.

    This is the only place the research Event calls
    ``partner.knowledge.external_search``.  Failure is isolated: any import,
    transport or provider error is recorded in the stats (never raised) and the
    caller simply keeps its existing empty result.  Results pass through the
    same topic relevance gate as the arXiv/OpenAlex/Crossref rows so a fallback
    can never smuggle off-topic papers into a research turn.
    """

    import time

    stats = {
        "external_search_queries": 0,
        "external_search_rows": 0,
        "external_search_kept": 0,
        "external_search_relevance_filtered": 0,
        "external_search_seconds": 0.0,
        "external_search_used": False,
        "external_search_cache_hits": 0,
        "external_search_errors": [],
    }
    started = time.monotonic()
    collected: list[dict] = []
    try:
        from partner.knowledge.searcher import search_external
    except Exception as exc:  # noqa: BLE001 - retrieval enhancement is optional
        stats["external_search_errors"].append(f"import: {str(exc)[:160]}")
        stats["external_search_seconds"] = round(time.monotonic() - started, 2)
        return collected, stats

    try:
        timeout = float(os.environ.get("PARTNER_EXTERNAL_SEARCH_RETRIEVE_TIMEOUT", "10") or 10)
    except ValueError:
        timeout = 10.0
    try:
        retries = int(os.environ.get("PARTNER_EXTERNAL_SEARCH_RETRIEVE_RETRIES", "1") or 1)
    except ValueError:
        retries = 1
    allow_network = str(os.environ.get("PARTNER_EXTERNAL_SEARCH_ALLOW_NETWORK", "1")).strip().lower() not in (
        "0", "false", "no", "off")

    for query in [str(q) for q in query_texts if str(q).strip()][:max(1, max_queries)]:
        stats["external_search_queries"] += 1
        try:
            response = search_external(
                query,
                sources=("semantic_scholar",),
                limit=max(1, int(per_query)),
                workspace=str(workspace or ""),
                allow_network=allow_network,
                timeout=timeout,
                retries=retries,
            )
        except Exception as exc:  # noqa: BLE001 - one provider must not fail the Event
            stats["external_search_errors"].append(f"{type(exc).__name__}: {str(exc)[:160]}")
            continue
        if not isinstance(response, dict):
            continue
        cache = response.get("cache") if isinstance(response.get("cache"), dict) else {}
        if cache.get("hit"):
            stats["external_search_cache_hits"] += 1
        errors_obj = response.get("errors")
        if isinstance(errors_obj, dict):
            for source, error in errors_obj.items():
                if isinstance(error, dict):
                    stats["external_search_errors"].append(
                        f"{source}: {str(error.get('code') or 'error')}")
        results_obj = response.get("results")
        if not isinstance(results_obj, (list, tuple)):
            results_obj = []
        rows: list[dict] = []
        for record in results_obj:
            if not isinstance(record, dict):
                continue
            url = str(record.get("url") or "")
            if not url.startswith(("https://", "http://")):
                continue
            year = record.get("year")
            rows.append({
                "title": str(record.get("title") or ""),
                "url": url,
                "snippet": str(record.get("abstract") or ""),
                "published": str(year or ""),
                "published_year": year if isinstance(year, int) else None,
                "source_kind": "paper",
                "provider": str(record.get("source") or "external_search"),
            })
        stats["external_search_rows"] += len(rows)
        if topic_terms:
            relevant = [row for row in rows if _paper_relevant(row, topic_terms)]
            stats["external_search_relevance_filtered"] += len(rows) - len(relevant)
            rows = relevant
        collected.extend(rows[: max(1, int(per_query))])
        if collected:
            break
    stats["external_search_kept"] = len(collected)
    stats["external_search_used"] = bool(collected)
    stats["external_search_seconds"] = round(time.monotonic() - started, 2)
    return collected, stats


def _expand_local_project(root: Path, directory: Path) -> list[dict]:
    """Expand a local project directory into receipts the research pass can read.

    Produces one receipt containing README + a shallow directory tree + a few
    key source files, so "看一看 /mnt/e/work/projects/tom" becomes real
    project reading instead of an unreadable-path error.
    """
    import hashlib
    from partner.runtime.action_execution import write_json
    root = Path(root)
    receipts: list[dict] = []
    if not root.is_dir():
        return receipts
    readme = None
    for name in ('README.md', 'readme.md', 'README', 'Readme.md', 'README.txt'):
        candidate = root / name
        if candidate.is_file() and candidate.stat().st_size <= 1_000_000:
            readme = candidate
            break
    tree_lines: list[str] = []
    try:
        for level, entries in _walk_tree(root, max_depth=2, max_entries=60):
            tree_lines.append(f'[{level}]')
            tree_lines.extend(entries)
    except Exception:
        pass
    suffixes = {'.py', '.ipynb', '.md', '.txt', '.json', '.yaml', '.yml',
                '.toml', '.sh', '.c', '.cpp', '.h', '.r', '.jl', '.ts', '.js'}
    key_files: list[Path] = []
    try:
        candidates = [p for p in root.rglob('*') if p.is_file()
                      and p.suffix.lower() in suffixes
                      and p.stat().st_size <= 400_000
                      and '/.git/' not in str(p)
                      and 'node_modules' not in str(p)
                      and '__pycache__' not in str(p)]
        candidates.sort(key=lambda p: p.stat().st_size, reverse=True)
        key_files = candidates[:6]
    except Exception:
        pass
    parts = [f'# 本地项目：{root}']
    if readme:
        parts.append('## README')
        parts.append(readme.read_text(encoding='utf-8', errors='replace')[:6000])
    if tree_lines:
        parts.append('## 目录结构')
        parts.append('\n'.join(tree_lines)[:4000])
    if key_files:
        parts.append('## 关键文件摘录')
        for path in key_files:
            rel = str(path.relative_to(root))
            try:
                text = path.read_text(encoding='utf-8', errors='replace')[:5000]
            except OSError:
                continue
            parts.append(f'### {rel}\n{text}')
    body = '\n\n'.join(parts)
    if len(body.strip()) < 50:
        return receipts
    target = directory / ('local_' + hashlib.sha256(str(root).encode()).hexdigest()[:16])
    target.mkdir(parents=True, exist_ok=True)
    raw_path, text_path = target / 'source.bin', target / 'source.txt'
    encoded = body.encode('utf-8')
    raw_path.write_bytes(encoded)
    text_path.write_text(body, encoding='utf-8')
    receipt = {
        'url': 'file-project://' + root.name,
        'final_url': str(root.resolve()), 'content_type': 'text/markdown',
        'bytes': len(encoded), 'raw_path': str(raw_path), 'text_path': str(text_path),
        'sha256': hashlib.sha256(encoded).hexdigest(),
        'text_sha256': hashlib.sha256(encoded).hexdigest(),
        'text_chars': len(body), 'source_kind': 'local_project',
        'local_project': str(root.resolve()),
    }
    write_json(target / 'receipt.json', receipt)
    receipts.append(receipt)
    return receipts


def _walk_tree(root: Path, max_depth: int = 2, max_entries: int = 60) -> list[tuple[str, list[str]]]:
    """Yield (level_header, entry_lines) pairs for a shallow directory tree."""
    out: list[tuple[str, list[str]]] = []
    for depth in range(1, max_depth + 1):
        lines: list[str] = []
        try:
            entries = sorted(root.glob('*/' * depth + '*'),
                             key=lambda p: (p.is_file(), p.name.lower()))
        except Exception:
            break
        for path in entries[:max_entries]:
            if path.name.startswith('.') or path.name in {'node_modules', '__pycache__'}:
                continue
            lines.append(('📄 ' if path.is_file() else '📁 ') + path.name + ('/' if path.is_dir() else ''))
        if lines:
            out.append((f'level{depth}', lines))
    return out


def _expand_github_url(url: str, directory: Path) -> list[dict]:
    """For GitHub repo URLs, fetch README + directory listing + key source files.
    Returns list of receipts (may be empty on failure)."""
    import re
    m = re.match(r'https?://github\.com/([^/]+/[^/]+)(?:/(.+))?', url)
    if not m:
        return []
    repo_path = m.group(1)
    subpath = m.group(2) or ''
    receipts = []
    import httpx
    # Fetch README
    readme_url = f'https://raw.githubusercontent.com/{repo_path}/HEAD/README.md'
    try:
        with httpx.Client(timeout=15, follow_redirects=True, trust_env=False) as client:
            resp = client.get(readme_url, headers={'User-Agent': 'Partner source reader'})
            if resp.status_code == 200 and len(resp.content) > 100:
                import hashlib
                folder = directory / hashlib.sha256(readme_url.encode()).hexdigest()[:20]
                folder.mkdir(parents=True, exist_ok=True)
                text = resp.content.decode('utf-8', errors='replace')
                (folder / 'source.bin').write_bytes(resp.content)
                (folder / 'source.txt').write_text(text, encoding='utf-8')
                from partner.runtime.action_execution import write_json
                receipt = {
                    'url': readme_url, 'final_url': readme_url,
                    'content_type': 'text/markdown', 'bytes': len(resp.content),
                    'raw_path': str(folder / 'source.bin'), 'text_path': str(folder / 'source.txt'),
                    'sha256': hashlib.sha256(resp.content).hexdigest(),
                    'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                    'text_chars': len(text), 'source_kind': 'code',
                    'github_repo': repo_path, 'github_file': 'README.md',
                }
                write_json(folder / 'receipt.json', receipt)
                receipts.append(receipt)
    except Exception:
        pass
    # Fetch directory listing via GitHub API
    api_url = f'https://api.github.com/repos/{repo_path}/contents/{subpath}'
    try:
        with httpx.Client(timeout=15, follow_redirects=True, trust_env=False) as client:
            resp = client.get(api_url, headers={'User-Agent': 'Partner source reader',
                                                 'Accept': 'application/vnd.github.v3+json'})
            if resp.status_code == 200:
                items = json.loads(resp.content.decode('utf-8', errors='replace'))
                if isinstance(items, list):
                    # Pick up to 5 key source files (prioritize .py, .js, .ts, .rs, .go)
                    code_exts = {'.py', '.js', '.ts', '.rs', '.go', '.java', '.c', '.cpp', '.h'}
                    code_files = [it for it in items
                                  if isinstance(it, dict) and it.get('type') == 'file'
                                  and Path(str(it.get('name', ''))).suffix in code_exts]
                    for item in code_files[:5]:
                        raw_url = item.get('download_url') or ''
                        if raw_url:
                            try:
                                with httpx.Client(timeout=10, follow_redirects=True, trust_env=False) as c2:
                                    r2 = c2.get(raw_url, headers={'User-Agent': 'Partner source reader'})
                                    if r2.status_code == 200 and len(r2.content) > 50:
                                        import hashlib as _hl
                                        folder = directory / _hl.sha256(raw_url.encode()).hexdigest()[:20]
                                        folder.mkdir(parents=True, exist_ok=True)
                                        text = r2.content.decode('utf-8', errors='replace')
                                        (folder / 'source.bin').write_bytes(r2.content)
                                        (folder / 'source.txt').write_text(text, encoding='utf-8')
                                        from partner.runtime.action_execution import write_json
                                        receipt = {
                                            'url': raw_url, 'final_url': raw_url,
                                            'content_type': 'text/plain', 'bytes': len(r2.content),
                                            'raw_path': str(folder / 'source.bin'),
                                            'text_path': str(folder / 'source.txt'),
                                            'sha256': _hl.sha256(r2.content).hexdigest(),
                                            'text_sha256': _hl.sha256(text.encode()).hexdigest(),
                                            'text_chars': len(text), 'source_kind': 'code',
                                            'github_repo': repo_path,
                                            'github_file': item.get('name', ''),
                                        }
                                        write_json(folder / 'receipt.json', receipt)
                                        receipts.append(receipt)
                            except Exception:
                                pass
    except Exception:
        pass
    return receipts



def _win_browser_fetch(url: str) -> dict:
    """Fetch a login-walled page through the Windows-side browser fetcher.

    Partner runs inside WSL; xiaohongshu blocks WSL's egress IP / headless
    automation, but the Windows network stack + system Edge (msedge channel)
    + the dedicated logged-in profile pass.  win_fetch.py returns one JSON
    object on stdout: {status,title,text,media_urls,screenshot_path,reason,url}.
    """
    import subprocess
    win_py = os.environ.get('PARTNER_WIN_PY') or '/mnt/c/Users/<local-user>/partner_browser_env/Scripts/python.exe'
    win_script = os.environ.get('PARTNER_WIN_FETCH') or '~/partner/scripts/browser/win_fetch.py'
    try:
        proc = subprocess.run([win_py, win_script, url],
                              capture_output=True, text=True, timeout=180)
        out = (proc.stdout or '').strip()
        if not out:
            return {'status': 'fetch_failed',
                    'reason': 'win_fetch empty output: ' + str(proc.stderr or '')[:150]}
        value = json.loads(out)
        return value if isinstance(value, dict) else {'status': 'fetch_failed',
                                                      'reason': 'win_fetch non-dict output'}
    except Exception as exc:
        return {'status': 'fetch_failed', 'reason': f'win_fetch error: {str(exc)[:200]}'}



def _read_source_images(ctx: Any, media_urls: list[str], directory: Path,
                        limit: int = 8) -> tuple[str, int]:
    """Download up to ``limit`` images and ask the vision-capable model to
    transcribe long-image body text (xiaohongshu long-image notes).

    Partner's model backend (qwen3.8-flash) natively accepts image inputs via
    adapter.chat_with_images; the transcript is merged into the source text so
    borrowable_cards can quote the long-image content like normal prose.

    Returns (transcript, downloaded_count). Empty transcript when no image
    could be downloaded or the adapter has no vision support.
    """
    adapter = getattr(ctx, "adapter", None)
    if adapter is None or not hasattr(adapter, "chat_with_images"):
        return "", 0
    import hashlib as _hl
    import httpx
    import base64
    img_dir = Path(directory) / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
    # media_urls 混有头像/平台图标（sns-avatar / fe-platform，小图非正文）。
    # 优先取 webpic 图床的正文字图；无则退回原顺序。
    candidates = [u for u in media_urls
                  if "webpic" in u and "avatar" not in u and "fe-platform" not in u]
    if not candidates:
        candidates = list(media_urls)
    for url in candidates[:limit]:
        try:
            if str(url).startswith('data:image'):
                # 登录态降级时 win_fetch 返回内联 data:image/png;base64 缩略图，
                # 同样解码落盘转写（正文长图仍可读）。
                content = base64.b64decode(str(url).split(',', 1)[1])
                if len(content) < 1000:
                    continue
                p = img_dir / (_hl.sha256(str(url).encode()).hexdigest()[:16] + ".img")
                p.write_bytes(content)
                paths.append(str(p))
                continue
            with httpx.Client(timeout=30, follow_redirects=True, trust_env=False) as client:
                resp = client.get(url, headers={"User-Agent": ua})
            if resp.status_code != 200 or len(resp.content) < 1000:
                continue
            p = img_dir / (_hl.sha256(url.encode()).hexdigest()[:16] + ".img")
            p.write_bytes(resp.content)
            paths.append(str(p))
        except Exception:
            continue
    if not paths:
        return "", 0
    prompt = (
        "这些图片是一篇小红书长图笔记的正文切片（可能跨多张图连续成文）。"
        "请逐张读取图片中的全部文字与关键视觉信息，把长图正文完整转写为文本；"
        "不要编造看不见的内容；表格/示意图请描述其结构与关键数据。"
        "最后用一句总结这篇笔记的核心观点。"
    )
    # 逐张调用：qwen 视觉路径对批量输入是"一张失败整批放弃"，
    # 坏图（头像/图标/签名过期图）不应拖垮整篇长图的转写。
    transcripts: list[str] = []
    for p in paths:
        try:
            t = adapter.chat_with_images(prompt, [p])
        except Exception:
            t = ""
        t = (t or "").strip()
        if t and "__PARTNER_AGENT_STILL_RUNNING" not in t and "unavailable" not in t.lower():
            transcripts.append(t)
    if not transcripts:
        return "", 0
    return "\n\n".join(transcripts), len(paths)


def _xhs_search_fallback(ctx: Any, url: str, query_texts: list[str],
                         directory: Path) -> tuple[dict | None, dict]:
    """When the xiaohongshu page is login-walled / bodyless, search the open
    web for a non-xhs mirror (InfoQ/知乎/CSDN …) carrying the full text and
    fetch it with the plain HTTP reader.

    Returns (receipt, meta) where receipt is None when no usable mirror was
    found.  The receipt carries ``source_kind=search_fallback`` and the
    original query so provenance stays auditable.
    """
    adapter = getattr(ctx, "adapter", None)
    candidates: list[str] = []
    for row in query_texts:
        row = str(row).strip()
        if not row:
            continue
        if row not in candidates and len(row) >= 6:
            candidates.append(row)
        if len(candidates) >= 2:
            break
    if not candidates:
        return None, {}
    from partner.runtime.source_evidence import fetch, read_verified
    variants = _search_variants(candidates)
    seen: set[str] = set()
    attempts: list[dict] = []
    # 1) adapter.search_web (LLM/agent-backed) if available
    if adapter is not None and hasattr(adapter, "search_web"):
        for query in variants[:2]:
            try:
                rows = adapter.search_web(query)[:6]
            except Exception:
                rows = []
            for row in rows:
                hit_url = str(getattr(row, 'url', '') or '').strip()
                if (not hit_url.startswith(('https://', 'http://')) or hit_url in seen
                        or any(d in hit_url for d in ('xiaohongshu.com', 'xhslink.com',
                                                      'bilibili.com', 'b23.tv'))):
                    continue
                seen.add(hit_url)
                attempts.append({'url': hit_url,
                                 'title': str(getattr(row, 'title', '') or ''),
                                 'query': query})
    # 2) deterministic Bing/Sogou HTML search (WSL-reachable; the DDG
    #    instant-answer API is not a real web search and returns no results)
    for query in variants[:2]:
        for hit in _web_search_urls(query, limit=8):
            hit_url = str(hit.get('url') or '').strip()
            if (not hit_url.startswith(('https://', 'http://')) or hit_url in seen
                    or any(d in hit_url for d in ('xiaohongshu.com', 'xhslink.com',
                                                  'bilibili.com', 'b23.tv'))):
                continue
            seen.add(hit_url)
            attempts.append({'url': hit_url,
                             'title': str(hit.get('title') or ''),
                             'query': query})
    # Prefer candidates whose title overlaps the original query: mirrors that
    # paraphrase the queried title are far more likely to carry the full text
    # than brand homepages / unrelated news.
    gate = re.sub(r'\s+', '', (candidates[0] or '').lower())
    for a in attempts:
        t = re.sub(r'[\s,，。.?？!！:：;；\-_~～()（）"“”\'’]+', '',
                   str(a.get('title') or '').lower())
        if gate and t:
            a['_overlap'] = len(set(gate) & set(t)) / len(set(gate))
        else:
            a['_overlap'] = 0.0
    attempts.sort(key=lambda a: a.get('_overlap', 0.0), reverse=True)
    for attempt in attempts[:8]:
        fetched_text: str = ""
        receipt = None
        # 1) plain HTTP reader (works for direct article pages)
        try:
            receipt = fetch(attempt['url'], directory)
            text = read_verified(receipt, limit=20000, query=attempt['query'])
            fetched_text = str(text.get('text') or '').strip()
        except Exception:
            pass
        # 2) login-state Windows browser for Sogou redirect links / WeChat
        #    articles (httpx cannot follow Sogou's JS/cookie jumps)
        if len(fetched_text) < 200:
            try:
                win = _win_browser_fetch(attempt['url'])
                if str(win.get('status')) in ('text_available', 'metadata_only'):
                    fetched_text = str(win.get('text') or '').strip()
                    if len(fetched_text) >= 200:
                        import hashlib as _hl
                        folder = directory / _hl.sha256(attempt['url'].encode()).hexdigest()[:20]
                        folder.mkdir(parents=True, exist_ok=True)
                        body = fetched_text.encode('utf-8')
                        raw_path, txt_path = folder / 'source.bin', folder / 'source.txt'
                        raw_path.write_bytes(body)
                        txt_path.write_text(fetched_text, encoding='utf-8')
                        from partner.runtime.action_execution import write_json
                        media = [str(m) for m in (win.get('media_urls') or [])
                                 if str(m).startswith(('http://', 'https://'))][:40]
                        receipt = {'url': attempt['url'], 'final_url': attempt['url'],
                                   'content_type': 'text/html(win-browser)',
                                   'bytes': len(body), 'raw_path': str(raw_path),
                                   'text_path': str(txt_path),
                                   'sha256': _hl.sha256(body).hexdigest(),
                                   'text_sha256': _hl.sha256(body).hexdigest(),
                                   'text_chars': len(fetched_text),
                                   'browser_channel': True,
                                   'title': str(win.get('title') or ''),
                                   'media_urls': media}
                        write_json(folder / 'receipt.json', receipt)
            except Exception:
                pass
        if len(fetched_text) < 200 or receipt is None:
            continue
        # Relevance gate.  (1) Latin entities from the ORIGINAL query are a
        # hard gate: a mirror that never mentions any queried latin entity is
        # rejected.  (2) The search-result title must share >= 50% of the
        # distinct characters of the original query — this rejects brand
        # homepages (title "OpenAI") and unrelated news while accepting
        # mirrors whose title paraphrases the queried title.
        gate_query = candidates[0]
        lowered = fetched_text.lower()
        latin_entities = re.findall(r'[A-Za-z][A-Za-z0-9._-]{2,}', gate_query)
        latin_hits = sum(1 for w in latin_entities if w.lower() in lowered)
        if latin_entities and latin_hits == 0:
            continue
        norm_q = set(re.sub(r'\s+', '', gate_query.lower()))
        norm_t = set(re.sub(r'[\s,，。.?？!！:：;；\-_~～()（）"“”\'’]+', '',
                            str(attempt.get('title') or '').lower()))
        if norm_q and norm_t:
            overlap = len(norm_q & norm_t) / len(norm_q)
            if overlap < 0.5:
                continue
        receipt = dict(receipt)
        receipt['source_kind'] = 'search_fallback'
        receipt['search_query'] = attempt['query']
        receipt['search_title'] = str(attempt['title'] or '')[:200]
        receipt['original_url'] = url
        return receipt, {'query': attempt['query'], 'matched': attempt['url'],
                         'title': str(attempt['title'] or '')[:200]}
    return None, {'searched': variants, 'attempted': len(attempts)}


def _query_keywords(query: str) -> set[str]:
    """Extract discriminating keywords from a Chinese/English query for the
    relevance gate: latin tokens len>=3 plus CJK runs len>=4."""
    kws: set[str] = set()
    for token in re.findall(r'[A-Za-z][A-Za-z0-9._-]{2,}', query):
        kws.add(token)
    for run in re.findall(r'[\u4e00-\u9fff]{4,}', query):
        kws.add(run)
    return kws


def _search_variants(query_texts: list[str]) -> list[str]:
    """Build up to 4 search-friendly query variants from the plan queries.

    Exact-quoted and entity-augmented variants are tried before the raw query
    because Bing tokenises bare Chinese queries around the first entity (e.g.
    "OpenAI …" returns the OpenAI homepage)."""
    base = ' '.join(query_texts[:2]).strip()
    variants: list[str] = []
    first = (query_texts[0] or '').strip() if query_texts else ''
    if base and base not in variants:
        variants.append(base)
    if first:
        entities = re.findall(r'[A-Za-z][A-Za-z0-9._-]{2,}', first)
        numbers = re.findall(r'[\d]{2,}(?: ?亿|亿)?', first)
        topic = ''
        m = re.search(r'([\u4e00-\u9fff]{4,8}Jev)|(Jev[\u4e00-\u9fff]{4,8})', first)
        if m:
            topic = m.group(0)
        parts = entities[:3] + numbers[:2]
        if topic:
            parts.append(topic)
        if parts:
            aug = ' '.join(dict.fromkeys(parts))
            if aug and aug not in variants:
                variants.append(aug)
            # Jev-first variant: search engines brand-hijack queries that
            # start with "OpenAI", returning official homepages; putting the
            # rare entity first yields genuine analysis mirrors.
            jf = [p for p in parts if 'Jev' in p or 'jev' in p] + [p for p in parts if 'Jev' not in p and 'jev' not in p]
            if jf:
                jf_q = ' '.join(jf)
                if jf_q not in variants:
                    variants.append(jf_q)
    if first and len(first) >= 6:
        quoted = '"' + first + '"'
        if quoted not in variants:
            variants.append(quoted)
    return variants[:4]


_SEARCH_CACHE: dict[str, tuple[float, list[dict]]] = {}


def _web_search_urls(query: str, limit: int = 6) -> list[dict]:
    """Deterministic web search via httpx with engine rotation and cooling.

    Search engines rate-limit anonymous scraping and degrade repeated queries
    (word-splitting to the brand term).  The FIRST request in a fresh session
    is the most reliable, so we try Sogou, cool down, try Bing, cool down,
    then retry Sogou once.  Results are cached for 10 minutes per query so
    repeated fallback calls do not re-trigger rate limits.  Returns
    [{'url','title'}] deduplicated."""
    import time as _time
    now = _time.time()
    cached = _SEARCH_CACHE.get(query)
    if cached and now - cached[0] < 600:
        return cached[1]
    # 0) Sogou WeChat-article search: by far the most reliable channel for
    #    Chinese news/analysis titles (it returns the mp.weixin.qq.com
    #    redirect directly, which win_fetch renders with login state).
    hits = _sogou_weixin_search(query, limit=limit)
    if len(hits) < 1 or _weixin_hits_relevant(hits, query) < 1:
        # cookie-less httpx results degrade to unrelated headlines; fall back
        # to the real-browser search page (stable, login-state session).
        hits = _sogou_weixin_search_win(query, limit=limit)
    if len(hits) >= 1:
        _SEARCH_CACHE[query] = (now, hits)
        return hits
    _time.sleep(6)
    hits = _sogou_search(query, limit=limit)
    if len(hits) >= 2:
        _SEARCH_CACHE[query] = (now, hits)
        return hits
    _time.sleep(8)
    hits += _bing_search(query, limit=limit)
    if len(hits) >= 2:
        _SEARCH_CACHE[query] = (now, hits)
        return hits
    _time.sleep(8)
    hits += _sogou_search(query, limit=limit)
    seen: set = set()
    out: list[dict] = []
    for h in hits:
        if h['url'] not in seen:
            out.append(h)
            seen.add(h['url'])
        if len(out) >= limit:
            break
    _SEARCH_CACHE[query] = (now, out)
    return out


def _weixin_hits_relevant(hits: list[dict], query: str) -> int:
    """Count how many WeChat hits overlap the query by >= 40% of distinct
    characters — cookie-less searches sometimes return unrelated headlines."""
    gate = set(re.sub(r'\s+', '', query.lower()))
    if not gate:
        return len(hits)
    n = 0
    for h in hits:
        t = set(re.sub(r'[\s,，。.?？!！:：;；\-_~～()（）"“”\'’]+', '',
                       str(h.get('title') or '').lower()))
        if t and len(gate & t) / len(gate) >= 0.4:
            n += 1
    return n


def _sogou_weixin_search_win(query: str, limit: int = 6) -> list[dict]:
    """Search WeChat articles through the real Windows browser (login state,
    stable results).  Returns /link?url=... redirect URLs whose targets are
    mp.weixin.qq.com articles."""
    import urllib.parse as _up
    search_url = ('https://weixin.sogou.com/weixin?type=2&ie=utf8&s_from=input&query='
                  + _up.quote(query) + '&__search_mode=1')
    results: list[dict] = []
    try:
        win = _win_browser_fetch(search_url)
        rows = win.get('search_results') or []
        for row in rows[:limit * 3]:
            hit_url = str(row.get('url') or '').strip()
            title = str(row.get('title') or '').strip()
            if not hit_url.startswith(('http://', 'https://')):
                continue
            if 'weixin.sogou.com/link' not in hit_url and 'mp.weixin.qq.com' not in hit_url:
                continue
            results.append({'url': hit_url, 'title': title[:200]})
            if len(results) >= limit:
                break
    except Exception:
        pass
    return results


def _sogou_weixin_search(query: str, limit: int = 6) -> list[dict]:
    """Search WeChat public-account articles via weixin.sogou.com.

    Returns /link?url=... redirect URLs (resolved against weixin.sogou.com)
    that lead to mp.weixin.qq.com articles — the highest-quality Chinese
    analysis mirror channel.  No cookies required; the plain reader can follow
    the redirect only sometimes, so callers usually need win_fetch."""
    import httpx as _httpx
    results: list[dict] = []
    try:
        with _httpx.Client(timeout=15, follow_redirects=True, trust_env=False) as client:
            resp = client.get('https://weixin.sogou.com/weixin',
                              params={'type': 2, 'query': query, 'ie': 'utf8',
                                      's_from': 'input'},
                              headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                                     'AppleWebKit/537.36 Chrome/120 Safari/537.36'})
        if resp.status_code != 200 or '请输入验证码' in resp.text or 'antispider' in resp.text:
            return results
        for m in re.finditer(r'<h3>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                             resp.text, re.S):
            hit_url = m.group(1).strip()
            title = re.sub(r'<[^>]+>', '', m.group(2)).strip()
            if hit_url.startswith('/'):
                hit_url = 'https://weixin.sogou.com' + hit_url
            if hit_url.startswith(('http://', 'https://')):
                results.append({'url': hit_url, 'title': title[:200]})
            if len(results) >= limit:
                break
    except Exception:
        pass
    return results


def _sogou_search(query: str, limit: int = 6) -> list[dict]:
    import httpx as _httpx
    results: list[dict] = []
    try:
        with _httpx.Client(timeout=12, follow_redirects=True, trust_env=False) as client:
            resp = client.get('https://www.sogou.com/web',
                              params={'query': query},
                              headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                                     'AppleWebKit/537.36 Chrome/120 Safari/537.36'})
        if resp.status_code != 200 or '安全验证' in resp.text or 'antispider' in resp.text:
            return results
        for m in re.finditer(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                             resp.text, re.S):
            hit_url = m.group(1).strip().replace('&amp;', '&')
            title = re.sub(r'<[^>]+>', '', m.group(2)).strip()
            if hit_url.startswith('/'):
                hit_url = 'https://www.sogou.com' + hit_url
            if hit_url.startswith(('http://', 'https://')):
                results.append({'url': hit_url, 'title': title[:200]})
            if len(results) >= limit:
                break
    except Exception:
        pass
    return results


def _bing_search(query: str, limit: int = 6) -> list[dict]:
    import base64 as _b64
    import httpx as _httpx
    results: list[dict] = []
    try:
        with _httpx.Client(timeout=15, follow_redirects=True, trust_env=False) as client:
            resp = client.get('https://www.bing.com/search',
                              params={'q': query, 'mkt': 'zh-CN'},
                              headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                                     'AppleWebKit/537.36 Chrome/120 Safari/537.36'})
        if resp.status_code != 200:
            return results
        for m in re.finditer(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                             resp.text, re.S):
            hit_url, title = m.group(1), re.sub(r'<[^>]+>', '', m.group(2)).strip()
            if '/ck/a' in hit_url:
                encoded = re.search(r'u=a1([A-Za-z0-9+/=]+)', hit_url)
                if encoded:
                    try:
                        decoded = _b64.b64decode(encoded.group(1)).decode('utf-8', errors='ignore')
                        if decoded.startswith(('http://', 'https://')):
                            hit_url = decoded
                    except Exception:
                        pass
            if hit_url.startswith(('http://', 'https://')):
                results.append({'url': hit_url, 'title': title[:200]})
            if len(results) >= limit:
                break
    except Exception:
        pass
    return results



_RESEARCH_INTENT_WORDS = (
    '检索', '调研', '论文', '文献', 'arXiv', 'arxiv', '精读', '综述',
    '资料', '查阅', '搜索', '研究进展', '读论文', '读文献',
)


def needs_external_retrieval(request: str) -> bool:
    """True only for explicit research / literature-retrieval intent.

    A bare "读"/"找" used to match ordinary file tasks such as
    "读取工作区根目录，列出前 5 个条目" and sent them through the full
    arXiv/GitHub literature deep-read pipeline (15+ minutes per turn).
    Keep this predicate narrow; it is covered by
    tests/test_source_retrieve_skip.py.
    """
    from partner.routing import needs_external_retrieval as _routed_needs
    return bool(_routed_needs(str(request or '')))


def _admissible_source_rows(sources: list[dict], gate_terms: set[str]) -> tuple[list[dict], list[dict]]:
    """Generic pre-execute source relevance gate.

    Uses the query/project-scope terms (Latin tokens) to reject off-topic
    retrieved rows before they reach execution/verification.  Explicit user URLs
    and rows without any title/snippet are always kept; Chinese-only gates are
    skipped (no cross-lingual false rejection).
    """

    latin_terms = {term for term in gate_terms if re.search(r"[a-z]", term) and len(term) >= 3}
    if not latin_terms:
        return list(sources), []
    kept, rejected = [], []
    for row in sources:
        if not isinstance(row, dict) or row.get("user_requested"):
            kept.append(row)
            continue
        hay = (str(row.get("title") or "") + " " + str(row.get("snippet") or "")
               + " " + str(row.get("search_title") or "")).lower()
        if not hay.strip():
            kept.append(row)
            continue
        if any(_term_in_text(term, hay) for term in latin_terms):
            kept.append(row)
        else:
            rejected.append(row)
    if not kept and rejected:
        return [], rejected
    return kept, rejected


def _looks_like_noise_token(token: str) -> bool:
    """File names, hashes, job ids and URL fragments are not search queries."""

    value = str(token or "").strip()
    if not value:
        return True
    lowered = value.lower()
    if any(marker in lowered for marker in ("/", "\\", ".json", ".csv", ".md",
                                            "http", "job_", "flow_", "artifact_",
                                            "evt_", "msg_")):
        return True
    if " " not in value and len(value) >= 8 and any(ch.isdigit() for ch in value):
        return True
    if re.fullmatch(r"[0-9a-fA-F]{8,}", value):
        return True
    return False


_TOPIC_REQUEST_STOP = {
    "the", "and", "for", "with", "from", "that", "this", "into", "about", "over",
    "2024", "2025", "2026", "2027", "paper", "papers", "review", "survey", "please",
}


def _request_topic_anchors(request: str, attachment_excerpt: str = "") -> list[str]:
    """Latin topic anchors from *current* request (and current attachment only).

    Long-term notes, old projects, previous conversations and stale action
    checkpoints must never define the retrieval topic.  For a CJK request with
    English entities (RSI / coding agent / GitHub ...), these anchors are a
    deterministic guard against stale-topic query drift.
    """

    text = " ".join(str(x or "") for x in (request, attachment_excerpt))[:6000]
    anchors: list[str] = []
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_.-]{2,}", text):
        low = token.strip(".-_").lower()
        if not low or low in _TOPIC_REQUEST_STOP or len(low) < 3:
            continue
        if low.isdigit() or low in anchors:
            continue
        anchors.append(low)
    return anchors[:12]


def _term_in_text(term: str, hay: str) -> bool:
    """Word-boundary topic matching (prevents ``rsi`` matching ``version``)."""

    t = str(term or "").strip().lower()
    h = str(hay or "").lower()
    if not t or not h:
        return False
    if re.search(r"[\u4e00-\u9fff]", t) or any(ch in t for ch in (" ", "-", "/")):
        return t in h
    return re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", h) is not None


def _fallback_request_queries(request: str) -> list[str]:
    """Deterministic query from current request when the LLM/stale output drifts."""

    anchors = _request_topic_anchors(request)
    if not anchors:
        return []
    # Keep the user's named entities; RSI/coding-agent style requests remain
    # searchable even when a model tries to substitute an older project topic.
    return [" ".join(anchors[:6])]


def _validate_request_queries(queries: list[str], request: str,
                              attachment_excerpt: str, topic_terms: list[str]) -> list[str]:
    cleaned: list[str] = []
    for row in queries:
        text = str(row or "").strip()
        if not text or not re.search(r"[A-Za-z]{3,}", text) or text in cleaned:
            continue
        cleaned.append(text[:240])
    anchors = _request_topic_anchors(request, attachment_excerpt)
    if anchors:
        valid = [q for q in cleaned if any(_term_in_text(a, q) for a in anchors)]
        if valid:
            return valid[:4]
        return _fallback_request_queries(request)[:4]
    # CJK-only current request: if the model declared topic terms, require the
    # queries to stay inside them; otherwise keep the model's queries (existing
    # behaviour for pure-Chinese research briefs).
    model_terms = [str(x).strip().lower() for x in topic_terms if str(x).strip()]
    if model_terms:
        valid = [q for q in cleaned
                 if any(_term_in_text(t, q) or t in q.lower() for t in model_terms)]
        if valid:
            return valid[:4]
        return _fallback_request_queries(request)[:4] or cleaned[:4]
    return cleaned[:4]


def _query_scope_model(adapter: Any, prompt: str) -> str:
    """Call a clean chat completion for query planning.

    Deliberately avoids ``adapter.execute_task``: on DirectAdapter that enters
    ``action_execution.execute`` whose default audit directory is the *shared*
    instance workspace, so an old completed checkpoint / conversation can be
    replayed and its old project topic returned without any model call (T3
    job_5ee0a5b424cc4b4a: ultrasound queries from instances/exec-01).  Query
    planning must be a pure, stateless model call with no notes/memory inject.
    """

    if hasattr(adapter, "chat"):
        try:
            return str(adapter.chat(prompt, purpose="source_retrieve_query") or "")
        except Exception:
            pass
    # Compatibility for small test adapters / legacy adapters without chat.
    if hasattr(adapter, "execute_task"):
        try:
            return str(adapter.execute_task(prompt) or "")
        except Exception:
            return ""
    return ""


def _queries_from_project_scope(adapter: Any, request: str,
                                attachment_excerpt: str) -> list[str]:
    """Translate the *current* CJK request into topic-constrained arXiv queries.

    Only the current user request (plus a current attachment excerpt when the
    caller passes one) may define the topic.  Old notes, memory, project scopes
    and action checkpoints are never read here; generated queries must keep a
    Latin anchor from the current request (e.g. RSI / coding agent) or fall back
    to a deterministic request-derived query.
    """

    excerpt = str(attachment_excerpt or "").strip()
    scope = str(request or "").strip()
    if not scope and not excerpt:
        return []
    if not re.search(r"[\u4e00-\u9fff]", scope + " " + excerpt):
        return []
    if not hasattr(adapter, "chat") and not hasattr(adapter, "execute_task"):
        return []
    prompt = (
        "只依据下面这条**当前用户请求**（以及当前附件摘要，若有）生成 2–4 条英文 arXiv 检索查询。"
        "不要使用长期笔记、历史项目、旧对话、旧 checkpoint 或任何未出现在当前请求中的主题；"
        "严格保留当前请求中的实体/缩写（如 RSI、coding agent、GitHub 项目名）。"
        "每条只保留学术主题词，不要年份、不要句子、不要项目名。"
        "先列出当前请求的主题词 topic_terms，再给出 queries；每条 query 必须包含至少一个 topic_terms 或当前请求实体。"
        "只输出 JSON：{\"topic_terms\":[\"...\"],\"queries\":[\"...\"]}。\n"
        "当前用户请求：" + scope[:1200] + "\n"
        "当前附件/项目书摘要：" + excerpt[:2500]
    )
    raw = _query_scope_model(adapter, prompt)
    try:
        value = json_object(raw)
    except (RuntimeError, ValueError, TypeError):
        value = {}
    queries = [str(row) for row in (value.get("queries") or [])]
    topic_terms = [str(row) for row in (value.get("topic_terms") or [])]
    return _validate_request_queries(queries, scope, excerpt, topic_terms)


def source_retrieve(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Retrieve external sources with real HTTP fetching.

    v2: arXiv abs→pdf, GitHub repo→README+source, docs→text.
    Failures are recorded explicitly; local cache never impersonates a failed URL.
    """
    import time as _time
    _t0 = _time.monotonic()
    _deep_seconds = 0.0
    adapter = getattr(ctx, "adapter", None)
    if adapter is None:
        return {"ok": False, "status": "failed", "error": "search port unavailable"}
    from partner.routing.classifier import intent_contract_of as _contract_of
    _early_contract = _contract_of(params)
    if isinstance(_early_contract, dict) and _early_contract.get("candidate_selector_for"):
        return {"ok": True, "status": "completed",
                "semantic_output": {"sources": [], "skipped": True,
                                    "reason": "candidate selector compares candidate evidence; no new retrieval"},
                "summary": "候选选择轮不重复外部检索，直接比较候选回执"}
    # (2026-10-20) v3.4.0 flow 已把 source_retrieve 串行挂在 execute 之前。
    # 非调研任务（无检索意图、无用户点名来源、无预置 queries）应快速短路，
    # 返回空结果而不是空跑一轮 LLM 查询提炼——否则每个 project_iteration
    # 任务都会多一次无意义检索。
    _short_req = str(params.get('request') or getattr(ctx, 'request', '') or '').strip()
    _short_queries = params.get('queries') or []
    if isinstance(_short_queries, str):
        _short_queries = [_short_queries]
    _short_user_sources = params.get('user_sources') or []
    _need_ext_short = needs_external_retrieval(_short_req)
    if not _need_ext_short and not _short_queries and not _short_user_sources:
        return {"ok": True, "status": "completed", "sources": [], "skipped": True,
                "summary": "本轮目标无需外部检索且无用户指定来源，source_retrieve 快速跳过",
                "semantic_output": {"sources": [], "skipped": True}}
    previous = _semantic(params, "source_plan")
    from partner.routing.classifier import intent_contract_of
    _contract = intent_contract_of(params)
    constraints = ((_contract.get('execution_constraints') or {}) if isinstance(_contract, dict) else {})
    local_value = str(constraints.get('local_learning_root') or '').strip()
    local_root = Path(local_value).expanduser() if local_value else Path('/__partner_no_local_source__')
    # Scope decision: explicit existing local evidence wins over implicit research
    # keywords.  "阅读 papers/ 目录下的论文" is a local-file task; fetching arXiv
    # instead is both slower and wrong.  External retrieval still runs when the
    # user names a URL/arXiv/GitHub or asks for 最新/网上/检索, or when no local
    # target exists.
    _request_text = str(params.get('request') or getattr(ctx, 'request', '') or '')
    _local_targets = _local_source_targets(_request_text, ctx, params)
    _external_requested = bool(_EXTERNAL_INTENT_RE.search(_request_text)
                               and not _NO_EXTERNAL_RE.search(_request_text))
    if (_local_targets and not _external_requested and not local_value
            and not (params.get('user_sources') or [])):
        _scope_path = Path(getattr(ctx, 'working_dir', '') or getattr(ctx, 'workspace', '') or Path.cwd())
        try:
            _scope_path = Path(_scope_path)
        except Exception:  # noqa: BLE001
            _scope_path = Path.cwd()
        return {"ok": True, "status": "completed",
                "semantic_output": {
                    "sources": [],
                    "local_sources": _local_targets,
                    "skipped": True,
                    "skipped_reason": "explicit local sources named; external retrieval not requested",
                    "synthesis": build_claims_table([]),
                },
                "evidence_refs": [row["resolved"] for row in _local_targets],
                "summary": ("按请求只使用本地来源：" +
                            "、".join(f"{row['path']}（{row['count']} 项）" for row in _local_targets[:4]) +
                            "；未发起外部检索")}
    queries = previous.get("queries") or params.get("queries") or []
    if isinstance(queries, str):
        queries = [queries]
    query_texts = [str(row.get('text') or row.get('query') or '') if isinstance(row, dict)
                   else str(row) for row in queries]
    query_texts = [row for row in query_texts if row.strip()]
    # (2026-10-25) 年份词剥离：source_plan 的 LLM 查询也常把年份拼进查询词
    # （"agent long-term memory externalization 2025"），arXiv all: 全文检索
    # 命中年份词极少 → 整组零命中。年份一律从查询中剥离，只保留主题词；
    # 年份约束由结果侧软过滤承担（见下方 year_filter）。
    query_texts = [re.sub(r'(20\d{2})', ' ', q) for q in query_texts]
    query_texts = [re.sub(r'\s+', ' ', q).strip() for q in query_texts]
    query_texts = [q for q in query_texts if q]
    # Fallback: research/explain flows carry no source_plan node, but the user
    # request itself is a legitimate retrieval intent ("调研/查/看看…文献").
    # Deriving queries from the request turns an empty research pass into real
    # external fetching instead of the "no sources, no queries" skip.
    if not query_texts and not params.get('user_sources'):
        request = str(params.get('request') or getattr(ctx, 'request', '') or '').strip()
        attachment_excerpt = str((_contract.get('attachment_excerpt') or '')
                                 if isinstance(_contract, dict) else '')
        if not attachment_excerpt and "附件内容摘要" in request:
            attachment_excerpt = request.split("附件内容摘要", 1)[-1][:3000]
        if request:
            query_texts = _queries_from_project_scope(adapter, request, attachment_excerpt)
        if not query_texts and request:
            # (2026-10-20) 不再用 LLM 提炼查询（_refine_search_queries 走云端 qwen，
            # 本月配额已耗尽 → HTTP 429 → 检索节点 900s 超时 failed → execute
            # 无输入源被守卫拦 → 整轮无实质执行）。arXiv 检索按相关性排序，
            # 原始请求本身就是合法关键词来源：直接截取 1200 字符做查询。
            # (2026-10-25 st76 实证) 整段中文请求（"调研 XX 2025 年的 3 篇代表
            # 性论文，逐篇总结…"）直接做 arXiv 全文查询命中率极低，返回低相关
            # 旧来源（磁性/能耗/综述，与 st74/st75 相同的旧 4 篇）。改为提取
            # 英文主题短语（arXiv 索引对英文查询最有效）；无英文时退回收录
            # 裁剪请求。
            en_phrases = re.findall(r'[A-Za-z][A-Za-z0-9\-\.]{2,}(?:\s+[A-Za-z][A-Za-z0-9\-\.]{2,}){0,4}', request)
            en_phrases = [p for p in en_phrases if re.search(r'[a-zA-Z]{4}', p)]
            # Never use file paths/artifact names/job ids/hashes as search queries.
            en_phrases = [p for p in en_phrases if not _looks_like_noise_token(p)]
            if en_phrases:
                query_texts = [max(en_phrases, key=len)]
            else:
                query_texts = _queries_from_project_scope(adapter, request, attachment_excerpt)
            if not query_texts:
                query_texts = [request[:1200]]
    if query_texts and len(query_texts) < 6 and not params.get('user_sources'):
        # Deterministic fan-out: add risk/audit/benchmark angles so a single
        # narrow query cannot starve the synthesis table of independent sources.
        query_texts = expand_queries(
            str(params.get('request') or getattr(ctx, 'request', '') or ''),
            query_texts, max_queries=8)
    sources: list[dict[str, str]] = []
    # user_sources: URLs the user explicitly asked us to read, injected into
    # run_context by the intake router.  They are mandatory work, so they are
    # fetched even when no source_plan / download_plan exists.
    user_sources = params.get('user_sources') or []
    user_local_files: list[Path] = []
    user_local_dirs: list[Path] = []
    if isinstance(user_sources, (str, list, tuple)):
        rows_iter = [user_sources] if isinstance(user_sources, str) else list(user_sources)
        for row in rows_iter:
            value = (row.get('url') or row.get('target') or '') if isinstance(row, dict) else str(row)
            value = str(value).strip()
            if value.startswith(('https://', 'http://')) and '*' not in value:
                sources.append({'url': value,
                                'source_kind': _classify_source_kind(value),
                                'user_requested': True})
            elif value.startswith('/') and '*' not in value:
                candidate = Path(value).expanduser()
                if candidate.is_file():
                    user_local_files.append(candidate)
                elif candidate.is_dir():
                    user_local_dirs.append(candidate)
    # (2026-10-17) 用户点名的 arXiv 论文必须作为必读来源。消息里常写
    # "arXiv 2303.11366" 这类文本（intake 的 user_sources 只提取完整 URL，
    # 提取不到文本式 arXiv id），导致模型自由选择其它弱相关文献。这里
    # 从请求原文里正则解析 arXiv id / arxiv.org 链接，追加为 user_requested
    # 必读来源，只允许追加、不允许被模型替换。
    _request_text = str(params.get('request') or '') or ''
    if isinstance(_contract, dict):
        _request_text = _request_text or str(_contract.get('original_request') or '')
    _request_text = str(_request_text or getattr(ctx, 'request', '') or '')
    _existing_urls = {row.get('url') for row in sources}
    for _m in re.finditer(r'arxiv\s*[:#]?\s*(\d{4}\.\d{4,5})', _request_text, re.IGNORECASE):
        _url = f'https://arxiv.org/abs/{_m.group(1)}'
        if _url not in _existing_urls:
            sources.append({'url': _url, 'source_kind': 'paper', 'user_requested': True})
            _existing_urls.add(_url)
    for _m in re.finditer(r'arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})', _request_text):
        _url = f'https://arxiv.org/abs/{_m.group(1)}'
        if _url not in _existing_urls:
            sources.append({'url': _url, 'source_kind': 'paper', 'user_requested': True})
            _existing_urls.add(_url)
    proposed = list(previous.get('primary_sources') or params.get('sources') or [])
    download_plan = previous.get('download_plan') or []
    if isinstance(download_plan, dict):
        download_plan = download_plan.get('steps') or []
    proposed.extend(download_plan)
    local_proposed: list[Path] = []
    for raw in params.get('evidence_refs') or []:
        path = Path(str(raw)).expanduser()
        if path.is_file() and '*' not in str(path):
            local_proposed.append(path)
    for row in proposed:
        value = (row.get('url') or row.get('target') or '') if isinstance(row,dict) else str(row)
        value = str(value).strip()
        if value.startswith(('https://','http://')) and '*' not in value:
            sources.append({'url': value, 'source_kind': _classify_source_kind(value)})
        elif value.startswith('/') and '*' not in value:
            candidate = Path(value).expanduser()
            if candidate.is_file():
                local_proposed.append(candidate)
    local_proposed = list(dict.fromkeys(path.resolve() for path in local_proposed))
    local_proposed.extend(Path(p).resolve() for p in user_local_files)
    local_proposed = list(dict.fromkeys(local_proposed))
    # arXiv API: key-less, stable literature search — the right backend for
    # "调研/查文献" research passes.  DuckDuckGo Instant Answer (below) returns
    # almost nothing for technical queries, which made research_explain fetch
    # zero sources.  arXiv fills that gap deterministically.
    # (2026-12-09) arXiv 检索改成"有主题就补论文"：此前仅在没有其他来源时才查，
    # 于是 GitHub README 一命中，整轮就再无论文证据。同时加相关性词过滤与耗时统计。
    _req_text = (str(params.get('request') or '') + ' '
                 + str(_contract.get('original_request') or '') + ' '
                 + str(_contract.get('attachment_excerpt') or ''))
    _topic_terms_set = _topic_terms(_req_text)
    _wants_papers = bool(re.search(
        r'论文|文献|paper|arxiv|综述|survey|recursive self-improvement',
        _req_text, re.IGNORECASE))
    _arxiv_stats = {'queries': 0, 'rows': 0, 'kept': 0, 'relevance_filtered': 0,
                    'forced_paper_search': False, 'seconds': 0.0, 'throttled': False, 'arxiv_kept': 0,
                    'openalex_queries': 0, 'openalex_rows': 0, 'openalex_kept': 0,
                    'openalex_relevance_filtered': 0, 'openalex_seconds': 0.0,
                    'openalex_used': False}
    # Optional generic web search provider. It is strictly opt-in: configuration
    # alone is not enough unless the request explicitly asks for current/web
    # material (or the flow sets web_search/use_web_search). Provider failures
    # are isolated and recorded in the existing retrieval receipt structure.
    _web_requested = bool(params.get('web_search') or params.get('use_web_search') or
                         re.search(r'(?i)(最新|网页|web|互联网|在线资料|网上资料)', _request_text))
    web_receipts: list[ProviderReceipt] = []
    _web_stats = {'web_queries': 0, 'web_rows': 0, 'web_kept': 0,
                  'web_seconds': 0.0, 'web_errors': []}
    if not local_value and _web_requested and query_texts:
        _web_started = _time.monotonic()
        try:
            _web_provider = configured_web_provider()
            if _web_provider is not None and _web_provider.ready():
                for _web_query in query_texts[:4]:
                    _web_stats['web_queries'] += 1
                    try:
                        _hits = _web_provider.search(str(_web_query), limit=5)
                    except Exception as _exc:  # noqa: BLE001 - provider isolation
                        _web_stats['web_errors'].append(str(_exc)[:240])
                        continue
                    _web_stats['web_rows'] += len(_hits)
                    for _hit in _hits:
                        _url = str(getattr(_hit, 'url', '') or '')
                        _title = str(getattr(_hit, 'title', '') or '')
                        _snippet = str(getattr(_hit, 'snippet', '') or '')
                        if _topic_terms_set:
                            _haystack = (_title + ' ' + _snippet).lower()
                            if not any(str(term).lower() in _haystack for term in _topic_terms_set if str(term).strip()):
                                continue
                        if not _url.startswith(('https://', 'http://')):
                            continue
                        sources.append({'url': _url,
                                        'title': str(getattr(_hit, 'title', '') or ''),
                                        'query': str(_web_query),
                                        'snippet': str(getattr(_hit, 'snippet', '') or ''),
                                        'provider': str(getattr(_hit, 'provider', '') or 'web'),
                                        'score': float(getattr(_hit, 'score', 0.0) or 0.0),
                                        'untrusted': True,
                                        'source_kind': _classify_source_kind(_url)})
                        _web_stats['web_kept'] += 1
            elif _web_requested:
                _web_stats['web_errors'].append('web provider unavailable or not configured')
        except Exception as _exc:  # noqa: BLE001 - config/provider isolation
            _web_stats['web_errors'].append(str(_exc)[:240])
        _web_stats['web_seconds'] = round(_time.monotonic() - _web_started, 2)
        _arxiv_stats.update(_web_stats)
        _web_stats['web_kept'] = len({str(row.get('url') or '') for row in sources
                                      if row.get('provider') == 'web' and row.get('url')})
        if not any(r.provider == 'web' for r in web_receipts):
            web_receipts.append(receipt_from_stats('web', _web_stats))
    if not local_value and query_texts and (not sources or _wants_papers):
        _arxiv_stats['forced_paper_search'] = bool(sources)
        _arxiv_started = _time.monotonic()
        # (2026-10-25) 检索质量修复：
        # ① 年份是结果侧过滤条件，不是查询词——"…2025 年论文" 拼进 all: 全文
        #    查询会因全文命中 "2025" 太少而整组零命中；先从请求原文提取年份
        #    约束，查询只保留主题词，结果按年份过滤。
        # ② 零命中自动重试：去掉年份/引号/长词的简化词再查一次。
        # ③ 每查询取前 3（原为 top-1，任务要 2-3 篇）；总量封顶 6 篇。
        _req_all = str(params.get('request') or '') + ' ' + str(_contract.get('original_request') or '')
        _years = sorted({int(y) for y in re.findall(r'(20\d{2})', _req_all) if 2018 <= int(y) <= 2030}, reverse=True)
        year_filter = _years[:2] if _years else []
        seen_urls = {row.get('url') for row in sources}
        collected = []
        # arXiv rate-limits bursts: space the queries and stop early once it is clear
        # the API is throttling (each miss already logged with a bounded backoff).
        for _query_index, query in enumerate(query_texts[:3]):
            if _query_index:
                _time.sleep(4)
            _arxiv_stats['queries'] += 1
            rows = _arxiv_search(query, max_results=10)
            _arxiv_stats['rows'] += len(rows)
            if not rows and _query_index >= 1 and _arxiv_stats['rows'] == 0:
                _arxiv_stats['stopped_after_throttle'] = True
                break
            if not rows and re.search(r'20\d{2}|[\u4e00-\u9fff]{6,}|[A-Za-z]{2,}[A-Za-z0-9_.-]{15,}', query):
                simplified = re.sub(r'(20\d{2}|["\u201c\u201d\'()]|[A-Za-z]{2,}[A-Za-z0-9_.-]{15,})', ' ', query)
                simplified = re.sub(r'\s+', ' ', simplified).strip()
                if simplified and simplified != query:
                    rows = _arxiv_search(simplified, max_results=10)
            if rows and _topic_terms_set:
                _relevant = [row for row in rows if _paper_relevant(row, _topic_terms_set)]
                _arxiv_stats['relevance_filtered'] += len(rows) - len(_relevant)
                rows = _relevant
            collected.extend(row for row in rows[:5] if str(row.get('url') or '').startswith(('https://', 'http://')))
        _arxiv_stats['throttled'] = _arxiv_throttle_active()
        _arxiv_stats['arxiv_kept'] = len(collected)
        if not collected and _wants_papers and query_texts:
            # (2026-12-09) arXiv 429/零命中时用 OpenAlex（无 key）兜底取论文：
            # 此前限流会让 deep 调研直接 abstain（实机 conv_8b97a13045e8）。
            _openalex_rows_found, _openalex_stats = _openalex_fallback_rows(
                query_texts, _topic_terms_set)
            _arxiv_stats.update(_openalex_stats)
            collected.extend(_openalex_rows_found)
        if not collected and _wants_papers and query_texts:
            _crossref_rows, _crossref_stats = _crossref_fallback_rows(
                query_texts, _topic_terms_set, workspace=str(getattr(ctx, 'workspace', '') or ''))
            _arxiv_stats.update(_crossref_stats)
            collected.extend(_crossref_rows)
        elif collected and len(collected) < 3 and _wants_papers and query_texts:
            # Complement a thin result set rather than presenting 1-2 papers as
            # a systematic review.
            _crossref_rows, _crossref_stats = _crossref_fallback_rows(
                query_texts[:1], _topic_terms_set, max_queries=1,
                workspace=str(getattr(ctx, 'workspace', '') or ''))
            _arxiv_stats.update(_crossref_stats)
            _collected_urls = {str(row.get("url") or "") for row in collected}
            collected.extend(row for row in _crossref_rows
                             if str(row.get("url") or "") not in _collected_urls)
        # 年份是"优先匹配"而非硬过滤：该主题最新成果常晚于请求年份（如 2025
        # 要求、2026 才有综述）。先选匹配年份的，不足 3 篇再用最近的补足。
        matched, fallback = [], []
        for row in collected:
            py = row.get('published_year')
            if year_filter and py is not None and py in year_filter:
                matched.append(row)
            else:
                fallback.append(row)
        if len(matched) < 3:
            matched.extend(fallback)
        for row in matched:
            url = str(row.get('url') or '')
            if url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append({'url': url, 'title': str(row.get('title') or ''),
                            'query': str(query_texts[0] if query_texts else ''), 'snippet': str(row.get('snippet') or ''),
                            'published': str(row.get('published') or ''),
                            'published_year': row.get('published_year'), 'source_kind': 'paper'})
            _arxiv_stats['kept'] += 1
            _max_papers = 3 if _arxiv_stats['forced_paper_search'] else 6
            if len([s for s in sources if s.get('source_kind') == 'paper']) >= _max_papers:
                break
        _arxiv_stats['seconds'] = round(_time.monotonic() - _arxiv_started, 2)
    if not local_value and not sources and hasattr(adapter, "search_web"):
        for query in query_texts[:4]:
            for row in adapter.search_web(str(query))[:5]:
                if str(getattr(row,'url','')).startswith(('https://','http://')):
                    sources.append({'url':str(row.url),'title':str(row.title),'query':str(query),
                                    'source_kind': _classify_source_kind(str(row.url))})
    # execute_task 兜底仅适用于具备真实联网检索能力的 agent 适配器
    # （如 Hermes/云端）；本地 ollama 无联网，走此路径只会幻觉编造 URL，
    # 混入 sources 会污染调研。OllamaLiteAdapter 声明 can_live_search=False。
    if (not local_value and not sources and hasattr(adapter, "execute_task")
            and query_texts and getattr(adapter, "can_live_search", True)):
        prompt = (
            "使用真实联网检索能力执行以下查询，优先论文原文、官方文档和源码仓库。"
            "不要凭模型记忆补 URL。只输出 JSON：{\"sources\":[{\"query\":\"\","
            "\"title\":\"\",\"url\":\"https://...\",\"snippet\":\"\"}]}。\n查询="
            + json.dumps(query_texts[:4], ensure_ascii=False)
            + "\n工作目录：" + str(getattr(ctx, "working_dir", "") or str(ctx.workspace)+"/state/event_runtime/source_search") + "/" + str(params.get("flow_id") or "standalone")
        )
        try:
            value = json_object(str(adapter.execute_task(prompt) or ""))
            for row in value.get("sources") or []:
                if isinstance(row, dict) and str(row.get("url") or "").startswith(("https://", "http://")):
                    url = str(row.get("url") or "")
                    sources.append({key: str(row.get(key) or "") for key in ("query", "title", "url", "snippet")}
                                   | {'source_kind': _classify_source_kind(url)})
        except (RuntimeError, ValueError, TypeError):
            pass
    if not local_value and not sources and hasattr(adapter, "search_web"):
        for query in query_texts[:4]:
            for row in adapter.search_web(str(query))[:5]:
                if str(getattr(row, "url", "")).startswith(("https://", "http://")):
                    url = str(row.url)
                    sources.append({"query": str(query), "title": str(row.title),
                                    "url": url, "snippet": str(row.snippet),
                                    'source_kind': _classify_source_kind(url)})
    # Generic pre-execute relevance gate: off-topic rows must not reach
    # execute/verify (a correct candidate set cannot rescue bad source evidence).
    # Relevance is defined by the *current request* (and current attachment),
    # never by query terms: a drifted query must not widen the source gate.
    _gate_terms = set(_topic_terms_set)
    for _word in re.findall(r"[A-Za-z][A-Za-z0-9._-]{2,}",
                            str(_contract.get("attachment_excerpt") or "")):
        _gate_terms.add(_word.lower())
    _kept_sources, _rejected_sources = _admissible_source_rows(sources, _gate_terms)
    if _rejected_sources:
        _arxiv_stats['off_topic_filtered'] = len(_rejected_sources)
        sources = _kept_sources
        if not sources:
            return {"ok": True, "status": "completed",
                    "semantic_output": {"sources": [], "rejected_sources": _rejected_sources[:8],
                                        "admissibility": "FAIL",
                                        "reason": "all retrieved sources are off-topic for the project scope"},
                    "evidence_refs": [],
                    "summary": ("检索到的来源与项目/查询主题不匹配，已拒绝交给执行；"
                                "请检查项目书范围或换检索式")}
    from partner.runtime.source_evidence import fetch
    import hashlib
    # Explicit user URLs take priority over duplicates from plans.
    unique = {}
    for row in sources:
        unique.setdefault(row['url'], row)
    if not unique and not local_value and not local_proposed and not query_texts and not user_local_dirs:
        return {"ok": True, "status": "completed",
                "semantic_output": {"sources": [], "empty": True,
                                    "reason": "no user sources, no queries, no local root"},
                "evidence_refs": [],
                "summary": "无用户指定来源或检索意图，跳过外部抓取"}
    work = Path(getattr(ctx,'working_dir', '') or Path(ctx.workspace)/'state/event_runtime/work'/str(getattr(ctx,'job_id','learning')))
    directory = work / 'sources' / str(params.get('flow_id') or 'standalone')
    downloaded, failures = [], []
    # Local project folders the user asked us to read ("看一看 /mnt/.../tom"):
    # expand README + file tree + key source files into receipts so the
    # research pass reasons about the actual project instead of reporting
    # "unreadable / no permission" for a path that exists.
    for proj in user_local_dirs:
        try:
            receipts = _expand_local_project(proj, directory)
            downloaded.extend(receipts)
        except Exception as exc:
            failures.append({'url': str(proj),
                             'error': f'local project expand failed: {str(exc)[:180]}',
                             'source_kind': 'local_path'})
    if local_proposed and not local_value:
        # Context evidence files (e.g. handoff.json, input_consumption.json) are
        # provenance references, not a declared learning root.  Elevating them to
        # local_root='/' used to set declared_local_mode and silently skip every
        # external URL planned by source_plan, breaking active-learning runs that
        # must fetch real sources.  Keep them only as hints for the
        # explicit-local-root path; without an explicit local_learning_root the
        # external download plan always runs.
        constraints = {**constraints, 'local_learning_files': [str(p) for p in local_proposed]}
    if local_value and local_root.is_dir():
        preferred: list[Path] = []
        declared = constraints.get('local_learning_files') or []
        if isinstance(declared, str):
            declared = [declared]
        for raw in declared:
            candidate = Path(str(raw)).expanduser().resolve()
            try:
                candidate.relative_to(local_root.resolve())
            except ValueError:
                continue
            preferred.append(candidate)
        catalog_path = Path(ctx.workspace) / 'share/mind/external/catalog.json'
        if not preferred and catalog_path.is_file():
            try:
                catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
                catalog_root = Path(str(catalog.get('external_root') or '')).resolve()
                if catalog_root == local_root.resolve():
                    preferred.extend(Path(str(row.get('path') or '')) for row in
                                     (catalog.get('sources') or [])[:6]
                                     if isinstance(row, dict) and row.get('exists'))
            except (OSError, ValueError, TypeError):
                pass
        if not preferred:
            preferred = [local_root / name for name in
                         ('manifest.json', 'README.md', 'run_arm.py')]
        for source in preferred:
            if not source.is_file() or source.stat().st_size > 2_000_000:
                continue
            body = source.read_bytes()
            text = body.decode('utf-8', errors='replace')
            if len(text.strip()) < 100:
                continue
            target = directory / ('local_' + hashlib.sha256(str(source).encode()).hexdigest()[:16])
            target.mkdir(parents=True, exist_ok=True)
            raw_path, text_path = target / 'source.bin', target / 'source.txt'
            raw_path.write_bytes(body); text_path.write_text(text, encoding='utf-8')
            receipt = {
                'url': 'file-evidence://' + source.name,
                'final_url': str(source.resolve()), 'content_type': 'text/plain',
                'bytes': len(body), 'raw_path': str(raw_path), 'text_path': str(text_path),
                'sha256': hashlib.sha256(body).hexdigest(),
                'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                'text_chars': len(text), 'source_kind': 'declared_local_evidence',
            }
            from partner.runtime.action_execution import write_json
            write_json(target / 'receipt.json', receipt)
            downloaded.append(receipt)
    # A declared local learning root is a user-frozen source: when it yields
    # files, consume them directly and do not run network fetches for the
    # default download plan.  The "no local substitution" rule below applies
    # only to the un-declared fallback path.
    declared_local_mode = bool(local_value and local_root.is_dir() and downloaded)
    # Fetch external URLs with real HTTP; expand arXiv/GitHub as needed.
    # Never fall back to local cache when an external URL was planned but failed.
    # (2026-10-15) Cap total downloads: 10 serial URL fetches (each arXiv PDF
    # expand + pdftotext can take 1-3 min) blew the 900s event timeout on
    # research/explain passes.  4 URLs keeps 2-3 real sources while bounded.
    web_fetch_receipt = ProviderReceipt('web_fetch', status='empty')
    for row in ([] if declared_local_mode else list(unique.values())[:4]):
        url = row['url']
        kind = row.get('source_kind') or _classify_source_kind(url)
        if row.get('user_requested') or row.get('untrusted') or row.get('controlled_web'):
            # Never retry a denied URL via legacy HTTP, browser or snippet fallback.
            if not web_fetch_receipt.rows:
                web_receipts.append(web_fetch_receipt)
            web_fetch_receipt.rows += 1
            started = _time.monotonic()
            try:
                downloaded.append(fetch_web_source(row, directory, str(ctx.workspace)))
                web_fetch_receipt.kept += 1
                if not web_fetch_receipt.error:
                    web_fetch_receipt.status = 'ready'
            except Exception as exc:
                web_fetch_receipt.status, web_fetch_receipt.error = 'error', type(exc).__name__
                failures.append({'source_kind': kind, 'provider': 'web_fetch', 'error': type(exc).__name__,
                                 'url_sha256': hashlib.sha256(url.encode()).hexdigest()})
            finally:
                web_fetch_receipt.seconds += _time.monotonic() - started
            continue
        # arXiv: expand abs→pdf
        if kind == 'paper' and 'arxiv.org/abs/' in url:
            url = _expand_arxiv_url(url)
        # GitHub: expand repo→README+source files
        if kind == 'code' and 'github.com' in url:
            gh_receipts = _expand_github_url(url, directory)
            if gh_receipts:
                downloaded.extend(gh_receipts)
                continue
            else:
                failures.append({'url': row['url'], 'error': 'GitHub expansion failed (no README or source files fetched)',
                                 'source_kind': kind})
                continue
        # Login-state browser channel (2026-10-10) for login-walled social
        # platforms (xiaohongshu / bilibili).  xiaohongshu URLs go through the
        # Windows-side fetcher (win_fetch.py: system Edge + logged-in profile +
        # Windows network stack) because xiaohongshu blocks WSL's egress IP and
        # headless automation.  WSL playwright is only the fallback.  Writes the
        # same receipt schema (source.bin/source.txt/sha256) so source_read
        # works unchanged.  Without a configured profile it fails honestly.
        if any(d in url for d in ('xiaohongshu.com', 'xhslink.com', 'bilibili.com', 'b23.tv')):
            if 'xiaohongshu.com' in url or 'xhslink.com' in url:
                win = _win_browser_fetch(url)
                status = str(win.get('status') or '')
                text = str(win.get('text') or '')
                title = str(win.get('title') or '')
                has_meta = bool(title) or len(text.strip()) >= 40
                if status in ('text_available', 'metadata_only') and has_meta:
                    import hashlib as _hl
                    folder = directory / _hl.sha256(url.encode()).hexdigest()[:20]
                    folder.mkdir(parents=True, exist_ok=True)
                    body = text.encode('utf-8')
                    raw_path, txt_path = folder / 'source.bin', folder / 'source.txt'
                    raw_path.write_bytes(body)
                    txt_path.write_text(text, encoding='utf-8')
                    from partner.runtime.action_execution import write_json
                    media = [str(m) for m in (win.get('media_urls') or [])
                             if str(m).startswith(('http://', 'https://', 'data:image'))][:40]
                    receipt = {'url': url, 'final_url': url,
                               'content_type': 'text/html(win-browser)',
                               'bytes': len(body), 'raw_path': str(raw_path),
                               'text_path': str(txt_path),
                               'sha256': _hl.sha256(body).hexdigest(),
                               'text_sha256': _hl.sha256(body).hexdigest(),
                               'text_chars': len(text), 'source_kind': kind,
                               'browser_channel': True,
                               'title': title,
                               'media_urls': media,
                               'screenshot': str(win.get('screenshot_path') or '')}
                    if len(text.strip()) < 100:
                        receipt['xhs_body_missing'] = True
                    write_json(folder / 'receipt.json', receipt)
                    # Body too short (tags/comments only, e.g. long-image
                    # notes): still try the open-web mirror for the full text.
                    # On success the mirror receipt (full body) is the primary
                    # evidence; the metadata receipt stays as provenance.
                    if len(text.strip()) < 200:
                        fb_receipt, fb_meta = _xhs_search_fallback(ctx, url, query_texts, directory)
                        if fb_receipt is not None:
                            downloaded.append(fb_receipt)
                            continue
                        receipt['xhs_fallback'] = {'query': str(fb_meta.get('searched') or '')[:200],
                                                   'attempted': fb_meta.get('attempted', 0)}
                    downloaded.append(receipt)
                    continue
                # Body missing / login-walled: search the open web for a mirror
                # carrying the full text (InfoQ/知乎/CSDN …) and fetch it with
                # the plain HTTP reader, so read still receives real content.
                fb_receipt, fb_meta = _xhs_search_fallback(ctx, url, query_texts, directory)
                if fb_receipt is not None:
                    downloaded.append(fb_receipt)
                    continue
                # No usable mirror: keep whatever metadata the browser got
                # (title/tags/comment snippet) as a metadata receipt so read can
                # still answer honestly about the note instead of dropping it.
                if status in ('text_available', 'metadata_only') and (title or len(text.strip()) >= 10):
                    import hashlib as _hl
                    folder = directory / _hl.sha256(url.encode()).hexdigest()[:20]
                    folder.mkdir(parents=True, exist_ok=True)
                    body = text.encode('utf-8')
                    raw_path, txt_path = folder / 'source.bin', folder / 'source.txt'
                    raw_path.write_bytes(body)
                    txt_path.write_text(text, encoding='utf-8')
                    from partner.runtime.action_execution import write_json
                    media = [str(m) for m in (win.get('media_urls') or [])
                             if str(m).startswith(('http://', 'https://', 'data:image'))][:40]
                    receipt = {'url': url, 'final_url': url,
                               'content_type': 'text/html(win-browser)',
                               'bytes': len(body), 'raw_path': str(raw_path),
                               'text_path': str(txt_path),
                               'sha256': _hl.sha256(body).hexdigest(),
                               'text_sha256': _hl.sha256(body).hexdigest(),
                               'text_chars': len(text), 'source_kind': kind,
                               'browser_channel': True,
                               'title': title,
                               'media_urls': media,
                               'xhs_body_missing': True,
                               'xhs_fallback': {'query': str(fb_meta.get('searched') or '')[:200],
                                                'attempted': fb_meta.get('attempted', 0)},
                               'screenshot': str(win.get('screenshot_path') or '')}
                    write_json(folder / 'receipt.json', receipt)
                    downloaded.append(receipt)
                    continue
                if status != 'fetch_failed':
                    failures.append({'url': url,
                                     'error': f'win browser channel: {status} {win.get("reason") or ""}; 标题搜索无可用转载全文'.strip()[:240],
                                     'source_kind': kind})
                    continue
                # fall through to WSL fallback below
            try:
                from partner.knowledge.content_tools import fetch_login_browser_full
                res = fetch_login_browser_full(url)
                status = str(res.get('status') or '')
                text = str(res.get('full_text') or '')
                if status in ('text_available', 'metadata_only') and len(text.strip()) >= 100:
                    import hashlib as _hl
                    folder = directory / _hl.sha256(url.encode()).hexdigest()[:20]
                    folder.mkdir(parents=True, exist_ok=True)
                    body = text.encode('utf-8')
                    raw_path, txt_path = folder / 'source.bin', folder / 'source.txt'
                    raw_path.write_bytes(body)
                    txt_path.write_text(text, encoding='utf-8')
                    from partner.runtime.action_execution import write_json
                    receipt = {'url': url, 'final_url': url,
                               'content_type': 'text/html(browser)',
                               'bytes': len(body), 'raw_path': str(raw_path),
                               'text_path': str(txt_path),
                               'sha256': _hl.sha256(body).hexdigest(),
                               'text_sha256': _hl.sha256(body).hexdigest(),
                               'text_chars': len(text), 'source_kind': kind,
                               'browser_channel': True,
                               'title': str(res.get('title') or ''),
                               'media_urls': res.get('media_urls') or [],
                               'screenshot': str(res.get('screenshot_path') or '')}
                    write_json(folder / 'receipt.json', receipt)
                    downloaded.append(receipt)
                    continue
                else:
                    failures.append({'url': url,
                                     'error': f'browser channel: {status} {res.get("reason") or ""}'.strip()[:240],
                                     'source_kind': kind})
                    continue
            except Exception as exc:
                failures.append({'url': url, 'error': f'browser channel failed: {str(exc)[:240]}',
                                 'source_kind': kind})
                continue
        # Generic HTTP fetch (with retry for transient timeouts, e.g. arXiv)
        receipt, last_err = None, ''
        for attempt in range(3):
            try:
                receipt = fetch(url, directory)
                break
            except Exception as exc:
                last_err = str(exc)[:240]
                import time as _t
                _t.sleep(2 * (attempt + 1))
        if receipt is not None:
            receipt['source_kind'] = kind
            downloaded.append(receipt)
        else:
            # Keep real provider metadata/abstracts usable when the landing page
            # is unreachable.  This is explicitly marked metadata_only so execute
            # cannot present it as full-text evidence, but it is still far more
            # useful than letting the turn synthesize simulated candidates.
            snippet = str(row.get('snippet') or '').strip()
            if len(snippet) >= 80:
                try:
                    import hashlib as _hl
                    folder = directory / _hl.sha256(url.encode()).hexdigest()[:20]
                    folder.mkdir(parents=True, exist_ok=True)
                    text = (f"# {row.get('title') or url}\nURL: {url}\n"
                            f"Provider: {row.get('provider') or 'metadata'}\n\n{snippet}")
                    body = text.encode('utf-8')
                    raw_path, txt_path = folder / 'source.bin', folder / 'source.txt'
                    raw_path.write_bytes(body)
                    txt_path.write_text(text, encoding='utf-8')
                    from partner.runtime.action_execution import write_json
                    receipt = {'url': url, 'final_url': url,
                               'content_type': 'application/x-research-metadata',
                               'bytes': len(body), 'raw_path': str(raw_path),
                               'text_path': str(txt_path),
                               'sha256': _hl.sha256(body).hexdigest(),
                               'text_sha256': _hl.sha256(body).hexdigest(),
                               'text_chars': len(text), 'source_kind': kind,
                               'metadata_only': True,
                               'title': str(row.get('title') or '')}
                    write_json(folder / 'receipt.json', receipt)
                    downloaded.append(receipt)
                    failures.append({'url': url, 'error': last_err,
                                     'fallback': 'metadata_abstract', 'source_kind': kind})
                    continue
                except Exception as exc:  # noqa: BLE001
                    failures.append({'url': url, 'error': f'{last_err}; metadata fallback failed: {str(exc)[:120]}',
                                     'source_kind': kind})
                    continue
            failures.append({'url': row['url'], 'error': last_err, 'source_kind': kind})
    # v2 rule: if external URLs were planned but all failed, do NOT succeed with local-only.
    # (2026-10-26 问题84c) 检索是增强性节点：外部全部失败时降级为 completed +
    # 如实记录，不使 flow failed——execute 已成功的轮次不能被检索失败连坐，
    # 否则最终 PDF 收尾不触发。仍保留"不以本地缓存冒充外部来源"的语义。
    external_planned = any(r.get('source_kind') in ('paper', 'code', 'doc') for r in unique.values())
    external_fetched = any(r.get('source_kind') in ('paper', 'code', 'doc') for r in downloaded)
    if not declared_local_mode and external_planned and not external_fetched and failures:
        return {"ok": True, "status": "completed",
                "summary": f"外部来源全部失败（{len(failures)} 条），本轮检索增强跳过；未以本地缓存冒充",
                "semantic_output": {"sources": downloaded, "retrieval_failures": failures,
                                    "external_planned": len(unique), "external_fetched": 0,
                                    "provider_receipts": [r.as_dict() for r in web_receipts],
                                    "retrieval_skipped": True},
                "evidence_refs": []}
    # (2026-11-05) 全文精读：下载源通常只被 read_verified 截取前 16000 字符，
    # execute 单次硬读全文又易触发模型终端超时。这里对长来源做分段精读（map-reduce），
    # 笔记写入 deep_read.json 并附着到每份 source，供后续读取/执行引用。
    deep_read = {}
    if downloaded:
        try:
            from partner.events.research.local_learning import _deep_read_full_text
            _dr_started = _time.monotonic()
            _stub = [{'path': str(r.get('text_path') or ''),
                      'text': 'x' * max(12000, int(r.get('text_chars') or 0))}
                     for r in downloaded
                     if not r.get('untrusted') and str(r.get('text_path') or '') and
                     (int(r.get('text_chars') or 0) >= 12000 or
                      str(r.get('text_path') or '').lower().endswith('.pdf'))]
            # (2026-12-09) A 4-source research turn spent 707s in deep read (two
            # sources x five segments, ~60s per LLM call).  Cap it by default and
            # skip it when retrieval already used the wall-clock budget.
            _dr_sources = max(1, int(os.environ.get('PARTNER_DEEP_READ_MAX_SOURCES', '1')))
            _dr_segments = max(1, int(os.environ.get('PARTNER_DEEP_READ_MAX_SEGMENTS', '2')))
            _dr_budget = float(os.environ.get('PARTNER_DEEP_READ_BUDGET_SECONDS', '180'))
            if _time.monotonic() - _t0 > _dr_budget:
                deep_read = {}
                failures.append({'url': 'deep_read',
                                 'error': f'deep_read skipped: retrieval already used {round(_time.monotonic() - _t0, 1)}s budget'})
                _arxiv_stats['deep_read_skipped'] = True
            else:
                deep_read = _deep_read_full_text(ctx, _stub, question=_short_req,
                                                 max_sources=_dr_sources,
                                                 max_segments=_dr_segments)
            _deep_seconds = round(_time.monotonic() - _dr_started, 2)
        except Exception as exc:
            deep_read = {}
            failures.append({'url': 'deep_read', 'error': 'deep_read skipped: ' + str(exc)[:160]})
        if deep_read:
            try:
                from partner.runtime.action_execution import write_json as _write_json
                _deep_path = Path(str(getattr(ctx, 'working_dir', '') or '.')) / 'deep_read.json'
                _write_json(_deep_path, {'question': _short_req, 'sources': deep_read})
                for _r in downloaded:
                    _note = deep_read.get(str(_r.get('text_path') or ''))
                    if _note:
                        _r['deep_read'] = {'full_chars': _note.get('full_chars'),
                                           'segments_read': _note.get('segments_read'),
                                           'coverage_ratio': _note.get('coverage_ratio'),
                                           'notes': _note.get('notes'),
                                           'path': str(_deep_path)}
            except Exception as exc:
                failures.append({'url': 'deep_read_write', 'error': str(exc)[:160]})


    synthesis = build_claims_table(downloaded)
    _synth_path = ''
    try:
        from partner.runtime.action_execution import write_json as _write_json2
        _synth_path = str(Path(str(getattr(ctx, 'working_dir', '') or '.')) / 'synthesis.json')
        _write_json2(Path(_synth_path), synthesis)
    except Exception:
        _synth_path = ''
    return {"ok": True, "status": "completed",
            "semantic_output": {"sources": downloaded, 'retrieval_failures':failures,
                                'synthesis': synthesis, 'synthesis_path': _synth_path,
                                'external_planned': len(unique), 'external_fetched': sum(1 for r in downloaded if r.get('source_kind') in ('paper','code','doc','search_fallback')),
                                'search_mirrors': sum(1 for r in downloaded if r.get('source_kind') == 'search_fallback'),
                                'retrieval_skipped': not bool(downloaded),
                                'arxiv': _arxiv_stats,
                                'provider_receipts': [
                                    receipt_from_stats('arxiv', {
                                        'arxiv_queries': _arxiv_stats['queries'],
                                        'arxiv_rows': _arxiv_stats['rows'],
                                        'arxiv_kept': _arxiv_stats.get('arxiv_kept', 0),
                                        'arxiv_seconds': _arxiv_stats['seconds']}).as_dict(),
                                    receipt_from_stats('openalex', _arxiv_stats).as_dict(),
                                    receipt_from_stats('crossref', _arxiv_stats).as_dict(),
                                    *[r.as_dict() for r in web_receipts],
                                    *([receipt_from_stats('semantic_scholar', {
                                        'semantic_scholar_queries': _arxiv_stats.get('external_search_queries', 0),
                                        'semantic_scholar_rows': _arxiv_stats.get('external_search_rows', 0),
                                        'semantic_scholar_kept': _arxiv_stats.get('external_search_kept', 0),
                                        'semantic_scholar_errors': _arxiv_stats.get('external_search_errors') or [],
                                        'semantic_scholar_seconds': _arxiv_stats.get('external_search_seconds', 0.0),
                                    }).as_dict()] if (_arxiv_stats.get('external_search_queries')
                                                      or _arxiv_stats.get('external_search_errors')) else []),
                                ],
                                'query_texts': query_texts[:6],
                                'timings': {'total_seconds': round(_time.monotonic() - _t0, 2),
                                            'arxiv_seconds': _arxiv_stats['seconds'],
                                            'deep_read_seconds': _deep_seconds,
                                            'downloaded': len(downloaded)},
                                'deep_read': {k: {'segments_read': v.get('segments_read'),
                                                  'coverage_ratio': v.get('coverage_ratio')}
                                               for k, v in deep_read.items()}},
            "evidence_refs": [x['text_path'] for x in downloaded],
            "summary": (f"实际下载并提取 {len(downloaded)} 份来源（{sum(1 for r in downloaded if r.get('source_kind') in ('paper','code','doc','search_fallback'))} 份外部，其中 {sum(1 for r in downloaded if r.get('source_kind') == 'search_fallback')} 份为正文镜像）；{len(failures)} 份失败"
                        + (f"；arXiv {_arxiv_stats['queries']} 次查询、保留 {_arxiv_stats.get('arxiv_kept', _arxiv_stats['kept'])} 篇、过滤 {_arxiv_stats['relevance_filtered']} 篇离题" if _arxiv_stats['queries'] else "")
                        + (f"；arXiv {'被限流(429)' if _arxiv_stats.get('throttled') else '零命中'}，OpenAlex 兜底 {_arxiv_stats['openalex_queries']} 次查询、保留 {_arxiv_stats['openalex_kept']} 篇" if _arxiv_stats.get('openalex_queries') and not _arxiv_stats.get('arxiv_kept') else "")
                        + (f"；Crossref 保留 {_arxiv_stats.get('crossref_kept', 0)} 篇"
                           if _arxiv_stats.get('crossref_queries') else "")
                        + (f"；Semantic Scholar 外部检索兜底保留 {_arxiv_stats.get('external_search_kept', 0)} 篇"
                           if _arxiv_stats.get('external_search_queries') else "")
                        + f"；耗时 {round(_time.monotonic() - _t0, 2)}s")}


def source_read(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Deep reading of downloaded sources, producing borrowable_cards.

    v2: outputs structured cards (core_idea/key_method/model_usage/transfer_points/limitations)
    instead of shallow claim/quote extraction. Reads up to 10 sources (was 3).
    Code sources are read for interface signatures / core logic / reusable patterns.
    """
    from pathlib import Path
    from partner.runtime.source_evidence import read_verified
    from partner.runtime.action_execution import write_json
    sources = _semantic(params, 'retrieve').get('sources') or []
    if not sources:
        return {"ok":False,"status":"failed","error":"no downloaded sources to read"}
    
    # v3 fix: 优先读本次 source_retrieve 下载的外部源
    # 过滤掉 file-evidence:// 本地冻结文件，除非外部源全失败
    external_sources = []
    local_fallback = []
    for src in sources:
        # receipt 契约：外部源 url=https://...，本地 evidence url=file-evidence://...
        # 判断必须用 url 字段（receipt 无 path 键）
        if isinstance(src, dict):
            src_url = str(src.get('url') or '')
        else:
            src_url = str(src)
        if src_url.startswith('file-evidence://'):
            local_fallback.append(src)
        else:
            external_sources.append(src)
    
    # 优先使用外部源；仅当外部源全失败时使用本地兜底
    if external_sources:
        sources = external_sources
    elif local_fallback:
        sources = local_fallback
        # 标记为降级
        for src in sources:
            if isinstance(src, dict):
                src['degraded'] = True
                src['source_kind'] = 'local_fallback'
    
    # v2: raise limit from 3 to 10
    sources = sources[:10]
    question = str(_semantic(params,'question').get('question') or params.get('request') or '')[:1600]
    # v3.1: 图片理解接线——正文为长图的来源（xhs_body_missing 或文本过短）下载图片，
    # 用视觉模型转写长图正文；转写文本随后并入 excerpt，使 borrowable_cards 可引用图片内容。
    image_text_by_url: dict[str, str] = {}
    image_count_by_url: dict[str, int] = {}
    for r in sources:
        if not isinstance(r, dict):
            continue
        url = str(r.get('url') or '')
        if not url:
            continue
        missing = bool(r.get('xhs_body_missing'))
        media = [str(m) for m in (r.get('media_urls') or [])
                 if str(m).startswith(('http://', 'https://', 'data:image'))]
        text_chars = int(r.get('text_chars') or 0)
        if not media or not (missing or text_chars < 200):
            continue
        try:
            image_text, n = _read_source_images(ctx, media,
                                                Path(str(r.get('text_path') or '')).parent)
        except Exception:
            image_text, n = '', 0
        if image_text:
            image_text_by_url[url] = image_text
            image_count_by_url[url] = n
    # v2: raise read limit from 6000 to 16000 chars per source
    try: excerpts = [read_verified(r,limit=16000,query=question) for r in sources]
    except (OSError,KeyError,ValueError) as exc:
        return {"ok":False,"status":"failed","error":str(exc)}
    # Merge long-image transcripts BEFORE quote_spans are built, so quotes
    # drawn from the image body validate like any other source text.
    for idx, r in enumerate(sources[:len(excerpts)]):
        url = str(r.get('url') or '') if isinstance(r, dict) else ''
        img_text = image_text_by_url.get(url)
        if img_text and idx < len(excerpts):
            excerpts[idx]['text'] = (excerpts[idx].get('text') or '') \
                + '\n\n[长图正文转写]\n' + img_text
    # Quote selection uses literal spans of the downloaded text.
    for excerpt in excerpts:
        pieces = re.split(r'(?<=[.!?])\s+', re.sub(r'\s+', ' ', excerpt['text']).strip())
        spans = []
        for piece in pieces:
            words = piece.split()
            spans.extend(' '.join(words[start:start+20]) for start in range(0, len(words), 20))
        excerpt['quote_spans'] = {f'q{i+1}': text for i, text in enumerate(spans)}
    # Include duplicated quote spans, URLs and image transcripts in the fence;
    # leave the original spans intact for deterministic validation.
    from partner.evolution.review_curiosity import wrap_untrusted

    def evidence_prompt(previous: str = '') -> str:
        payload = ('可用 source_url 白名单：' + json.dumps([r['url'] for r in excerpts], ensure_ascii=False)
                   + '\n实际原文=' + json.dumps(excerpts, ensure_ascii=False))
        if previous:
            payload += '\n上次输出=' + previous[:24000]
        return wrap_untrusted(payload, max_chars=len(payload), sanitize=False)

    # v2 prompt: deep reading → borrowable_cards
    raw,usage=call_model(ctx,purpose='learning_source_read',prompt=(
        '你是深度阅读助手。针对学习问题：'+question+'，逐来源输出结构化借鉴卡片。\n'
        '每来源至少 1 张卡片，格式：\n'
        '{"borrowable_cards":[{"source_url":"...","source_title":"来源标题（从原文或URL推断）","source_kind":"paper|code|doc",\n'
        '  "core_idea":"一句话核心思想（解决什么问题、怎么解决）",\n'
        '  "key_method":"关键方法/机制（不是引用原文，而是方法逻辑）",\n'
        '  "model_usage":"用的模型/架构/数据规模（若适用，否则 null）",\n'
        '  "transfer_points":[{"to_what":"映射到本项目哪个组件","how":"具体怎么借鉴"}],\n'
        '  "limitations":"局限与不适用处",\n'
        '  "quote_ids":["q3","q5"]\n'
        '}]}\n'
        '说明：quote_ids 必须选自该来源的 quote_spans，程序会提取对应原文校验\n'
        '- 代码来源按"接口签名/核心实现逻辑/可复用模式"读，不是全文翻译\n'
        '- 论文来源提取核心思想、方法、模型、可迁移点、局限\n'
        '- 文档来源提取关键概念、使用模式、限制\n'
        '- 整个输出不超过 4000 汉字\n'
        '- 另含 unresolved:[] 字段（无法从来源直接得出的问题）\n'
        '- borrowable_cards 的 source_url 必须从"可用 source_url 白名单"中选择，禁止编造或引用白名单之外的 URL（否则整张卡片被程序拒绝）\n'
        + evidence_prompt()))
    known={r['url']:r for r in excerpts}
    import unicodedata
    def normalized(text):
        return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC',str(text))).strip()
    value = {}
    error = ''
    attempts = []
    for attempt in range(2):
        value=json_object(raw)
        cards = value.get('borrowable_cards') or []
        if isinstance(cards, str):
            try:
                cards = json.loads(cards)
            except Exception:
                cards = []
        if not isinstance(cards, list):
            cards = []
        # LLM 输出防御：数组内混入非对象元素（截断/结构异常）时过滤，
        # 仅保留合法卡片对象；过滤后为空则走 repair 重试。
        cards = [c for c in cards if isinstance(c, dict)]
        error = '' if cards else 'no borrowable_cards produced'
        for card in cards:
            if card.get('source_url') not in known:
                error = 'card cites an undownloaded source'; break
            selected = card.get('quote_ids') or []
            if isinstance(selected, str): selected = [selected]
            spans = known[card['source_url']]['quote_spans']
            if any(key not in spans for key in selected):
                error = 'card selects an unknown quote span'; break
            if selected:
                card['quotes'] = [spans[key] for key in selected]
            quotes = card.get('quotes') or []
            if isinstance(quotes, str):
                quotes = [quotes]
            for quote in quotes:
                text=quote.get('text','') if isinstance(quote,dict) else str(quote)
                if text and normalized(text) not in normalized(known[card['source_url']]['text']):
                    error = 'card quote not present in supplied source'; break
        attempts.append({'reading':value, 'error':error})
        if not error: break
        if attempt == 0:
            raw, extra = call_model(ctx,purpose='learning_source_read_repair',prompt=(
                '修正刚才的来源阅读：'+error+'。引文必须逐字复制所给正文的连续短片段，不能翻译、补写或用省略号拼接；'
                '不能找到原句则将该结论列为 unresolved。返回 JSON borrowable_cards([...]),unresolved；quote_ids 只能选本来源 quote_spans 内存在的编号。\n'
                'borrowable_cards 的 source_url 必须从"可用 source_url 白名单"中选择，禁止编造或引用白名单之外的 URL：'
                + evidence_prompt(raw)))
            for key in ('prompt_tokens','completion_tokens','total_tokens'):
                usage[key] = usage.get(key,0) + extra.get(key,0)
    audit_path=Path(sources[0]['text_path']).parent.parent/'reading_audit.json'
    write_json(audit_path, {'attempts':attempts, 'sources':[{'url':r['url'], 'sha256':r.get('sha256')} for r in sources]})
    if error:
        return {'ok':False,'status':'failed','error':error,'token_usage':usage,'evidence_refs':[str(audit_path)]}
    path=Path(sources[0]['text_path']).parent.parent/'reading.json';write_json(path,value)
    img_note = ''
    if image_text_by_url:
        total_imgs = sum(image_count_by_url.values())
        img_note = f'；其中 {len(image_text_by_url)} 份正文为长图，已转写 {total_imgs} 张图片'
    return {'ok':True,'status':'completed','semantic_output':value,
            'files':[str(path)],'evidence_refs':[str(path)]+[r['text_path'] for r in sources],
            'summary':f'已深度阅读 {len(cards)} 张借鉴卡片（来自 {len(sources)} 份来源{img_note}）',
            'learning_delta':False,'token_usage':usage}



def claim_crosscheck(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    # D1 (FLARE, EMNLP2023): forward-looking active retrieval preflight —
    # low-confidence factual claims without bound sources trigger extra
    # retrieval queries injected as evidence into the rewrite instruction.
    from partner.evolution.flare_retrieval import preflight as flare_preflight
    flare = flare_preflight(params)
    instruction = ("逐条把主张绑定到来源片段并找相反证据，禁止跨来源混淆。字段 claims，每项含 claim,source_refs,support,contradictions,confidence；另含 unresolved。"
                   + str(flare.get("suffix") or ""))
    result = _llm(ctx, params, "learning_claim_crosscheck", instruction)
    if isinstance(result, dict):
        result["flare_retrieval"] = flare
    return result


def synthesize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    # D2 (CRITIC, ICLR2024): tool-interactive validation — numeric findings are
    # cross-checked against real artifact values; mismatches inject a revision
    # instruction into the LLM call.
    from partner.evolution.critic_tools import collect_artifact_values, tool_validate, revise_prompt
    artifact_values = collect_artifact_values(params)
    instruction = ("综合已交叉核验的外部证据，形成对项目决策有影响的新认识。字段 findings,novelty,decision_change,limitations,evidence_refs。")
    pre_claims = _pre_findings_text(params)
    mismatches = tool_validate(pre_claims, artifact_values) if pre_claims else []
    if mismatches:
        instruction += revise_prompt(pre_claims, mismatches)
    result = _llm(ctx, params, "learning_synthesize", instruction)
    if isinstance(result, dict):
        result["critic_validation"] = {"mismatches": mismatches,
                                       "checked": bool(pre_claims)}
    return result


def _pre_findings_text(params: dict[str, Any]) -> str:
    flow = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    parts: list[str] = []
    for node in flow.values():
        if not isinstance(node, dict):
            continue
        sem = node.get("semantic_output")
        if isinstance(sem, dict):
            for key in ("findings", "claims", "summary", "conclusion", "content"):
                value = sem.get(key)
                if isinstance(value, str):
                    parts.append(value)
                elif isinstance(value, list):
                    parts.extend(str(x) for x in value)
    return "；".join(parts)


def adoption_candidate(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _llm(ctx, params, "learning_adoption_candidate",
        "把新知识转成一个最小、隔离、可回滚的项目动作 Candidate。字段 event_type,parameters,hypothesis,baseline,success_criteria,rollback。"
        "【落地硬规则】parameters 必须包含会在本轮/下轮真实执行的 operation 与 target_files（指向真实文件路径），"
        "落地方式必须是产生实质产物：修改真实 corpus/源码/数据文件、写出可复用的生成器或工具脚本、产出新的可验证度量文件；"
        "禁止只构造消费回执（input_consumption/eligibility 类 JSON）充当学习落地——那会被下游验证判为未实质推进。")


def matched_verify(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    result = _llm(ctx, params, "learning_matched_verify",
        "判断外部知识 Candidate 是否已有同输入、同预算的 baseline/candidate 证据。字段 decision(promote/reject/inconclusive),baseline,candidate,matched_dimensions,reason,evidence_refs；缺少真实执行必须 inconclusive。")
    semantic = result.get("semantic_output") if isinstance(result.get("semantic_output"), dict) else {}
    allowed = {"promote", "reject", "inconclusive"}
    if semantic.get("decision") not in allowed:
        return {**result, "ok": False, "status": "failed", "error": "invalid learning decision"}
    known: list[str] = []
    for row in (params.get("flow_outputs") or {}).values():
        if isinstance(row, dict):
            known.extend(str(value) for value in row.get("evidence_refs") or [])
    cited = [str(value) for value in semantic.get("evidence_refs") or []]
    result["evidence_refs"] = [value for value in cited if value in set(known)] or list(dict.fromkeys(known))
    from partner.runtime.matched_execution import compare
    machine = compare(str(getattr(ctx, "workspace", "")),
                      params.get("baseline_receipt") or {}, params.get("candidate_receipt") or {})
    semantic["model_assessment"] = semantic.get("decision")
    semantic["decision"] = {"promoted": "promote", "rejected": "reject"}.get(machine["decision"], "inconclusive")
    semantic["matched_execution"] = machine
    if machine["decision"] == "inconclusive":
        semantic["reason"] = "尚无同输入、同测试的可信隔离执行证据；模型判断和来源链接不能证明改善。"
    result["learning_delta"] = machine["improved"]
    return result


def handoff_freeze(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Freeze sourced knowledge as a candidate for a later project round.

    Reading is not improvement.  The handoff is ready only when real downloaded
    sources, source-bound readings and an adoption candidate all exist.  Its
    downstream effect remains unverified until a later matched project action.
    """
    outputs = params.get('flow_outputs') if isinstance(params.get('flow_outputs'), dict) else {}
    def sem(name):
        row = outputs.get(name) if isinstance(outputs.get(name), dict) else {}
        return row.get('semantic_output') if isinstance(row.get('semantic_output'), dict) else {}
    retrieved = sem('retrieve').get('sources') or []
    # v2: support both old 'readings' and new 'borrowable_cards' output from source_read
    read_output = sem('read')
    readings = read_output.get('readings') or []
    borrowable_cards = read_output.get('borrowable_cards') or []
    synthesis = sem('synthesize')
    adoption = sem('adoption')
    # v4 fix: handoff source_urls 白名单过滤 file-evidence://（本地旧冻结文件不得进入冻结交接单）
    source_urls = {str(row.get('url') or '') for row in retrieved
                   if isinstance(row, dict) and not str(row.get('url') or '').startswith('file-evidence://')}
    # v2: reading_urls from either readings or borrowable_cards
    reading_urls = {str(row.get('url') or '') for row in readings if isinstance(row, dict)}
    reading_urls |= {str(card.get('source_url') or '') for card in borrowable_cards if isinstance(card, dict)}
    ready = bool(source_urls and reading_urls and reading_urls <= source_urls
                 and adoption.get('event_type') and adoption.get('hypothesis'))
    # User-facing digest: what was found and what it says, so the progress
    # message can tell the user which sources were read and their core ideas
    # instead of relaying raw URLs.
    retrieved_titles = {str(row.get('url') or ''): str(row.get('title') or '').strip()
                        for row in retrieved if isinstance(row, dict)}
    card_titles = {str(card.get('source_url') or ''): str(card.get('source_title') or '').strip()
                   for card in borrowable_cards if isinstance(card, dict)}
    def _title_for(url):
        for source in (card_titles, retrieved_titles):
            title = source.get(url)
            if title and title not in ('未命名资料', 'unknown'):
                return title
        # URL fallback so the user sees a human-readable name instead of
        # "未命名资料": arXiv paper id or GitHub repo path.
        if 'arxiv.org' in url:
            import re as _re
            match = _re.search(r'(\d{4}\.\d{4,5})', url)
            if match:
                return 'arXiv:' + match.group(1)
        for marker in ('raw.githubusercontent.com/', 'github.com/', 'raw.githubusercontent.com/'):
            if marker in url:
                tail = url.split(marker, 1)[-1].split('/', 1)[0]
                return 'GitHub:' + tail
        return ''
    ideas_by_url: dict[str, list[str]] = {}
    for card in borrowable_cards if isinstance(borrowable_cards, list) else []:
        url = str(card.get('source_url') or '')
        if url not in ideas_by_url:
            ideas_by_url[url] = []
        idea = str(card.get('core_idea') or '').strip()
        if idea:
            ideas_by_url[url].append(idea)
    source_ideas = []
    for url in sorted(source_urls):
        if not str(url).startswith('http'):
            continue
        title = _title_for(url) or '未命名资料'
        ideas = ideas_by_url.get(url) or []
        source_ideas.append({'url': url, 'title': title,
                             'core_ideas': ideas[:3], 'idea_count': len(ideas)})
    value = {
        'ready': ready, 'status': 'candidate_frozen' if ready else 'inconclusive',
        'source_urls': sorted(source_urls), 'reading_urls': sorted(reading_urls),
        'source_ideas': source_ideas,
        'source_receipts': [
            {key: row.get(key) for key in (
                'url', 'final_url', 'content_type', 'bytes', 'sha256',
                'text_sha256', 'text_chars', 'raw_path', 'text_path'
            ) if row.get(key) not in (None, '')}
            for row in retrieved if isinstance(row, dict)
        ],
        'candidate': adoption, 'synthesis': synthesis,
        'improvement_verified': False,
        'required_next_evidence': 'next project round must cite this handoff and produce matched downstream evidence',
    }
    path = Path(ctx.working_dir) / str(params.get('flow_id') or 'learning') / 'learning_handoff.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'ok': ready, 'status': 'completed' if ready else 'failed',
            'failure_class': '' if ready else 'learning_evidence',
            'error': '' if ready else 'learning handoff lacks sourced reading or adoption candidate',
            'semantic_output': value, 'summary': '主动学习候选已冻结，尚未宣称改善',
            'files': [str(path)], 'evidence_refs': [str(path)]}



def transfer_mapping(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Map borrowable_cards to executable project actions.

    Takes the borrowable_cards from source_read and produces a transfer_map
    specifying which project components to modify, how, and what evidence is needed.
    """
    readings = _semantic(params, 'read')
    cards = readings.get('borrowable_cards') or []
    if not cards:
        return {"ok": False, "status": "failed", "error": "no borrowable_cards to map"}
    
    # Get project context
    project_id = str(getattr(ctx, 'project_id', '') or params.get('project_id', ''))
    workspace = Path(getattr(ctx, 'workspace', ''))
    
    # Build project structure summary
    project_files = []
    if workspace.exists():
        for pattern in ['**/*.py', '**/*.md']:
            for f in workspace.glob(pattern):
                if 'partner' in str(f) and f.stat().st_size < 50000:
                    project_files.append(str(f.relative_to(workspace)))
                    if len(project_files) >= 20:
                        break
            if len(project_files) >= 20:
                break
    
    raw, usage = call_model(ctx, purpose='learning_transfer_mapping', prompt=(
        '你是项目改进规划助手。基于以下借鉴卡片，输出可执行的项目动作映射。\n'
        '项目 ID: ' + project_id + '\n'
        '项目文件结构（前 40 个）:\n' + '\n'.join(project_files[:40]) + '\n\n'
        '借鉴卡片:\n' + json.dumps(cards, ensure_ascii=False)[:16000] + '\n\n'
        '输出格式：\n'
        '{"transfer_map":[\n'
        '  {"from_source":"source_url","target_component":"相对路径或模块名",\n'
        '   "action":"具体改动描述","expected_effect":"预期效果",\n'
        '   "evidence_requirement":"需要什么证据验证"},\n'
        '  ...\n'
        '],"conflicts":"与现有设计的冲突点（若有）","adoptable":true/false}\n\n'
        '规则：\n'
        '- 每张卡片最多 2 个 transfer_map 条目\n'
        '- target_component 必须是项目中真实存在的文件或模块\n'
        '- action 必须具体可执行（不是"改进性能"这种模糊描述）\n'
        '- evidence_requirement 必须可验证（测试、指标、对比实验）\n'
        '- 如果卡片之间冲突或不可行，adoptable=false 并说明原因\n'
        '- 整个输出不超过 2000 汉字'
    ))
    
    try:
        value = json_object(raw)
    except Exception as exc:
        return {"ok": False, "status": "failed", "error": f"failed to parse transfer_map: {exc}",
                "token_usage": usage}
    
    # Validate structure
    transfer_map = value.get('transfer_map') or []
    if not transfer_map:
        return {"ok": False, "status": "failed", "error": "transfer_map is empty",
                "token_usage": usage}
    
    # Check required fields
    for item in transfer_map:
        for field in ['from_source', 'target_component', 'action', 'expected_effect', 'evidence_requirement']:
            if field not in item:
                return {"ok": False, "status": "failed",
                        "error": f"transfer_map item missing required field: {field}",
                        "token_usage": usage}
    
    path = workspace / 'state' / 'event_runtime' / 'work' / str(getattr(ctx, 'job_id', 'learning')) / 'transfer_mapping.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, value)

    # v8（断点B）：学习落地投递内建于 transfer_mapping——adoptable=True 时必须把
    # 可执行映射冻结为 learning_handoff 并投递下游 project_iteration job，杜绝
    # "transfer_mapping 后因软编排删掉 handoff/resume 节点而冻结候选无人消费"
    # （r7 job_da24b9c1d5184b5a / job_ffe9065fb08a4fb9 即止步于此）。
    landing_job_id = ''
    landing_submitted = False
    landing_note = ''
    adoptable = bool(value.get('adoptable')) and bool(transfer_map)
    if adoptable:
        first = transfer_map[0] if isinstance(transfer_map, list) else {}
        adoption = {
            'event_type': 'project.action_execute',
            'hypothesis': str(first.get('action') or '')[:300],
            'action_plan': transfer_map,
            'from_source': str(first.get('from_source') or ''),
            'target_component': str(first.get('target_component') or ''),
            'expected_effect': str(first.get('expected_effect') or ''),
            'evidence_requirement': str(first.get('evidence_requirement') or ''),
        }
        handoff_value = {
            'ready': True, 'status': 'candidate_frozen',
            'source_urls': [], 'reading_urls': [], 'source_ideas': [],
            'candidate': adoption,
            'synthesis': readings,
            'improvement_verified': False,
            'required_next_evidence': 'downstream project round must execute the transfer_map action plan and verify',
            'landing_submitted_by': 'transfer_mapping',
        }
        handoff_path = workspace / 'state' / 'event_runtime' / 'work' \
            / str(getattr(ctx, 'job_id', 'learning')) / 'learning_handoff.json'
        handoff_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handoff_path.write_text(json.dumps(handoff_value, ensure_ascii=False, indent=2),
                                    encoding='utf-8')
        except OSError as _we:
            landing_note = f'handoff write failed: {_we}'
        try:
            from partner.application.submit_client import SubmitPayload, submit
            import uuid as _uuid
            # v9（问题31 断点B）：全局去重——同动作落地 job 已存在则复用，
            # 不重复投递（软编排多次执行 transfer_mapping 会产生重复落地 job）。
            existing = _existing_landing_job_id(ctx, str(first.get('action') or ''))
            if existing:
                landing_job_id = existing
                landing_submitted = True
                landing_note = f'已存在同动作落地 job {existing}，复用不重复投递'
            else:
                project_id = str(getattr(ctx, 'project_id', '') or params.get('project_id', '') or 'default')
                instance = str(getattr(ctx, 'instance_id', '') or '01')
                sender_openid = str(getattr(ctx, 'sender_id', '') or '').strip()
                recipient_ref = f"inst{instance}_{sender_openid}" if sender_openid else f"inst{instance}"
                # v12（问题81-3 交接 job 路由/项目漂移）：落地 job 必须显式
                # mode='project_iteration'（不再让 LLM intent 把"主动学习交接单"
                # 重判成 learning_improvement_cycle，也不得从 persona 绑定回退到
                # 其他项目）；source_urls 来自 borrowable_cards，供下游
                # local_idea_record 校验"至少一个外部来源"。
                _source_urls = []
                for _card in (cards if isinstance(cards, list) else []):
                    _su = str(_card.get('source_url') or _card.get('url') or '') if isinstance(_card, dict) else ''
                    if _su and _su not in _source_urls:
                        _source_urls.append(_su)
                request = (f'执行主动学习交接单的落地动作（project.action_execute：'
                           f'{str(first.get("action"))[:200]}）。必须真实执行并用结果验证，'
                           f'禁止只构造文档或契约回执。')
                payload = SubmitPayload(
                    instance=instance,
                    sender_id='system_learning',
                    sender_name='system_learning',
                    message=request,
                    project_id=project_id,
                    mode='project_iteration',
                    reply_to='web',
                    conversation_id=None,
                    scope=None,
                    request_id='al' + _uuid.uuid4().hex[:12],
                    recipient_ref=recipient_ref,
                    constraints_file=None,
                    execution_constraints={
                        'learning_handoff_refs': [str(handoff_path)],
                        'learning_handoff_path': str(handoff_path),
                        'workstream_type': 'project_iteration',
                        'notification_mode': 'standard',
                        'source_urls': _source_urls,
                    },
                    subject_allowed_instances=[instance],
                    direct_answer=False,
                )
                res = submit(payload, str(getattr(ctx, 'workspace', '') or ''))
                landing_job_id = str(res.get('job_id') or '') if isinstance(res, dict) else ''
                landing_submitted = bool(landing_job_id)
                if not landing_submitted:
                    landing_note = str(res)[:300]
        except Exception as exc:
            landing_note = f'{type(exc).__name__}: {exc}'
        value['landing_job_id'] = landing_job_id
        value['landing_submitted'] = landing_submitted
        value['landing_note'] = landing_note or ('已投递下游 job ' + landing_job_id)

    _handoff_path = ''
    if adoptable and 'handoff_path' in locals() and handoff_path.is_file():
        _handoff_path = str(handoff_path)
    return {"ok": True, "status": "completed", "semantic_output": value,
            "files": [str(path)] + ([_handoff_path] if _handoff_path else []),
            "evidence_refs": [str(path)] + ([_handoff_path] if _handoff_path else []),
            "summary": (f"已生成 {len(transfer_map)} 条项目动作映射"
                        + (f"，并已投递落地 job {landing_job_id}" if landing_submitted
                           else f"；落地投递未成功：{landing_note[:120]}" if adoptable else "")),
            "learning_delta": False, "token_usage": usage}


def route_next(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Active-learning terminal gate: land the frozen handoff or explain why not.

    The learning flow freezes a sourced adoption candidate; real improvement
    requires a downstream project round that executes the action plan and is
    verified.  ``core.route_next`` only reads benchmark settlements, so an
    active-learning flow using it silently ended with no user message and no
    execution (observed in job_ff3fbf78).  This gate:
      - candidate_frozen + adoption event_type/hypothesis -> submit a new
        project_cycle_round job carrying learning_handoff_refs, then report
        continue_project_with_handoff;
      - otherwise -> waiting_for_sources, still a completed node with an
        honest summary (never silent).
    """
    handoff = _semantic(params, 'handoff')
    # v8（断点B 去重）：transfer_mapping 已内建落地投递（adoptable=True 时直接
    # submit 下游 project_iteration job），route_next 发现已投递则直接确认，不重复 submit。
    transfer = _semantic(params, 'transfer_mapping')
    if transfer.get('landing_submitted') and transfer.get('landing_job_id'):
        record = {
            'primary_route': 'continue_project_with_handoff',
            'learning_handoff_ready': True,
            'landed_by': 'transfer_mapping',
            'downstream_job_submitted': True,
            'downstream_job_id': str(transfer.get('landing_job_id') or ''),
            'note': 'transfer_mapping 已投递落地 job，route_next 复用不再重复投递',
        }
        return {'ok': True, 'status': 'completed',
                'summary': f"学习交接单已由 transfer_mapping 投递（job {transfer.get('landing_job_id')}），无需重复提交",
                'semantic_output': record}
    ready = bool(handoff.get('ready')) or handoff.get('status') == 'candidate_frozen'
    adoption = handoff.get('candidate') if isinstance(handoff.get('candidate'), dict) else {}
    plan_ready = bool(adoption.get('event_type') and adoption.get('hypothesis'))
    if ready and plan_ready:
        job_id = str(getattr(ctx, 'job_id', '') or params.get('job_id') or '')
        project_id = str(getattr(ctx, 'project_id', '') or params.get('project_id') or '')
        request = (f'执行主动学习交接单的落地动作（{adoption.get("event_type")}：'
                   f'{str(adoption.get("hypothesis"))[:200]}）。必须真实执行并用结果验证，'
                   f'禁止只构造文档或契约回执。')
        handoff_row = (params.get("flow_outputs") or {}).get("handoff")
        refs = []
        if isinstance(handoff_row, dict):
            refs = [str(value) for value in
                    (handoff_row.get("evidence_refs") or handoff_row.get("files") or [])]
        landed = False
        landed_note = ''
        try:
            from partner.application.submit_client import SubmitPayload, submit
            import uuid as _uuid
            # v9（问题31 断点B）：全局去重——同动作落地 job 已存在则复用不重复投递
            existing = _existing_landing_job_id(ctx, str(adoption.get('hypothesis') or ''))
            if existing:
                landed = True
                landed_note = f'已存在同动作落地 job {existing}，复用不重复投递'
            else:
                sender_openid = str(getattr(ctx, 'sender_id', '') or '').strip()
                instance = str(getattr(ctx, 'instance_id', '') or '01')
                recipient_ref = f"inst{instance}_{sender_openid}" if sender_openid else f"inst{instance}"
                payload = SubmitPayload(
                    instance=instance,
                    sender_id='system_learning',
                    sender_name='system_learning',
                    message=request,
                    project_id=project_id or 'default',
                    mode='',
                    reply_to='web',
                    conversation_id=None,
                    scope=None,
                    request_id='al' + _uuid.uuid4().hex[:12],
                    recipient_ref=recipient_ref,
                    constraints_file=None,
                    execution_constraints={
                        'learning_handoff_refs': refs,
                        'learning_handoff_path': refs[0] if refs else '',
                        'workstream_type': 'project_iteration',
                        'notification_mode': 'standard',
                    },
                    subject_allowed_instances=[instance],
                    direct_answer=False,
                )
                res = submit(payload, str(getattr(ctx, 'workspace', '') or ''))
                landed = bool(res.get('job_id'))
                landed_note = str(res.get('job_id') or '') if landed else str(res)[:300]
        except Exception as exc:
            landed_note = f'{type(exc).__name__}: {exc}'
        record = {
            'primary_route': 'continue_project_with_handoff' if landed else 'handoff_queued_pending',
            'learning_handoff_ready': ready,
            'action_plan': {'event_type': adoption.get('event_type'),
                            'hypothesis': str(adoption.get('hypothesis'))[:300]},
            'downstream_job_submitted': landed,
            'note': landed_note or 'learning handoff frozen; downstream project round must cite it and verify',
        }
        return {'ok': True, 'status': 'completed',
                'summary': ('学习交接单已冻结并请求下游项目轮执行验证' if landed
                            else '学习交接单已冻结；等待下游项目轮执行验证'),
                'semantic_output': record, 'evidence_refs': refs}
    record = {
        'primary_route': 'waiting_for_sources',
        'learning_handoff_ready': ready,
        'reason': 'handoff lacks sourced reading + adoption candidate with event_type/hypothesis',
    }
    return {'ok': True, 'status': 'completed',
            'summary': '本次主动学习未形成可执行候选：缺有来源的阅读或采用候选',
            'semantic_output': record}


def learning_report(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """User-readable narrative of what the learning round actually did.

    Consumes handoff (source titles + core ideas), judge (landed/noted/dropped)
    and adoption; the message is composed by the LLM from these facts so the
    user sees "which sources were read, what they argued, what was adopted"
    instead of raw node summaries.
    """
    handoff = _semantic(params, 'handoff')
    judge = _semantic(params, 'judge')
    adoption = handoff.get('candidate') if isinstance(handoff.get('candidate'), dict) else {}
    source_ideas = handoff.get('source_ideas') or []
    adoption_summary = ''
    if adoption.get('event_type') and adoption.get('hypothesis'):
        adoption_summary = (f"{adoption.get('event_type')}：{str(adoption.get('hypothesis'))[:240]}")
    raw, usage = call_model(ctx, purpose='learning_user_report', prompt=(
        '你是向用户汇报主动学习结果的助手。只能基于以下事实，用自然、平实的中文向用户说明：'
        '①读了哪些外部资料、每份的核心观点；②其中哪些被采纳、哪些记入笔记、哪些被丢弃；'
        '③建议如何落地（若有）。不要编造未列出的来源或观点，不要使用结算/判定/边界等内部术语，'
        '不要输出结构化字段名。300字以内。\n\n'
        '已读来源与核心观点（JSON）：\n' + json.dumps(source_ideas, ensure_ascii=False)[:8000] + '\n\n'
        '采纳判定（JSON）：\n' + json.dumps(judge, ensure_ascii=False)[:4000] + '\n\n'
        '采纳候选（若存在）：\n' + adoption_summary + '\n'))
    text = str(raw or '').strip()
    if not text:
        titles = [str(item.get('title') or '') for item in source_ideas]
        text = ('已学习外部资料' + (f"（{'、'.join(filter(None, titles[:5]))}）" if titles else '')
                + '；核心观点与采纳判定已写入学习交接单，供后续项目轮执行验证。')
    return {'ok': True, 'status': 'completed', 'message': text,
            'human_message': text, 'summary': '主动学习汇报已生成',
            'semantic_output': {'message': text, 'source_ideas': source_ideas,
                                'adoption': adoption}}


DEFINITIONS = [
    EventDefinition("active_learning.question_formulate", "active_learning", "形成会改变项目决策的学习问题", question_formulate, execution_method="llm"),
    EventDefinition("active_learning.source_plan", "active_learning", "规划论文、官方文档和代码多源检索", source_plan, execution_method="llm"),
    EventDefinition("active_learning.source_retrieve", "active_learning", "下载并登记外部真实来源", source_retrieve, external_call=True, produces_artifact=True, timeout_seconds=900),
    EventDefinition("active_learning.source_read", "active_learning", "深入阅读已登记来源", source_read, external_call=True, reads_existing_artifact=True, timeout_seconds=900),
    EventDefinition("active_learning.claim_crosscheck", "active_learning", "主张级证据绑定和跨源反驳", claim_crosscheck, execution_method="llm"),
    EventDefinition("active_learning.synthesize", "active_learning", "形成影响项目决策的新知识", synthesize, execution_method="llm"),
    EventDefinition("research.synthesize", "research", "确定性综合：claims_table + 来源链接 + 强弱证据", synthesize_research),
    EventDefinition("active_learning.adoption_candidate", "active_learning", "形成外部知识采用 Candidate", adoption_candidate, execution_method="llm"),
    EventDefinition("active_learning.matched_verify", "active_learning", "基线/候选匹配验证知识采用价值", matched_verify),
    EventDefinition("active_learning.handoff_freeze", "active_learning", "冻结有来源的采用候选并等待下游改善验证", handoff_freeze, reads_existing_artifact=True, produces_artifact=True),
    EventDefinition("active_learning.transfer_mapping", "active_learning", "将借鉴卡片映射为可执行项目动作", transfer_mapping, execution_method="llm"),
    EventDefinition("active_learning.learning_report", "active_learning", "生成用户可读的主动学习结果汇报", learning_report, execution_method="llm"),
    EventDefinition("active_learning.route_next", "active_learning", "主动学习终局路由：落地冻结交接单或如实等待", route_next),
]
