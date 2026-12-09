"""Tests for the evidence ledger (task graph step 5)."""

from __future__ import annotations

import json

import pytest

from partner.eval.ledger import EvidenceLedger, EvidenceRecord


def test_append_and_read_roundtrip(tmp_path):
    ledger = EvidenceLedger(tmp_path)
    record = ledger.append("eval_check", candidate_id="cand_1", summary="frozen ok",
                           payload={"ok": True, "metrics": {"passed": 7}})

    assert record.evidence_id.startswith("ev_")
    assert ledger.path.is_file()
    items = ledger.read_all()
    assert len(items) == 1
    assert items[0].candidate_id == "cand_1"
    assert items[0].payload["metrics"]["passed"] == 7


def test_rejects_unknown_kind(tmp_path):
    ledger = EvidenceLedger(tmp_path)
    with pytest.raises(ValueError):
        ledger.append("bogus")


def test_filters_latest_and_limit(tmp_path):
    ledger = EvidenceLedger(tmp_path)
    ledger.append("eval_check", candidate_id="cand_1", summary="a")
    ledger.append("eval_check", candidate_id="cand_2", summary="b")
    ledger.append("promotion_decision", candidate_id="cand_2", summary="promote")

    assert len(ledger.records(kind="eval_check")) == 2
    assert len(ledger.records(candidate_id="cand_2")) == 2
    latest = ledger.latest("cand_2")
    assert latest is not None and latest.kind == "promotion_decision"
    assert len(ledger.records(limit=1)) == 1
    assert len(ledger.decisions()) == 1


def test_summary_counts(tmp_path):
    ledger = EvidenceLedger(tmp_path)
    ledger.append("eval_check", candidate_id="cand_1")
    ledger.append("note", candidate_id="cand_1")
    ledger.append("promotion_decision", candidate_id="cand_2")
    summary = ledger.summary()

    assert summary["records"] == 3
    assert summary["by_kind"]["eval_check"] == 1
    assert summary["candidates"] == 2


def test_corrupt_line_is_skipped(tmp_path):
    ledger = EvidenceLedger(tmp_path)
    good = ledger.append("note", summary="ok")
    with ledger.path.open("a", encoding="utf-8") as handle:
        handle.write('{"kind": "note", "broken"\n')

    items = ledger.read_all()
    assert [item.evidence_id for item in items] == [good.evidence_id]


def test_custom_path_and_empty_read(tmp_path):
    ledger = EvidenceLedger(tmp_path, path=tmp_path / "custom" / "ledger.jsonl")
    assert ledger.read_all() == []
    ledger.append("note", summary="x")
    assert ledger.path.is_file()

    payload = json.loads(ledger.path.read_text(encoding="utf-8").splitlines()[0])
    assert payload["version"] == 1


def test_record_from_dict_roundtrip():
    record = EvidenceRecord(evidence_id="ev_1", kind="note", summary="hello")
    restored = EvidenceRecord.from_dict(record.to_dict())
    assert restored == record
