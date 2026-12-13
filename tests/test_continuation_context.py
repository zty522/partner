"""Continuation rounds keep root attachments and visible project context."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path


def test_root_attachments_cross_jobs(tmp_path):
    from partner.runtime.worker_iteration import _root_attachments

    jobs = tmp_path / "state/application/jobs"
    jobs.mkdir(parents=True)
    (jobs / "job_1.json").write_text(json.dumps({
        "root_event_id": "root_x", "attachments": [{"path": "/tmp/report.docx"}]}))
    (jobs / "job_2.json").write_text(json.dumps({
        "root_event_id": "root_y", "attachments": [{"path": "/tmp/other.docx"}]}))
    rows = _root_attachments(tmp_path, "root_x", [])
    assert [row["path"] for row in rows] == ["/tmp/report.docx"]


def test_attachment_excerpt_docx_and_text(tmp_path):
    from partner.runtime.worker_iteration import _attachment_excerpt

    txt = tmp_path / "notes.txt"
    txt.write_text("多物理场耦合超声演化模型", encoding="utf-8")
    assert "多物理场耦合" in _attachment_excerpt(txt)

    docx = tmp_path / "proposal.docx"
    with zipfile.ZipFile(docx, "w") as archive:
        archive.writestr("word/document.xml",
                         "<w:document><w:body><w:p><w:r><w:t>超声弹性成像</w:t></w:r></w:p></w:body></w:document>")
    assert "超声弹性成像" in _attachment_excerpt(docx)


def test_admissible_source_rows_rejects_off_topic_and_keeps_user_sources():
    from partner.events.research.active_learning import _admissible_source_rows

    sources = [
        {"url": "https://arxiv.org/abs/1", "title": "Ultrasound elastography inverse problem"},
        {"url": "https://arxiv.org/abs/2", "title": "LaFeAsO magnetic interactions"},
        {"url": "https://user.example/paper", "title": "Unrelated but user requested",
         "user_requested": True},
    ]
    kept, rejected = _admissible_source_rows(
        sources, {"ultrasound", "elastography", "inverse", "problem"})
    assert [row["url"] for row in kept] == ["https://arxiv.org/abs/1", "https://user.example/paper"]
    assert [row["url"] for row in rejected] == ["https://arxiv.org/abs/2"]
    # Chinese-only gate must not reject English papers (avoid cross-lingual false positives)
    kept2, rejected2 = _admissible_source_rows(sources, {"超声", "弹性成像"})
    assert len(kept2) == 3 and rejected2 == []


def test_queries_from_project_scope_uses_adapter_and_parses_json():
    from partner.events.research.active_learning import _queries_from_project_scope

    class Adapter:
        def __init__(self): self.prompt = ""
        def execute_task(self, prompt):
            self.prompt = prompt
            return '{"queries": ["ultrasound elastography", "inverse problem elasticity", "4D ultrasound cardiac"]}'

    adapter = Adapter()
    rows = _queries_from_project_scope(adapter, "研究超声弹性成像", "项目书：超声、生物力学、逆问题")
    assert rows == ["ultrasound elastography", "inverse problem elasticity", "4D ultrasound cardiac"]
    assert "项目书摘要" in adapter.prompt
    assert _queries_from_project_scope(adapter, "research", "") == []
    # A CJK request can supply the scope even when no attachment excerpt exists.
    assert _queries_from_project_scope(adapter, "研究超声弹性成像", "") == [
        "ultrasound elastography", "inverse problem elasticity", "4D ultrasound cardiac"]


def test_crossref_fallback_parses_real_metadata(monkeypatch):
    import io
    import json
    import urllib.request

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            return json.dumps({"message": {"items": [{
                "DOI": "10.1234/abc",
                "title": ["Ultrasound elastography inverse problem"],
                "abstract": "<jats:p>tissue elasticity</jats:p>",
                "published": {"date-parts": [[2024]]},
            }]}}).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Response())
    from partner.events.research.active_learning import _crossref_fallback_rows

    rows, stats = _crossref_fallback_rows(["ultrasound elastography"],
                                          {"ultrasound", "elastography"})
    assert rows and rows[0]["url"] == "https://doi.org/10.1234/abc"
    assert rows[0]["published"] == "2024"
    assert "tissue elasticity" in rows[0]["snippet"]
    assert stats["crossref_kept"] == 1


def test_noise_query_tokens_are_rejected():
    from partner.events.research.active_learning import _looks_like_noise_token

    assert _looks_like_noise_token("f7eaacc0b28441d")
    assert _looks_like_noise_token("/ws/state/input_consumption.json")
    assert _looks_like_noise_token("job_adc9739177534623")
    assert not _looks_like_noise_token("ultrasound elastography")
