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
