from __future__ import annotations

from partner.events.research.active_learning import needs_external_retrieval


def test_local_file_tasks_do_not_trigger_external_retrieval() -> None:
    assert not needs_external_retrieval("读取工作区根目录，列出前 5 个条目，并用一句话总结。")
    assert not needs_external_retrieval("把 README 读一遍，然后总结三点")
    assert not needs_external_retrieval("查看最近的日志文件，统计错误数")
    assert not needs_external_retrieval("")


def test_explicit_research_intent_triggers_external_retrieval() -> None:
    assert needs_external_retrieval("调研 transformer 长上下文的代表性论文")
    assert needs_external_retrieval("帮我检索 arXiv 上关于 agent memory 的论文")
    assert needs_external_retrieval("找一些关于 RSI 的资料")
    assert needs_external_retrieval("精读这篇文献并给出方法对比")


def test_explicit_local_directory_scopes_retrieval_without_web_calls(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from partner.events.research import active_learning as module

    ws = tmp_path / "ws"
    (ws / "papers").mkdir(parents=True)
    (ws / "papers" / "p1.md").write_text("# Paper A\n\nfinding 38%", encoding="utf-8")
    ctx = SimpleNamespace(adapter=object(), workspace=str(ws), working_dir=str(ws),
                          job_id="job_local_scope", request="")

    def _boom(*args, **kwargs):
        raise AssertionError("external retrieval must not run for explicit local sources")

    monkeypatch.setattr(module, "_arxiv_search", _boom)
    monkeypatch.setattr(module, "_openalex_search", _boom)
    monkeypatch.setattr(module, "expand_queries", _boom)
    value = module.source_retrieve(ctx, {
        "request": "阅读工作区 papers/ 目录下的全部论文，写 report.md 做对比",
        "queries": ["ignored"],
    })
    assert value["ok"] is True
    semantic = value["semantic_output"]
    assert semantic["skipped"] is True
    assert semantic["sources"] == []
    assert semantic["local_sources"][0]["path"] == "papers"
    assert semantic["local_sources"][0]["count"] == 1
    assert "未发起外部检索" in value["summary"]


def test_external_request_with_local_dir_still_fetches(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from partner.events.research import active_learning as module

    ws = tmp_path / "ws"
    (ws / "papers").mkdir(parents=True)
    (ws / "papers" / "p1.md").write_text("# Paper A", encoding="utf-8")
    ctx = SimpleNamespace(adapter=object(), workspace=str(ws), working_dir=str(ws),
                          job_id="job_external_scope", request="")
    calls = []

    def _search(query, max_results=5):
        calls.append(query)
        return []

    monkeypatch.setattr(module, "_arxiv_search", _search)
    monkeypatch.setattr(module, "_openalex_search", _search)
    value = module.source_retrieve(ctx, {
        "request": "检索并调研 papers/ 方向的最新外部论文（arxiv 上的新工作）",
    })
    assert calls, "external intent must still reach the search providers"
    assert not value["semantic_output"].get("skipped")


def test_negated_external_request_stays_local(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from partner.events.research import active_learning as module

    ws = tmp_path / "ws"
    (ws / "external").mkdir(parents=True)
    (ws / "external" / ".keep").write_text("", encoding="utf-8")
    ctx = SimpleNamespace(adapter=object(), workspace=str(ws), working_dir=str(ws),
                          job_id="job_negated", request="")

    def _boom(*args, **kwargs):
        raise AssertionError("negated external request must not fetch")

    monkeypatch.setattr(module, "_arxiv_search", _boom)
    monkeypatch.setattr(module, "_openalex_search", _boom)
    value = module.source_retrieve(ctx, {
        "request": "这是工作区内的文件任务：只处理工作区里的文件，不要做外部检索或文献调研。"
                   "阅读 external/ 里的论文并写 report.md。",
    })
    assert value["semantic_output"]["skipped"] is True
