"""P2-D3 下载源 hash 绑定补丁回归测试（2026-11-04）。

补丁：record_local_ideas 将 source_retrieve 实际下载且文件存在的来源
现场计算 source_sha256/excerpt_sha256，构造合法 row 并入 readings，
使"引用下载源"的想法可绑定不可变证据。守卫语义不变：文件必须真实存在、
hash 必须真实计算、幻觉路径与无 hash 引用一律拒绝。
"""
import hashlib
from pathlib import Path
import pytest

from partner.events.local_learning import _attach_source_evidence


def _dl_row(path, text, raw=None):
    raw = raw if raw is not None else text.encode("utf-8")
    return {
        "path": str(path),
        "text": text,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "excerpt_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def test_download_source_row_binds_immutable_hash(tmp_path):
    """补丁成功路径：下载源 row（带真实 hash）→ 引用该路径绑定证据通过。"""
    p = tmp_path / "source.txt"
    p.write_text("actual downloaded arxiv content about agentic perception")
    row = _dl_row(p, "actual downloaded arxiv content about agentic perception")
    ideas = [{"title": "t", "source_basis": [str(p)]}]
    out = _attach_source_evidence(ideas, [row], {})
    ev = out[0]["source_evidence"]
    assert len(ev) == 1
    assert ev[0]["path"] == str(p)
    assert ev[0]["source_sha256"] == row["source_sha256"]
    assert ev[0]["excerpt_sha256"] == row["excerpt_sha256"]
    # 无机制 claims 时以原文 excerpt 兜底为可追溯 quote
    assert ev[0]["quote_spans"][0]["quote_id"] == "excerpt"


def test_url_reference_resolves_via_url_to_path_mapping(tmp_path):
    """LLM 引用下载源 URL（arxiv 链接）→ url_to_path 映射到 text_path 行绑定。"""
    p = tmp_path / "source.txt"
    p.write_text("content")
    row = _dl_row(p, "content")
    ideas = [{"title": "t", "source_basis": ["https://arxiv.org/abs/2608.10628v1"]}]
    out = _attach_source_evidence(
        ideas, [row], {},
        url_to_path={"https://arxiv.org/abs/2608.10628v1": str(p)})
    ev = out[0]["source_evidence"]
    assert ev[0]["path"] == "https://arxiv.org/abs/2608.10628v1"
    assert ev[0]["source_sha256"] == row["source_sha256"]


def test_hallucinated_path_still_rejected(tmp_path):
    """守卫①不破（对应 job_4b55db 实证）：不在 readings 亦无 URL 映射的路径仍被拒。"""
    p = tmp_path / "source.txt"
    p.write_text("content")
    row = _dl_row(p, "content")
    ideas = [{"title": "t", "source_basis": ["~/partner_workspace/state/event_runtime/work/job_4b55db6262e409c/source.txt"]}]
    with pytest.raises(ValueError):
        _attach_source_evidence(ideas, [row], {})


def test_unverified_row_without_hash_still_rejected(tmp_path):
    """守卫②不破（对应 job_01220702 实证）：无 source_sha256/excerpt_sha256 的引用仍被拒。"""
    p = tmp_path / "source.txt"
    p.write_text("content")
    row = {"path": str(p), "text": "content"}  # 无 hash
    ideas = [{"title": "t", "source_basis": [str(p)]}]
    with pytest.raises(ValueError, match="lacks immutable hash"):
        _attach_source_evidence(ideas, [row], {})


def test_patch_guard_remains_in_source():
    """补丁防回滚：record_local_ideas 必须保留下载源 hash 绑定逻辑。"""
    import partner.events.local_learning as ll
    src = open(ll.__file__, encoding="utf-8").read()
    assert "P2-D3 实证补全" in src
    assert "_retrieved_rows" in src
    assert "source_sha256" in src and "excerpt_sha256" in src
    # 文件必须真实存在才构造（守卫语义）
    assert "is_file()" in src

