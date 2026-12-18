"""Routing for media requests: WeChat video/play requests need CUA."""
from partner.routing.cua_intent import detect_cua_request


def test_video_play_request_routes_to_cua() -> None:
    assert detect_cua_request("把微信文件传输助手里今天发的那个视频点开播放，截几张画面给我看；其他今天的视频也看一下") is True
    assert detect_cua_request("把excel打开截张图给我") is True
    assert detect_cua_request("看一下我电脑上登的微信的文件传输助手里面今天发的消息，有视频和文献啥的，都打开看看") is True


def test_non_cua_requests_stay_work() -> None:
    assert detect_cua_request("帮我总结一下这篇论文") is False
    assert detect_cua_request("今天有什么新闻") is False
    assert detect_cua_request("看看电脑上的 dsh 的 lung twin 的实验做的咋样了") is False
