"""Browser smoke test. Opt-in: RUN_E2E=1 python3 -m pytest tests/e2e -q"""
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pytestmark = [pytest.mark.e2e,
              pytest.mark.skipif(os.environ.get("RUN_E2E") != "1", reason="set RUN_E2E=1 to run")]
playwright = pytest.importorskip("playwright.sync_api")

PW = "e2e test password 123"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    env = {k: os.environ[k] for k in ("PATH", "HOME", "PYTHONPATH") if k in os.environ}
    env.update({"ENV": "dev", "FAKE_FEED": "1", "DATA_DIR": str(data)})
    subprocess.run([sys.executable, "-c",
                    "from web.manage import main; import sys; "
                    f"sys.exit(main(['create-admin','e2e'], prompt=lambda: {PW!r}))"], env=env, check=True)
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "web.server:app", "--port", str(port)], env=env)
    base = f"http://localhost:{port}"
    try:
        for _ in range(50):
            if proc.poll() is not None:
                raise RuntimeError(f"server exited early with code {proc.returncode}")
            try:
                urllib.request.urlopen(base + "/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("server never became healthy at " + base)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _expected_401(text: str) -> bool:
    # /api/admin/me before sign-in returns 401 by design (admin page only).
    return "Failed to load resource" in text and "status of 401" in text


@pytest.fixture(params=[(1280, 900), (390, 844)], ids=["desktop", "phone"])
def page(request):
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_page(viewport={"width": request.param[0], "height": request.param[1]})
        errors = []
        pg.allow_401 = False   # set by the admin test only
        pg.on("console", lambda m: errors.append(m.text)
              if m.type == "error" and not (pg.allow_401 and _expected_401(m.text)) else None)
        pg.on("pageerror", lambda e: errors.append(str(e)))
        yield pg
        browser.close()
        assert errors == []


def test_public_page(server, page):
    page.goto(server + "/")
    page.wait_for_selector("tbody tr")
    assert page.locator("tbody tr").count() > 50
    first_before = page.locator("tbody tr").first.inner_text()
    page.click("th:has-text('Index')")
    assert (page.locator("tbody tr").first.inner_text() != first_before
            or page.locator("th:has-text('Index') .sort-icon").inner_text() != "")
    before = page.locator("tbody tr").count()
    page.fill("input[type=search]", "bank")
    assert 3 <= page.locator("tbody tr").count() < before
    assert page.locator("text=Largest ETFs").count() == 0


def test_admin_panel(server, page):
    page.allow_401 = True
    page.goto(server + "/admin")
    page.fill("#loginUser", "e2e")
    page.fill("#loginPass", PW)
    page.click("#loginBtn")
    page.wait_for_selector("#adminView:not([hidden])")
    page.wait_for_selector("tbody tr[data-id='NIFTY 50']")
    page.click("tbody tr[data-id='NIFTY 50']")
    panel = page.locator("#panel")
    panel.wait_for(state="visible")
    assert "SBI Nifty 50 ETF" in panel.inner_text()
    # The modal backdrop blocks real clicks on the table, so dispatch_event drives the
    # sort (and fill drives the search) to force a re-render behind the open panel.
    page.dispatch_event("th:has-text('5Y')", "click")
    before = page.locator("tbody tr").count()
    page.fill("input[type=search]", "midcap")
    page.wait_for_function(f"document.querySelectorAll('tbody tr').length !== {before}")
    assert page.locator("tbody tr").count() != before
    assert "SBI Nifty 50 ETF" in panel.inner_text()
    page.keyboard.press("Escape")
    panel.wait_for(state="hidden")
