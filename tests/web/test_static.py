import re

from tests.web.conftest import REPO

STATIC = REPO / "web" / "static"
PAGES = ["index.html", "admin.html"]


def test_pages_have_no_inline_style_or_script():
    for name in PAGES:
        html = (STATIC / name).read_text(encoding="utf-8")
        assert "style=" not in html, f"{name} has a style attribute"
        assert "<style" not in html, f"{name} has a <style> block"
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S):
            assert 'src="' in m.group(1) and not m.group(2).strip(), f"{name} has an inline script"
        assert "cdn.tailwindcss.com" not in html


def test_pages_use_local_assets():
    for name in PAGES:
        html = (STATIC / name).read_text(encoding="utf-8")
        assert '<link rel="stylesheet" href="/static/app.css">' in html
        assert 'type="module"' in html


def test_js_never_uses_innerhtml():
    for js in STATIC.glob("*.js"):
        assert "innerHTML" not in js.read_text(encoding="utf-8"), f"{js.name} uses innerHTML"
