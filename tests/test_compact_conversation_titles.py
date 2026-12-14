import json

from partner.web import chat


def test_titles_accept_only_compact_final_and_respect_manual_rename(tmp_path, monkeypatch):
    cid = 'conv_123456789abc'
    msg = '写一个递归代码给我看'
    p = chat._conversation_path(tmp_path, cid)
    chat._write(p, chat._new_conversation(tmp_path, cid, msg))
    monkeypatch.setattr('partner.adapters.direct_api.chat', lambda *a, **k: '我们需要回答用户。需要生成简短中文标题。')
    chat._summarize_title(tmp_path, cid, msg)
    assert json.loads(p.read_text())['title'] == '递归代码'
    monkeypatch.setattr('partner.adapters.direct_api.chat', lambda *a, **k: '{"title":"递归示例"}')
    chat._summarize_title(tmp_path, cid, msg)
    assert json.loads(p.read_text())['title'] == '递归示例'
    chat.update_title(tmp_path, cid, '我的笔记')
    chat._summarize_title(tmp_path, cid, msg)
    assert json.loads(p.read_text())['title'] == '我的笔记'
