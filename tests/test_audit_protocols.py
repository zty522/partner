# -*- coding: utf-8 -*-
"""P5: protocol health audits (event / API / frontend).

The audits are report-only by default; ``--strict`` is a zero-gap gate for the
protocol-evolve-v2 surface (``review.*`` events, new review/improve routes,
new review/improve frontend calls).  Old gaps are reported honestly and never
fail the default run.

These tests assert:
  * deterministic JSON output across runs (in-process and across a subprocess);
  * the review.* event series is zero-gap when present, and is tolerated as
    ``pending_p2`` (strict exit 2) while P2 has not registered it;
  * new improve API endpoints have zero protocol gaps (documentation, explicit
    session/token auth, CSRF, JSON error shape, probes) when present; missing
    direct HTTP contract tests are surfaced as contract_test gaps, not hidden;
  * new review/improve frontend calls match the URL map and documented
    whitelist when present;
  * CLI ``--json`` works and report files can be written to a temp directory.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import audit_api_protocol as api_audit  # noqa: E402
from scripts import audit_event_protocol as event_audit  # noqa: E402
from scripts import audit_frontend_protocol as frontend_audit  # noqa: E402

AUDIT_FILES = {
    "event": ("audit-event-protocol.json", "audit-event-protocol.md"),
    "api": ("audit-api-protocol.json", "audit-api-protocol.md"),
    "frontend": ("audit-frontend-protocol.json", "audit-frontend-protocol.md"),
}


def _dump(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _with_strict(report: dict, module) -> dict:
    strict = copy.deepcopy(report)
    strict["strict"]["enabled"] = True
    module.apply_strict(strict)
    return strict


def _run_cli(script: str, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=240,
    )


@pytest.fixture(scope="module")
def event_report():
    report = event_audit.run_audit(write=False)
    return report, _with_strict(report, event_audit)


@pytest.fixture(scope="module")
def api_report():
    report = api_audit.run_audit(write=False)
    return report, _with_strict(report, api_audit)


@pytest.fixture(scope="module")
def frontend_report():
    report = frontend_audit.run_audit(write=False)
    return report, _with_strict(report, frontend_audit)


# ---------------------------------------------------------------------------
# event audit
# ---------------------------------------------------------------------------

def test_event_report_is_deterministic_across_process(event_report):
    report, _strict = event_report
    assert report["audit"] == "event_protocol"
    proc = _run_cli("audit_event_protocol.py", "--json", "--no-write")
    assert proc.returncode == 0, proc.stderr[-1200:]
    parsed = json.loads(proc.stdout)
    assert _dump(parsed) == _dump(report)


def test_event_report_scans_all_builtins(event_report):
    report, _strict = event_report
    from partner.events import builtin_definitions

    names = {d.name for d in builtin_definitions()}
    reported = {e["event_type"] for e in report["events"]}
    assert reported == names
    assert report["summary"]["total_events"] == len(names)
    # Every builtin has a callable registered handler in the canonical catalog.
    assert report["summary"]["coverage"]["consumer_handler"] == len(names)
    # Series registration is audited honestly: a gap is recorded exactly when
    # the definition's series is missing from EVENT_SERIES.
    for event in report["events"]:
        assert ("series_registration" in event["gaps"]) == (not event["consumer"]["series_registered"])


def test_event_review_series_zero_gap_or_pending_p2(event_report):
    report, strict = event_report
    surface = report["new_surface"]
    assert surface["status"] in {"present", "pending_p2"}
    review_events = [e for e in report["events"] if e["new_surface"]]
    assert len(review_events) == report["summary"]["new_surface_events"]
    if surface["status"] == "present":
        assert review_events, "present review surface must contain events"
        assert surface["zero_gap"] is True, [
            {"event": e["event_type"], "gaps": e["gaps"], "risks": e["risks"]}
            for e in review_events if e["gaps"]
        ]
        assert strict["strict"]["status"] == "pass"
        assert strict["strict"]["exit_code"] == 0
        for event in review_events:
            assert event["has_producer"]
            assert event["has_consumer"]
            assert event["consumer"]["series_registered"]
            assert event["schema"]["frozen_contract"] or event["schema"]["typed_schema"]
            assert event["has_documentation"]
            assert event["payload_fields"]["strict_ok"]
            assert event["idempotency"]["declared_idempotent"]
            assert event["has_idempotency_evidence"]
            assert not event["direct_state_write"]["without_event"]
    else:
        # Tolerate the pre-P2 state: strict must distinguish pending (exit 2).
        assert strict["strict"]["status"] == "pending"
        assert strict["strict"]["exit_code"] == 2
        assert report["summary"]["old_events"] == len(report["events"])


def test_event_old_gaps_are_reported_honestly_and_non_blocking(event_report):
    report, strict = event_report
    old = [e for e in report["events"] if not e["new_surface"]]
    assert len(old) >= 300, "legacy builtin events must still be audited"
    summary = report["summary"]
    # The audit does not hide old debt: producer/docs/payload gaps are counted.
    assert summary["old_events_with_gaps"] > 0
    assert "documentation" in summary["old_gap_kind_counts"]
    assert "producer" in summary["old_gap_kind_counts"]
    assert summary["coverage"]["producer"] <= len(report["events"])
    assert report["top_old_gaps"]["by_kind"]
    # Gap records are self-explanatory and never fabricated as passes.
    for event in old:
        if "producer" in event["gaps"]:
            assert event["producer"]["has_producer"] is False
        if "documentation" in event["gaps"]:
            assert event["documentation"]["has_documentation"] is False
    # Old event gaps are legacy_gap and never block --strict (review.* only).
    legacy = summary["legacy_gaps"]
    assert legacy["blocking"] is False
    assert legacy["events_with_gaps"] == summary["old_events_with_gaps"]
    assert strict["strict"]["legacy_gaps_non_blocking"]["events_with_gaps"] == legacy["events_with_gaps"]
    research = {row["event_type"]: row["gaps"] for row in legacy["research_series"]}
    if research:
        # Old research.* events have an unregistered series (EVENT_SERIES) and
        # no producer; reported honestly as non-blocking legacy debt.
        assert all("series_registration" in gaps for gaps in research.values())
    strict_event_types = {g["event_type"] for g in strict["strict"]["gaps"]}
    assert not (strict_event_types & {e["event_type"] for e in old})


def test_event_report_files_and_markdown(event_report, tmp_path):
    report, _strict = event_report
    written = event_audit.write_reports(report, tmp_path)
    json_path = Path(written["json"])
    md_path = Path(written["markdown"])
    assert json_path.name == AUDIT_FILES["event"][0]
    assert md_path.name == AUDIT_FILES["event"][1]
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert _dump(loaded) == _dump(report)
    md = md_path.read_text(encoding="utf-8")
    assert "事件协议体检报告" in md and "review" in md
    assert "pending P2" in md or "present" in md


# ---------------------------------------------------------------------------
# API audit
# ---------------------------------------------------------------------------

def test_api_report_is_deterministic_across_process(api_report):
    report, _strict = api_report
    assert report["audit"] == "api_protocol"
    proc = _run_cli("audit_api_protocol.py", "--json", "--no-write")
    assert proc.returncode == 0, proc.stderr[-1200:]
    parsed = json.loads(proc.stdout)
    assert _dump(parsed) == _dump(report)


def test_api_report_scans_live_routes(api_report):
    report, _strict = api_report
    rows = report["routes"]
    assert len(rows) == report["summary"]["total_method_routes"]
    assert len(rows) >= 100
    keys = {(r["method"], r["path"]) for r in rows}
    assert ("GET", "/healthz") in keys
    assert ("GET", "/api/session") in keys
    # write endpoints were probed safely (no CSRF -> 403), never executed.
    writes = [r for r in rows if r["write"]]
    assert writes
    csrf_writes = [r for r in writes if r["csrf"]["required"]]
    assert csrf_writes
    for row in csrf_writes:
        probe = row["csrf"]["probe"]
        assert probe["session_no_csrf_probe"]["status"] == 403
        assert probe["unauth_probe"]["status"] in (401, 403)


def test_api_new_improve_endpoints_zero_protocol_gaps_or_pending(api_report):
    report, strict = api_report
    surface = report["summary"]["new_surface"]
    assert surface["status"] in {"present", "pending"}
    new_rows = [r for r in report["routes"] if r["new_surface"]]
    assert (len(new_rows) > 0) == (surface["status"] == "present")
    if surface["status"] == "present":
        assert new_rows, "present surface must contain routes"
        # New review/improve surface must have zero gaps: docs + contract test
        # for pages; docs + explicit session/token auth + CSRF (writes) + JSON
        # error shape + probe + contract test for API routes.
        new_api = [r for r in new_rows if r["kind"] == "api"]
        assert new_api, "new improve endpoints should be API routes"
        for row in new_api:
            assert row["documentation"]["has"], row["path"]
            assert row["auth"]["explicit"] is True, row["path"]
            assert row["error_shape"]["ok"] is True, row["path"]
            assert row["probe"]["ok"] is True, row["path"]
            assert row["contract_test"]["has"] is True, row["path"]
            if row["write"]:
                assert row["csrf"]["enforced"] is True, row["path"]
            assert row["strict_gaps"] == [], row["path"]
        for row in new_rows:
            if row["kind"] == "page":
                assert row["documentation"]["has"] is True, row["path"]
                assert row["contract_test"]["has"] is True, row["path"]
                assert row["strict_gaps"] == [], row["path"]
                assert row["auth"]["ok"] is True  # public HTML page by design
        assert surface["zero_gap"] is True
        assert surface["protocol_zero_gap"] is True
        assert strict["strict"]["status"] == "pass"
        assert strict["strict"]["exit_code"] == 0
        assert strict["strict"]["gaps"] == []
    else:
        assert strict["strict"]["status"] == "pending"
        assert strict["strict"]["exit_code"] == 2


def test_api_old_gaps_are_reported_honestly_and_non_blocking(api_report):
    report, strict = api_report
    old = [r for r in report["routes"] if not r["new_surface"]]
    assert old
    summary = report["summary"]
    assert summary["old_routes_with_gaps"] > 0
    assert "documentation" in summary["gap_kind_counts"]
    # Known legacy debt is surfaced, not sanitized.
    assert summary["coverage"]["auth_explicit_api"] < summary["api_routes"]
    # Global protections are documented in the report.
    assert summary["global_csrf"]["evidence_file"] == "partner/web/auth.py"
    assert any(h["key"] == "PermissionError" for h in summary["error_handlers"])
    for row in old:
        if "documentation" in row["gaps"]:
            assert row["documentation"]["has"] is False
        if "csrf" in row["gaps"]:
            assert row["csrf"]["enforced"] is False
    # Legacy /api/review/* gaps are reported as legacy_gap and excluded from
    # the strict gate (they never block --strict).
    legacy_review = {row["path"]: row for row in summary["legacy_gaps"]["review_family"]}
    assert "/api/review/gate" in legacy_review
    # ADR 0119 now mentions the gate route (canonical docs), so only the
    # missing contract test remains; strict still excludes this legacy route.
    assert "contract_test" in set(legacy_review["/api/review/gate"]["gaps"])
    assert summary["legacy_gaps"]["blocking"] is False
    strict_paths = {g["path"] for g in strict["strict"]["gaps"]}
    assert not (strict_paths & set(legacy_review)), "legacy review gaps must not block strict"
    for row in report["routes"]:
        if row["surface"] == "review_legacy" and row["gaps"]:
            assert row["legacy_gap"] is True
            assert row["gap_class"] == "legacy_gap"


def test_api_report_files_and_markdown(api_report, tmp_path):
    report, _strict = api_report
    written = api_audit.write_reports(report, tmp_path)
    loaded = json.loads(Path(written["json"]).read_text(encoding="utf-8"))
    assert _dump(loaded) == _dump(report)
    md = Path(written["markdown"]).read_text(encoding="utf-8")
    assert "API 协议体检报告" in md
    assert "写端点矩阵" in md
    assert "严格模式" in md


# ---------------------------------------------------------------------------
# frontend audit
# ---------------------------------------------------------------------------

def test_frontend_report_is_deterministic_and_writes_cli(frontend_report, tmp_path):
    report, _strict = frontend_report
    assert report["audit"] == "frontend_protocol"
    proc = _run_cli("audit_frontend_protocol.py", "--json", "--out-dir", str(tmp_path))
    assert proc.returncode == 0, proc.stderr[-1200:]
    parsed = json.loads(proc.stdout)
    written_meta = parsed.pop("_written", {})
    assert written_meta["json"] == str(tmp_path / AUDIT_FILES["frontend"][0])
    assert _dump(parsed) == _dump(report)
    json_path = tmp_path / AUDIT_FILES["frontend"][0]
    md_path = tmp_path / AUDIT_FILES["frontend"][1]
    assert json_path.is_file() and md_path.is_file()
    assert "前端协议体检报告" in md_path.read_text(encoding="utf-8")


def test_frontend_report_scans_sources_and_polling(frontend_report):
    report, _strict = frontend_report
    summary = report["summary"]
    assert summary["files_scanned"]["ts_tsx"] >= 15
    assert "partner/web/review_static.html" in summary["files_scanned"]["static_html"]
    assert summary["counts"]["url_calls"] > 40
    assert summary["coverage"]["calls_in_url_map"] == summary["counts"]["url_calls"]
    assert summary["coverage"]["calls_method_allowed"] == summary["counts"]["url_calls"]
    # polling intervals and SSE reconnect behaviour are reported.
    intervals = {p["interval_ms"] for p in summary["polling_intervals"] if p["interval_ms"] is not None}
    # Adaptive polling (2026-12-18): the chat polls at 1s while a reply is
    # pending and drops to 6s when idle; approvals/CUA poll at 1.5s while
    # something is pending and 10s when idle; the sidebar refreshes every 30s;
    # Subagents every 2s; the legacy embed pages keep 0.8s/2.5s/3s.  The
    # adaptive branches are reported with interval_ms=None + interval_expr.
    exprs = {p["interval_expr"] for p in summary["polling_intervals"]}
    assert "needsPoll ? 1000 : 6000" in exprs
    assert "pollFast ? 1500 : 10000" in exprs
    assert {800, 1500, 2000, 2500, 3000, 30000} <= intervals
    # The old EvolutionPanel (EventSource) was removed in the 2026-12-16 nav
    # unification; the 自进化 view now polls every 2.5s.  If any SSE consumer
    # remains, it must report reconnect behaviour.
    assert isinstance(summary["sse"], list)
    for row in summary["sse"]:
        assert row.get("reconnect") in {"none", "auto", "manual", None, "unknown"}
    # direct backend file reads (screenshot/export) are reported.
    assert any(d["path_template"].endswith("/screenshot") for d in summary["direct_file_reads"])
    # tsc is a separate command, not silently claimed as run.
    assert summary["tsc"]["ran"] is False
    assert "tsc --noEmit" in summary["tsc"]["command"]


def test_frontend_new_surface_zero_gap_or_pending(frontend_report):
    report, strict = frontend_report
    surface = report["summary"]["new_surface"]
    assert surface["status"] in {"present", "pending"}
    if surface["status"] == "present":
        assert surface["entries"]
        assert surface["zero_gap"] is True, surface["gaps"]
        assert strict["strict"]["status"] == "pass"
        assert strict["strict"]["exit_code"] == 0
        for entry in surface["entries"]:
            assert entry["in_url_map"] is True
            assert entry["documented"] is True
            assert entry["gaps"] == []
    else:
        assert strict["strict"]["status"] == "pending"
        assert strict["strict"]["exit_code"] == 2


def test_frontend_old_gaps_are_reported_honestly(frontend_report):
    report, strict = frontend_report
    summary = report["summary"]
    assert summary["old_entries_with_gaps"] > 0
    assert report["top_old_gaps"]["by_kind"]
    gap_kinds = summary["gap_kind_counts"]
    assert "undocumented" in gap_kinds
    # Unresolved dynamic URLs are kept visible rather than counted as matches.
    assert summary["counts"]["unresolved"] == len(report["unresolved"])
    for entry in report["url_calls"] + report["links"]:
        if "undocumented" in entry["gaps"]:
            assert entry["documented"] is False
        if "unmapped" in entry["gaps"]:
            assert entry["in_url_map"] is False
    # Old calls are legacy_gap; --strict only enforces new review/improve calls.
    assert summary["legacy_gaps"]["blocking"] is False
    assert summary["legacy_gaps"]["entries_with_gaps"] == summary["old_entries_with_gaps"]
    assert strict["strict"]["legacy_gaps_non_blocking"]["entries_with_gaps"] == summary["old_entries_with_gaps"]


# ---------------------------------------------------------------------------
# strict-gate semantics (pending vs pass vs fail) and report-only CLI
# ---------------------------------------------------------------------------

def test_strict_gate_distinguishes_pending_pass_and_fail():
    event_pending = event_audit.apply_strict({
        "new_surface": {"status": "pending_p2"},
        "events": [],
    })
    assert event_pending["strict"]["status"] == "pending"
    assert event_pending["strict"]["exit_code"] == 2

    event_pass = event_audit.apply_strict({
        "new_surface": {"status": "present"},
        "events": [{"event_type": "review.signal", "new_surface": True, "gaps": [], "risks": []}],
    })
    assert event_pass["strict"]["status"] == "pass"
    assert event_pass["strict"]["exit_code"] == 0

    event_fail = event_audit.apply_strict({
        "new_surface": {"status": "present"},
        "events": [{"event_type": "review.signal", "new_surface": True,
                    "gaps": ["producer"], "risks": []}],
    })
    assert event_fail["strict"]["status"] == "fail"
    assert event_fail["strict"]["exit_code"] == 1

    api_pending = api_audit.apply_strict({"routes": []})
    assert api_pending["strict"]["status"] == "pending"
    assert api_pending["strict"]["exit_code"] == 2
    api_pass = api_audit.apply_strict({
        "routes": [{"new_surface": True, "method": "GET", "path": "/api/improve/board",
                    "strict_gaps": [], "risks": []}],
    })
    assert api_pass["strict"]["status"] == "pass"
    assert api_pass["strict"]["exit_code"] == 0
    api_fail = api_audit.apply_strict({
        "routes": [{"new_surface": True, "method": "POST", "path": "/api/improve/x",
                    "strict_gaps": ["auth"], "risks": []}],
    })
    assert api_fail["strict"]["status"] == "fail"
    assert api_fail["strict"]["exit_code"] == 1

    fe_pending = frontend_audit.apply_strict({"url_calls": [], "links": []})
    assert fe_pending["strict"]["status"] == "pending"
    assert fe_pending["strict"]["exit_code"] == 2
    fe_pass = frontend_audit.apply_strict({
        "url_calls": [{"is_new_surface": True, "file": "x", "line": 1, "method": "GET",
                       "path_template": "/api/improve/board", "kind": "api_helper", "gaps": []}],
        "links": [],
    })
    assert fe_pass["strict"]["status"] == "pass"
    assert fe_pass["strict"]["exit_code"] == 0
    fe_fail = frontend_audit.apply_strict({
        "url_calls": [{"is_new_surface": True, "file": "x", "line": 1, "method": "GET",
                       "path_template": "/api/improve/x", "kind": "api_helper",
                       "gaps": ["undocumented"]}],
        "links": [],
    })
    assert fe_fail["strict"]["status"] == "fail"
    assert fe_fail["strict"]["exit_code"] == 1


def test_cli_strict_exit_matches_status(api_report):
    # Report-only exit 0 is covered by the deterministic CLI runs above; here
    # verify the strict exit-code mapping through the real CLI.
    _api, api_strict = api_report
    expected_api = {"pass": 0, "fail": 1, "pending": 2}[api_strict["strict"]["status"]]
    api_strict_proc = _run_cli("audit_api_protocol.py", "--json", "--no-write", "--strict")
    assert api_strict_proc.returncode == expected_api, api_strict_proc.stderr[-1200:]
    parsed = json.loads(api_strict_proc.stdout)
    assert parsed["strict"]["status"] == api_strict["strict"]["status"]
    assert parsed["strict"]["exit_code"] == expected_api
    assert parsed["strict"]["enabled"] is True
