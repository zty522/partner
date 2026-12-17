"""T8 deterministic three-arm runner + T11 anchor regression."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import protocol_experiment as pe


def _cases(ws: Path, *, user: bool, n: int = 20) -> Path:
    path = ws / "share/review/case_sets/misattached_artifact-v1.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for i in range(n):
        no_attach = i < 4  # baseline observed attaches on 4 no_attach cases
        label = "no_attach" if no_attach else "attach"
        row = {
            "case_id": f"c{i}", "class_id": "misattached_artifact",
            "user_msg": "解释一下这个概念" if no_attach else "给我一份报告",
            "reply": "这是一个概念解释。", "artifacts": [],
            "observed": [{"value": "attach" if no_attach else "attach", "protocol_version": 0}],
            "agent_prelabel": {"label": label},
            "user_label": label if user else None,
            "ever_fixed": False,
        }
        rows.append(row)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def test_real_requires_twenty_user_labels(tmp_path):
    _cases(tmp_path, user=False)
    try:
        pe.run_attachment_experiment(tmp_path, smoke=False)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "user-confirmed" in str(exc)


def test_real_run_produces_gate_verdict(tmp_path):
    _cases(tmp_path, user=True)
    r = pe.run_attachment_experiment(tmp_path, smoke=False, out_dir=tmp_path / "out")
    assert r["final"] is True and r["label_source"] == "user"
    # C: 4/20 misattach; A (explicit only): 0; B (reply declaration only): 0? reply has no output -> 0
    assert r["arms"]["C"]["metrics"]["misattach_rate"] == 0.2
    assert r["arms"]["A"]["metrics"]["misattach_rate"] == 0.0
    # The evidence-gate adapter slot is empty in this version: it fails closed
    # with an explicit inconclusive verdict instead of computing local rules.
    assert r["verdict"]["verdict"] == "inconclusive"
    assert "本版未接入外部证据门适配器" in r["verdict"]["reason"]
    assert "AGENT PRELABEL" not in r["label"]["warning"]


def test_smoke_marks_prelabels_and_never_final(tmp_path):
    _cases(tmp_path, user=False)
    r = pe.run_attachment_experiment(tmp_path, smoke=True, out_dir=tmp_path / "smoke")
    assert r["final"] is False and r["label_source"] == "agent_prelabel_smoke"
    assert "NOT A FINAL" in r["label"]["warning"]


def test_anchor_regression_flags_regressed_fixed_case(tmp_path):
    path = tmp_path / "anchor.jsonl"
    rows = [
        {"case_id": "fixed_ok", "user_msg": "给我报告", "reply": "", "artifacts": [],
         "observed": [{"value": "attach"}], "user_label": "attach", "ever_fixed": True},
        {"case_id": "fixed_bad", "user_msg": "你好", "reply": "", "artifacts": [],
         "observed": [{"value": "attach"}], "user_label": "no_attach", "ever_fixed": True},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    report = pe.anchor_regression(tmp_path, path)
    assert report["ok"] is False and report["regressed"] == ["fixed_bad"]
