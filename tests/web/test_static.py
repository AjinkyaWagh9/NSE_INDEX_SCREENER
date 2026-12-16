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


def test_ui_includes_pri_disclaimer_long_periods_tri_tab_and_aum_date_note():
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    admin_html = (STATIC / "admin.html").read_text(encoding="utf-8")
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    chart_js = (STATIC / "chart.js").read_text(encoding="utf-8")
    for p in ('"7Y"', '"10Y"', '"15Y"'):
        assert p in app_js
    assert "PRI (Price Return Index" in app_js
    assert "Monthly TRI" in app_js
    assert "AUM as of" in admin_html
    assert "AUM and monthly TRI data, not live index prices" in admin_html
    assert 'id="panelChart"' in admin_html and 'id="panelChart"' in index_html
    assert "50W EMA" in chart_js and "200W EMA" in chart_js
    assert "10 DMA" not in chart_js and "21 DMA" not in chart_js
    assert "style=" not in chart_js


def test_side_panel_has_valuation_section_and_admin_has_csv_upload():
    admin_html = (STATIC / "admin.html").read_text(encoding="utf-8")
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    chart_js = (STATIC / "chart.js").read_text(encoding="utf-8")
    assert 'id="panelValWrap"' in admin_html and 'id="panelValWrap"' in index_html
    assert "/api/valuation?id=" in chart_js
    assert 'id="valForm"' in admin_html and 'id="valFetchBtn"' in admin_html
    assert admin_html.count("<div") == admin_html.count("</div>")


def test_ui_includes_export_menu():
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    app_css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "/api/export" in app_js
    assert "Download CSV" in app_js
    assert "Download Excel" in app_js
    assert ".export-menu" in app_css


def test_ui_includes_weekly_ema_alerts_drawer_and_toasts():
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    alerts_js = (STATIC / "alerts_ui.js").read_text(encoding="utf-8")
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'id="alertsBtn"' in index_html
    assert 'id="alertsDrawer"' in index_html
    assert 'id="alertToasts"' in index_html
    assert index_html.count("<div") == index_html.count("</div>")
    assert "/api/alerts" in alerts_js
    assert "ema_alerts" in app_js
    assert "style=" not in alerts_js


def test_admin_uses_three_tab_shell_and_segregated_triggers():
    admin_html = (STATIC / "admin.html").read_text(encoding="utf-8")
    triggers_js = (STATIC / "triggers_ui.js").read_text(encoding="utf-8")
    assert 'id="adminNav"' in admin_html
    assert 'id="navTriggers"' in admin_html
    assert 'id="triggersMount"' in admin_html
    assert 'id="viewSetup"' in admin_html
    assert 'id="alertToasts"' not in admin_html
    assert admin_html.count("<div") == admin_html.count("</div>")
    assert "/api/triggers" in triggers_js
    assert "style=" not in triggers_js
