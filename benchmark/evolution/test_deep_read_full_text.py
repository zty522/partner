import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from partner.events import local_learning


def _fake_model(ctx, *, purpose, prompt):
    if purpose == "literature_deep_read_chunk":
        return json.dumps({"points": [{"claim": "机制可用", "quote": "逐字片段"}],
                           "method_notes": ["分步校验"],
                           "limitations": ["样本小"]}), {"total_tokens": 10}
    return json.dumps({"method": "M", "mechanism": "K", "experiments": "E",
                       "findings": "F", "limitations": "L",
                       "transferable": ["T"]}), {"total_tokens": 10}


def _reading(path, text):
    return {"path": str(path), "text": text[:16000]}


def test_deep_read_long_source_segments_and_synthesis(tmp_path, monkeypatch):
    monkeypatch.setattr(local_learning, "call_model", _fake_model)
    monkeypatch.setattr(local_learning, "json_object", lambda raw: json.loads(raw))
    text = ("段落正文：该方法按步骤做证据校验，并记录失败原因。\n" * 4000)
    source = tmp_path / "paper.txt"
    source.write_text(text, encoding="utf-8")
    ctx = SimpleNamespace(workspace=str(tmp_path), working_dir=str(tmp_path))
    notes = local_learning._deep_read_full_text(ctx, [_reading(source, text)], question="q")
    key = str(source)
    assert key in notes
    assert notes[key]["full_chars"] == len(text)
    assert notes[key]["segments_read"] >= 2
    assert notes[key]["coverage_ratio"] > 0
    assert notes[key]["notes"]["method"] == "M"
    assert len(notes[key]["points"]) >= 1


def test_deep_read_skips_short_non_pdf_source(tmp_path, monkeypatch):
    monkeypatch.setattr(local_learning, "call_model", _fake_model)
    monkeypatch.setattr(local_learning, "json_object", lambda raw: json.loads(raw))
    source = tmp_path / "short.txt"
    source.write_text("brief note " * 100, encoding="utf-8")
    ctx = SimpleNamespace(workspace=str(tmp_path), working_dir=str(tmp_path))
    notes = local_learning._deep_read_full_text(ctx, [_reading(source, "brief note " * 100)])
    assert notes == {}


def test_deep_read_degrades_without_raising_when_model_fails(tmp_path, monkeypatch):
    def boom(ctx, *, purpose, prompt):
        raise RuntimeError("model down")

    monkeypatch.setattr(local_learning, "call_model", boom)
    monkeypatch.setattr(local_learning, "json_object", lambda raw: json.loads(raw))
    text = ("段落正文：该方法按步骤做证据校验。\n" * 4000)
    source = tmp_path / "paper.txt"
    source.write_text(text, encoding="utf-8")
    ctx = SimpleNamespace(workspace=str(tmp_path), working_dir=str(tmp_path))
    notes = local_learning._deep_read_full_text(ctx, [_reading(source, text)])
    key = str(source)
    assert key in notes
    assert notes[key]["segments_read"] == 0
    assert notes[key]["errors"]
