"""前端静态回归：编辑保存闭环、媒体路由安全、XSS 转义。

不启动浏览器；直接对 static/index.html 源码做约束断言，防止未来回归。
"""
import re
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(encoding="utf-8")


def test_no_path_traversal_media_reference():
    assert "/static/../" not in HTML
    assert "data/uploads/" not in HTML.replace("UPLOAD_DIR", "")


def test_upload_playback_uses_dedicated_api_route():
    assert "/api/uploads/" in HTML
    # 播放地址必须来自上传接口，而不是任意静态目录拼接
    assert "player').src = '/api/uploads/' + encodeURIComponent(file.name)" in HTML


def test_edit_button_collects_inputs_and_puts_segments():
    assert "$('applyEditBtn').onclick" in HTML
    assert "input[data-id]" in HTML
    assert "/segments" in HTML
    assert "'PUT'" in HTML


def test_segment_text_is_inserted_via_dom_not_string_html():
    # 时间段文本必须走 DOM 赋值，禁止把 seg.text 拼进 innerHTML
    assert "seg.text.replace" not in HTML
    assert "input.value = seg.text" in HTML
    assert "tdTime.textContent" in HTML
    # 旧的按引号替换的脆弱写法不得回归
    assert "&quot;') + '\" />" not in HTML


def test_escape_helper_covers_html_meta_characters():
    m = re.search(r"function escapeHtml\(value\)\s*\{(.*?)\n\}", HTML, re.S)
    assert m, "缺少 escapeHtml"
    body = m.group(1)
    for ch, ent in [("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;"), ("'", "&#39;")]:
        assert f"'{ch}': '{ent}'" in body or f"'{ch}':'{ent}'" in body or f'"{ch}": \'{ent}\'' in body, (
            f"未转义 {ch}"
        )


def _escape_like_browser(value: str) -> str:
    """与前端 escapeHtml 等价的纯 Python 实现，用于断言渲染结果不含可执行标记。"""
    table = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}
    return "".join(table.get(ch, ch) for ch in value)


def test_malicious_text_cannot_form_markup_in_render_path():
    """模拟含标签/引号的识别文本：即便走 innerHTML 也应被实体化；当前实现走 DOM 更安全。"""
    evil = '"><img src=x onerror=alert(1)>&lt;script&gt;alert(2)&lt;/script&gt;'
    escaped = _escape_like_browser(evil)
    assert "<img" not in escaped and "<script" not in escaped
    assert "&lt;img" in escaped  # 标签被实体化，无法作为标记解析
    assert "onerror=alert(1)" in escaped  # 仅作为纯文本保留，不构成属性
    # 渲染路径必须使用 DOM 赋值（textContent / input.value），从源头避免注入
    assert "seg.text.replace" not in HTML
    assert "input.value = seg.text" in HTML
    assert "tdTime.textContent" in HTML
