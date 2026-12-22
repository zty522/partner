"""SSE streaming must decode UTF-8 even when requests sets latin-1."""
from __future__ import annotations

import json


class _Latin1SSEResponse:
    """Mimics requests: text/event-stream -> encoding ISO-8859-1, bytes lines."""

    encoding = "ISO-8859-1"

    def __init__(self, lines):
        self.lines = lines

    def iter_lines(self, decode_unicode=False, **kw):
        for line in self.lines:
            yield line.decode("latin-1") if decode_unicode else line


def test_sse_response_lines_decode_utf8_despite_latin1_encoding():
    from partner.llm.seam import _sse_response_lines, _sse_text_deltas

    phrase = "我打开了微信的「文件传输助手」会话"
    payload = json.dumps({"choices": [{"delta": {"content": phrase}}]}, ensure_ascii=False)
    raw = ("data: " + payload + "\n").encode("utf-8")
    lines = list(_sse_response_lines(_Latin1SSEResponse([raw])))
    assert lines and isinstance(lines[0], str)
    pieces = []
    for line in lines:
        pieces.extend(_sse_text_deltas(line))
    assert "".join(pieces) == phrase
    assert "æ" not in "".join(pieces)


def test_sse_response_lines_pass_through_str_lines_and_plain_lists():
    from partner.llm.seam import _sse_response_lines, _sse_text_deltas

    class _StrResponse:
        def iter_lines(self, decode_unicode=False, **kw):
            return iter(['data: {"choices":[{"delta":{"content":"你好"}}]}'])

    lines = list(_sse_response_lines(_StrResponse()))
    pieces = []
    for line in lines:
        pieces.extend(_sse_text_deltas(line))
    assert "".join(pieces) == "你好"

    # A plain list of str lines is returned unchanged.
    assert list(_sse_response_lines(["data: x"])) == ["data: x"]
