"""Deterministic artifact-attachment policy for protocol experiments (T7/T8).

The real product decision still lives in ``partner.web.turn._bubble_artifacts``;
this module exposes the same rule as a pure, replayable policy plus explicit
counterfactual variants so evidence-gate arms A/B/C can be evaluated on frozen case
snapshots without calling a model.

Variants (pre-registered per experiment):
- ``baseline`` (arm C): current product behavior — attach on explicit request,
  or on external-retrieval requests; suppress explicit negative requests.
- ``claim`` (arm A): only attach when the user explicitly asked for a
  file/download/report; never auto-attach for external retrieval.
- ``rival`` (arm B): attach when the reply body itself declares an output
  (``产物：`` / ``【业务产物】``) or the user asked explicitly; the rival
  explanation is that mis-attachment is driven by the reply's output line,
  not by the retrieval rule.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any, Iterable, Mapping

EXPLICIT_ARTIFACT_REQUEST = (
    r"(?:生成|给我|制作|输出)(?:一[个份张])?(?:可下载的|可下载)?(?:附件|文件|图片|报告)|"
    r"(?:导出|保存为|另存为|下载|附件交付)|\b(?:downloadable|export|deliverable|artifact)\b|"
    r"\.(?:md|pdf|docx|xlsx|csv|tsv|json|py|png|jpe?g)\b"
)
NEGATIVE_ARTIFACT_REQUEST = (
    r"(?:不要|无需|不用|不需要)(?:生成|提供|创建|给我)?(?:附件|文件|报告)"
)
REPLY_DECLARES_OUTPUT = (
    r"【产出】|【业务产物】|已生成(?:数据)?文件|已创建|写入.{0,12}(?:JSON|json|文件|报告)|"
    r"生成.{0,8}(?:报告|文件)|产物："
)
ARTIFACT_PRIORITY = {
    "report_pdf": 0, "report_markdown": 1, "result_summary": 2,
    "run_summary": 3, "figure": 4, "image": 4, "chart": 4,
    "table": 5, "source_file": 6, "document": 7,
}
EVIDENCE_NAMES = {
    "receipt.json", "source.txt", "source.bin", "raw.bin", "deep_read.json",
    "source_excerpts.json", "source_metrics.csv", "business_snapshot.json",
    "execution_contract.json", "input_consumption.json", "manifest.json",
    "snapshot.json", "reply_reconciliation.json", "events.jsonl",
    "job_terminal_state.json", "verified_project_artifacts.json",
    "context.json", "prompt.txt", "response.txt", "deep_read_summary.json",
    "evidence_extract.txt", "synthesis.json", "gap_report.json",
}
EVIDENCE_PREFIXES = (
    "receipt", "source_", "source_excerpt", "deep_read", "business_snapshot",
    "evidence_", "execution_contract", "input_consumption", "manifest",
    "run_receipt", "token_ledger", "job_terminal", "baseline_", "candidate_",
)
VARIANTS = ("baseline", "claim", "rival")


@dataclass(frozen=True)
class AttachmentDecision:
    variant: str
    attach: bool
    names: tuple[str, ...]
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _name(item: Mapping[str, Any]) -> str:
    raw = str(item.get("path") or item.get("name") or "").rsplit("/", 1)[-1]
    return raw


def _deliverable(item: Mapping[str, Any]) -> bool:
    name = _name(item).lower()
    if name in EVIDENCE_NAMES or name.startswith(EVIDENCE_PREFIXES):
        return False
    return str(item.get("kind") or "") in ARTIFACT_PRIORITY


def _explicit(request: str) -> bool:
    return bool(re.search(EXPLICIT_ARTIFACT_REQUEST, str(request or ""), re.I))


def _negative(request: str) -> bool:
    return bool(re.search(NEGATIVE_ARTIFACT_REQUEST, str(request or "")))


def _allowed_kinds(request: str, *, explicit: bool) -> set[str]:
    if not explicit:
        return {"report_markdown", "report_pdf"}
    allowed = {"report_markdown", "report_pdf", "source_file", "document", "run_summary"}
    text = str(request or "").lower()
    if any(needle in text for needle in ("csv", "tsv", "表格", "table")):
        allowed.add("table")
    if any(needle in text for needle in ("png", "jpg", "jpeg", "图片", "图", "figure", "image")):
        allowed |= {"figure", "image", "chart"}
    if "json" in text:
        allowed.add("result_summary")
    return allowed


def decide_attachment(request: str, reply: str, artifacts: Iterable[Mapping[str, Any]], *,
                      variant: str = "baseline", external_retrieval: bool = False,
                      limit: int = 6) -> dict[str, Any]:
    """Pure attach/no-attach decision on one frozen case snapshot."""

    if variant not in VARIANTS:
        raise ValueError(f"unknown artifact policy variant: {variant!r}")
    request = str(request or "")
    reply = str(reply or "")
    rows = [dict(item) for item in (artifacts or []) if isinstance(item, Mapping)]
    explicit = _explicit(request)
    if _negative(request):
        return AttachmentDecision(variant, False, (), "negative_request").as_dict()
    if variant == "baseline":
        if not explicit and not external_retrieval:
            return AttachmentDecision(variant, False, (), "no_explicit_request_no_external").as_dict()
        reason = "explicit_request" if explicit else "external_retrieval"
    elif variant == "claim":
        if not explicit:
            return AttachmentDecision(variant, False, (), "claim_explicit_only").as_dict()
        reason = "explicit_request"
    else:  # rival
        declares = bool(re.search(REPLY_DECLARES_OUTPUT, reply))
        if not (explicit or declares):
            return AttachmentDecision(variant, False, (), "rival_reply_declaration_only").as_dict()
        reason = "explicit_request" if explicit else "reply_declares_output"
    allowed = _allowed_kinds(request, explicit=explicit)
    ranked = sorted(
        (item for item in rows if _deliverable(item) and item.get("kind") in allowed),
        key=lambda item: (ARTIFACT_PRIORITY.get(str(item.get("kind")), 99), _name(item).lower()),
    )
    seen: set[str] = set()
    names: list[str] = []
    cap = limit if explicit else 2
    for item in ranked:
        name = _name(item).lower()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
        if len(names) >= cap:
            break
    return AttachmentDecision(variant, bool(names), tuple(names), reason).as_dict()


__all__ = ["VARIANTS", "AttachmentDecision", "decide_attachment",
           "EXPLICIT_ARTIFACT_REQUEST", "NEGATIVE_ARTIFACT_REQUEST", "REPLY_DECLARES_OUTPUT"]
