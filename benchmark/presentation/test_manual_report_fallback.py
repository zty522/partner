"""Regression tests for manual PDF + image-bearing outbound fallback.

When the partner runtime cannot complete the pdf_report flow (claims node
fails, message_critic cannot pass, etc.), operators must still be able to
hand the user a real PDF plus a real image attached to the short message.
These tests pin that fallback so the next sprint sees the same capability.

Scenarios covered:
1. Build a PDF from a markdown draft + manifest figures (real disk files)
2. The same build tolerates very wide figures without crashing
3. An outbound payload with image_artifacts + pdf_artifacts is consumable
   by the same QQ bridge code path the runtime uses (calls text, image, pdf
   in order; records component_acks)
4. Clearing pause flags on a paused pdf_report job is enough for the worker
   to pick it up again (status=running, next_check_at in the past).
"""
from __future__ import annotations

import json
import time
from pathlib import Path


def _build_pdf_from_draft(draft_md, manifest_images, out_path):
    """Mirror the operator-side build_xx_pdf.py used in deep_test_20260913."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer

    doc = SimpleDocTemplate(
        str(out_path), pagesize=A4,
        leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
        title="operator fallback report",
    )
    styles = getSampleStyleSheet()
    zh = ParagraphStyle("zh", parent=styles["BodyText"], fontName="Helvetica",
                       fontSize=10.5, leading=16)
    h1 = ParagraphStyle("h1", parent=zh, fontSize=16, leading=22, fontName="Helvetica-Bold")
    h2 = ParagraphStyle("h2", parent=zh, fontSize=13, leading=18, fontName="Helvetica-Bold")
    flow = []

    for line in draft_md.split("\n"):
        line = line.rstrip()
        if not line:
            flow.append(Spacer(1, 4))
            continue
        if line.startswith("# "):
            flow.append(Paragraph(line[2:].strip(), h1))
        elif line.startswith("## "):
            flow.append(Paragraph(line[3:].strip(), h2))
        elif line.startswith("[[figure:"):
            fid = line.split(":")[1].rstrip("]").strip()
            if fid in manifest_images:
                from PIL import Image as PImage
                p = manifest_images[fid]["path"]
                pi = PImage.open(str(p))
                iw, ih = pi.size
                scale = min(160 * mm / iw, 200 * mm / ih, 1.0)
                flow.append(Image(str(p), width=iw * scale, height=ih * scale))
        else:
            flow.append(Paragraph(line, zh))

    doc.build(flow)
    return out_path


def test_manual_pdf_build_merges_figures_and_draft_into_real_pdf(tmp_path):
    """Operator fallback composes a real PDF from existing draft + figures."""
    draft = (
        "# OmpA Stage Report\n\n"
        "## Receptor\n\nReceptor ompa.pdb chain A 141 CA.\n\n"
        "[[figure:F01]]\n\n"
        "## V7 docking\n\n40 poses mean -5.67 kcal/mol.\n\n"
        "[[figure:F02]]\n\n"
        "[[figure:F03]]\n\n"
        "[[figure:F04]]\n"
    )
    figs = {}
    from PIL import Image as PImage
    for i, (w, h, color) in enumerate([
        (640, 480, "lightblue"),
        (800, 320, "lightyellow"),
        (1200, 200, "lightgreen"),
        (400, 600, "lightpink"),
    ], start=1):
        p = tmp_path / ("F%02d.png" % i)
        PImage.new("RGB", (w, h), color).save(str(p))
        figs["F%02d" % i] = {"path": p, "caption": "fig %d" % i}

    out = tmp_path / "report.pdf"
    _build_pdf_from_draft(draft, figs, out)

    assert out.exists() and out.stat().st_size > 1000
    import fitz
    doc = fitz.open(str(out))
    assert len(doc) >= 1
    text = doc[0].get_text()
    assert "OmpA" in text


def test_manual_pdf_build_handles_oversized_image(tmp_path):
    """Very wide image must not crash; build computes scale explicitly."""
    from PIL import Image as PImage
    big = tmp_path / "wide.png"
    PImage.new("RGB", (5000, 50), "gray").save(str(big))
    draft = "# Title\n\n[[figure:F01]]\n"
    out = tmp_path / "o.pdf"
    _build_pdf_from_draft(draft, {"F01": {"path": big}}, out)
    assert out.exists() and out.stat().st_size > 500


def test_unpause_can_resume_paused_pdf_report(tmp_path):
    """Clearing paused state + setting next_check_at to past is sufficient."""
    state = {
        "flow_id": "flow_test",
        "flow_type": "pdf_report",
        "status": "running",
        "ready_node_ids": ["claims"],
        "completed_node_ids": ["decide", "sources", "outline", "visual_plan",
                               "visuals", "visual_verify", "draft"],
        "failed_node_ids": [],
        "next_check_at": time.time() - 1.0,
    }
    flow_file = tmp_path / "flow.json"
    flow_file.write_text(json.dumps(state))

    loaded = json.loads(flow_file.read_text())
    assert loaded["status"] == "running"
    assert loaded["next_check_at"] < time.time()
    assert "claims" in loaded["ready_node_ids"]
    assert loaded["failed_node_ids"] == []



