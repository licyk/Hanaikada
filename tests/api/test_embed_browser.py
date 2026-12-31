"""Optional real-browser regression, including a packaged build.

Build the UI, install Playwright in the test environment, and run explicitly with
``python -m pytest -m live tests/api/test_embed_browser.py``. An existing Chromium
binary can be selected with ``HANAIKADA_TEST_BROWSER`` (a new isolated profile).
"""

import os
import secrets
from urllib.parse import quote

import pytest
from PIL import Image

from hanaikada import HanaikadaServer, ImageRoot

pytestmark = pytest.mark.live


def test_scoped_grid_cold_index_and_embedded_session(tmp_path):
    browser_api = pytest.importorskip("playwright.sync_api")
    playwright, expect = browser_api.sync_playwright, browser_api.expect
    roots = []
    for group, name in [("A", "A-one"), ("A", "A-two"), ("B", "B-one")]:
        directory = tmp_path / name
        directory.mkdir()
        Image.new("RGB", (32, 32), "red" if group == "A" else "blue").save(directory / f"{name}.png")
        roots.append(ImageRoot(directory, layout="custom", id=name, group=group))

    token = secrets.token_urlsafe(24)
    with HanaikadaServer(
        data_dir=tmp_path / "data",
        image_roots=roots,
        lock_image_roots=True,
        combined_view=True,
        access_token=token,
        port=0,
        settings={"index": {"scan_on_start": False, "watch_interval": 0}},
    ) as server:
        assert server.services is not None
        index = server.services.index
        with playwright() as pw:
            executable = os.environ.get("HANAIKADA_TEST_BROWSER")
            browser = pw.chromium.launch(headless=True, executable_path=executable)
            try:
                context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
                # Emulate an old manual login without touching any real profile or persistent state.
                context.add_init_script("if (!localStorage.getItem('hanaikada:token')) localStorage.setItem('hanaikada:token', 'prior-login')")
                a, b = context.new_page(), context.new_page()
                for page, group in [(a, "A"), (b, "B")]:
                    page.goto(f"{server.url}/?scope={group}#/search?token={quote(token, safe='')}")
                    expect(page.get_by_text("No images match")).to_be_visible(timeout=20000)
                    assert "token=" not in page.url
                    assert page.evaluate("localStorage.getItem('hanaikada:token') === 'prior-login'")
                    assert page.evaluate("sessionStorage.getItem('hanaikada:embedded-token') !== null")
                # The initial searches were empty. Completing a cold scan must refresh both views.
                for root in roots:
                    assert root.id is not None
                    assert index.queue_root(root.id)
                assert index.wait_idle(20)
                for page, names in [(a, ["A-one.png", "A-two.png"]), (b, ["B-one.png"])]:
                    expect(page.locator(".search-view [role=gridcell]")).to_have_count(len(names), timeout=20000)
                    for name in names:
                        item = page.locator(f'.search-view [title="{name}"]')
                        expect(item.locator("img.loaded")).to_be_visible(timeout=10000)
                expect(a.locator('.search-view [title="B-one.png"]')).to_have_count(0)
                expect(b.locator('.search-view [title="A-one.png"]')).to_have_count(0)
                a.locator('.search-view [title="A-one.png"]').dblclick()
                expect(a.get_by_role("dialog", name="A-one.png")).to_be_visible()
                expect(a.locator(".viewer img.image.loaded")).to_be_visible(timeout=10000)
                a.keyboard.press("Escape")
                expect(a.get_by_role("dialog", name="A-one.png")).to_have_count(0)
                # Independent navigation/reload of a second view uses its own session credential.
                b.reload()
                expect(b.locator('.search-view [title="B-one.png"] img.loaded')).to_be_visible(timeout=15000)
                assert "scope=B" in b.url and "token=" not in b.url
                # Removing the A mapping empties A without deleting any pictures or broadening its scope.
                server.replace_image_roots([roots[2]])
                expect(a.get_by_text("No images match")).to_be_visible(timeout=20000)
                expect(b.locator('.search-view [title="B-one.png"] img.loaded')).to_be_visible(timeout=10000)
                assert (tmp_path / "A-one" / "A-one.png").exists()
                a.close()
                b.reload()
                expect(b.locator('.search-view [title="B-one.png"] img.loaded')).to_be_visible(timeout=15000)
            finally:
                browser.close()
