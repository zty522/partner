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
