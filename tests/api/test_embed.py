"""Embedding Hanaikada in another application: HanaikadaServer, locked roots, the route prefix, mounting."""

import socket
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hanaikada import HanaikadaServer, ImageRoot
from hanaikada.api.app import create_app, normalize_prefix
from hanaikada.core.context import build_services
from hanaikada.core.errors import ConflictError
from hanaikada.core.events.models import LibraryChangedEvent
from hanaikada.core.library.models import RootCreate, RootUpdate
from tests.conftest import make_webui


def get(url: str, timeout: float = 10.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


@pytest.fixture
def webui(tmp_path: Path) -> Path:
    return make_webui(tmp_path / "stable-diffusion-webui")


def test_start_serves_scans_and_stops(tmp_path, webui):
    server = HanaikadaServer(data_dir=tmp_path / "data", image_roots=[ImageRoot(webui, name="Forge")], port=0)
    url = server.start()
    try:
        assert url.startswith("http://127.0.0.1:") and server.running
        status, body = get(f"{url}/api/v1/library/roots")
        assert status == 200 and '"layout":"sd-webui"' in body.replace(" ", "") and '"name":"Forge"' in body.replace(" ", "")
        # The server's lifespan starts the scanner, which indexes the seeded root.
        assert server.services is not None and server.services.index.wait_idle(20)
        assert server.services.index.roots_summary()[0].images == 5
    finally:
        server.stop()
    assert not server.running


def test_stop_releases_the_port_and_is_repeatable(tmp_path):
    server = HanaikadaServer(data_dir=tmp_path / "data", port=0)
    server.start()
    port = server.port
    server.stop()
    server.stop()
    with pytest.raises(RuntimeError):
        _ = server.url
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))


def test_a_taken_port_moves_up_unless_strict(tmp_path):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        moved = HanaikadaServer(data_dir=tmp_path / "a", port=port)
        try:
            moved.start()
            assert moved.port != port
        finally:
            moved.stop()
        strict = HanaikadaServer(data_dir=tmp_path / "b", port=port, strict_port=True)
        with pytest.raises(Exception, match="strict|unavailable"):
            strict.start()
        strict.stop()


def test_pinned_settings_and_settings_path(tmp_path):
    config = tmp_path / "host" / "hanaikada.toml"
    config.parent.mkdir()
    with HanaikadaServer(data_dir=tmp_path / "data", settings_path=config, port=0, settings={"index": {"watch_interval": 0}}) as server:
        services = server.services
        assert services is not None
        services.settings.update({"index": {"watch_interval": 60, "prompt_tag_min_count": 3}})
        assert services.settings.settings.index.watch_interval == 0
        assert services.settings.settings.index.prompt_tag_min_count == 3
        assert config.is_file() and (tmp_path / "data" / "hanaikada.db").is_file()


@pytest.mark.parametrize("value", [True, False])
def test_combined_view_can_be_pinned(tmp_path, value):
    server = HanaikadaServer(data_dir=tmp_path / "data", port=0, combined_view=value, settings={"library": {"show_all_files": True}})
    services = server._build()
    try:
        services.settings.update({"library": {"combined_view": not value}})
        assert services.settings.settings.library.combined_view is value
        # Pinning it keeps the host's other library settings.
        assert services.settings.settings.library.show_all_files is True
        assert "library.combined_view" in services.settings.view().pinned
    finally:
        services.close()


def test_combined_view_is_left_to_the_user_by_default(tmp_path):
    services = HanaikadaServer(data_dir=tmp_path / "data", port=0)._build()
    try:
        assert services.settings.settings.library.combined_view is False
        assert "library.combined_view" not in services.settings.view().pinned
        services.settings.update({"library": {"combined_view": True}})
        assert services.settings.settings.library.combined_view is True
    finally:
        services.close()


def test_generic_folder_names_take_the_parent_name(tmp_path):
    core = tmp_path / "ComfyUI-portable" / "core"
    core.mkdir(parents=True)
    assert ImageRoot(core).to_settings()["name"] == "ComfyUI-portable"
    services = build_services(data_dir=tmp_path / "data", environ={})
    try:
        assert services.library.add_root(RootCreate(path=str(core))).name == "ComfyUI-portable"
    finally:
        services.close()


def test_locked_roots_cannot_be_changed(tmp_path, webui):
    with HanaikadaServer(data_dir=tmp_path / "data", image_roots=[ImageRoot(webui, layout="sd-webui")], lock_image_roots=True, port=0) as server:
        library = server.services.library
        root_id = library.list_roots()[0].id
        for call in (
            lambda: library.add_root(RootCreate(path=str(tmp_path), layout="custom")),
            lambda: library.update_root(root_id, RootUpdate(name="other")),
            lambda: library.remove_root(root_id),
        ):
            with pytest.raises(ConflictError, match="fixed by the application"):
                call()
        assert '"roots_locked":true' in get(f"{server.url}/api/v1/app/meta")[1].replace(" ", "")
        assert get(f"{server.url}/api/v1/library/roots/{root_id}/entries?path=outputs")[0] == 200


@pytest.mark.parametrize(("given", "expected"), [(None, ""), ("", ""), ("/images", "/images"), ("images", "/images"), ("/images/", "/images"), ("a/b", "/a/b")])
def test_prefix_is_normalized(given, expected):
    assert normalize_prefix(given) == expected


def test_everything_moves_under_the_prefix(tmp_path):
    services = build_services(data_dir=tmp_path / "data", environ={})
    app = create_app(services, bound_host="127.0.0.1", start_scanner=False, serve_ui=False, api_prefix="/images")
    try:
        with TestClient(app, base_url="http://localhost") as client:
            assert client.get("/images/api/v1/app/health").status_code == 200
            assert client.get("/images/api/v1/app/meta").json()["api_prefix"] == "/images"
            reply = client.get("/images/ws/socket.io/", params={"EIO": "4", "transport": "polling"})
            assert reply.status_code == 200 and reply.text.startswith("0{")
            assert client.get("/api/v1/app/health").status_code == 404
    finally:
        services.close()


@pytest.mark.parametrize("mount,prefix", [("", "/images"), ("/host", ""), ("/host", "/images")])
def test_mounted_api_security_and_socket(tmp_path, mount, prefix):
    services = build_services(data_dir=tmp_path / "data", environ={})
    services.settings.update({"server": {"access_token": "secret"}})
    child = create_app(services, bound_host="localhost", api_prefix=prefix, start_scanner=False, serve_ui=False)

    @asynccontextmanager
    async def lifespan(_app):
        async with child.router.lifespan_context(child):
            yield

    parent = FastAPI(lifespan=lifespan)
    parent.mount(mount or "/", child)
    base = mount + prefix
    try:
        with TestClient(parent, base_url="http://localhost") as client:
            assert client.get(f"{base}/api/v1/app/health").status_code == 200
            assert client.get(f"{base}/api/v1/settings").status_code == 401
            headers = {"Authorization": "Bearer secret"}
            assert client.get(f"{base}/api/v1/settings", headers=headers).status_code == 200
            assert client.patch(f"{base}/api/v1/settings", json={}, headers={**headers, "Origin": "https://elsewhere.example"}).status_code == 403
            with client.websocket_connect(f"ws://localhost{base}/ws/socket.io/?EIO=4&transport=websocket", headers={**headers, "Upgrade": "websocket"}) as ws:
                assert ws.receive_text().startswith('0{"sid":')
                ws.send_text("40")
                assert ws.receive_text().startswith("40")
                services.events.publish(LibraryChangedEvent(root_id="r", rel_path="day"))
                message = ws.receive_text()
                assert message.startswith('42["library_changed",') and '"root_id":"r"' in message
    finally:
        services.close()


def test_mounted_ui_is_served(tmp_path, monkeypatch):
    from hanaikada.api import app as app_module

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script src="./assets/app.js"></script>')
    (dist / "assets" / "app.js").write_text("window.loaded = true;")
    monkeypatch.setattr(app_module, "web_dist_dir", lambda: dist)
    services = build_services(data_dir=tmp_path / "data", environ={})
    try:
        app = create_app(services, bound_host="127.0.0.1", start_scanner=False)
        with TestClient(app, base_url="http://localhost") as client:
            index = client.get("/", headers={"accept": "text/html"})
            assert index.text.startswith("<script") and index.headers["cache-control"] == "no-cache"
            asset = client.get("/assets/app.js")
            assert asset.text == "window.loaded = true;" and "immutable" in asset.headers["cache-control"]
            assert client.get("/some/deep/link", headers={"accept": "text/html"}).text.startswith("<script")
            assert client.get("/missing.js").status_code == 404
    finally:
        services.close()


def test_dynamic_locked_roots_preserve_files_and_scope_views(tmp_path):
    import httpx

    from hanaikada.core.events.models import RootsChangedEvent
    from hanaikada.core.index.models import SearchQuery
    from tests.helpers import INFOTEXT, write_png

    a, b, c = (tmp_path / name for name in ("a", "b", "c"))
    for directory in (a, b, c):
        directory.mkdir()
        write_png(directory / "image.png", {"parameters": INFOTEXT})
    first = ImageRoot(a, id="a", name="first", group="one")
    second = ImageRoot(b, id="b", group="one")
    third = ImageRoot(c, id="c", group="two")
    server = HanaikadaServer(data_dir=tmp_path / "data", lock_image_roots=True, combined_view=True, port=0, access_token="secret")
    server.replace_image_roots([first, third])
    with server:
        services = server.services
        assert services is not None
        assert services.index.wait_idle(20)
        events = []
        services.events.subscribe(events.append)
        with httpx.Client(base_url=server.url, trust_env=False, headers={"Authorization": "Bearer secret"}) as client:
            assert client.get("/api/v1/library/roots").status_code == 200
            assert client.get("/api/v1/library/roots", params={"group": "one"}).json()[0]["id"] == "a"
            server.replace_image_roots([first, second, third])
            assert services.index.wait_idle(20)
            assert [r["id"] for r in client.get("/api/v1/library/roots", params={"group": "one"}).json()] == ["a", "b"]
            assert len(client.get("/api/v1/library/combined/entries", params={"group": "one"}).json()["folders"]) == 2
            assert client.post("/api/v1/search", params={"group": "one"}, json={}).json()["total"] == 2
            assert client.post("/api/v1/search", params={"group": "one"}, json={"root_ids": ["c"]}).json()["total"] == 0
            assert client.get("/api/v1/search/stats", params={"group": "one"}).json()["total"] == 2
            assert client.get("/api/v1/search/stats", params={"group": "absent"}).json()["total"] == 0
            assert client.post("/api/v1/search/facets", params={"group": "absent"}, json={}).json()["platforms"] == []
            assert client.get("/api/v1/tags", params={"group": "one", "type": "model"}).json()[0]["count"] == 2
            assert client.get("/api/v1/tags", params={"group": "absent", "type": "model"}).json() == []
            assert client.get("/api/v1/library/roots", params={"group": "absent"}).json() == []
            assert client.post("/api/v1/search", params={"group": "absent"}, json={}).json()["total"] == 0

            image_id = services.index.search(SearchQuery(root_ids=["a"])).items[0].id
            renamed = ImageRoot(a, id="a", name="renamed", group="one")
            server.replace_image_roots([renamed, second, third])
            assert services.index.search(SearchQuery(root_ids=["a"])).items[0].id == image_id
            assert client.get("/api/v1/library/roots", params={"group": "one"}).json()[0]["name"] == "renamed"
            moved = tmp_path / "moved"
            a.rename(moved)
            server.replace_image_roots([ImageRoot(moved, id="a", name="renamed", group="one"), third])
            assert services.index.wait_idle(20)
            assert services.index.search(SearchQuery(root_ids=["a"])).items[0].id == image_id
            assert services.index.search(SearchQuery(root_ids=["b"])).items == []
            assert (b / "image.png").is_file()
            assert client.delete("/api/v1/library/roots/a").status_code == 409
            server.replace_image_roots([third])
            assert (moved / "image.png").is_file()
            assert client.get("/api/v1/library/roots", params={"group": "one"}).json() == []
            assert client.post("/api/v1/search", params={"group": "one"}, json={}).json()["total"] == 0
            assert client.post("/api/v1/search", json={}).json()["total"] == 1
            server.replace_image_roots([])
            assert client.post("/api/v1/search", json={}).json()["total"] == 0
        assert sum(isinstance(e, RootsChangedEvent) for e in events) == 5
        assert (c / "image.png").is_file()
        assert not services.settings.path.exists()


def test_dynamic_roots_require_locked_and_reject_duplicate_ids(tmp_path):
    from hanaikada.core.errors import ValidationError

    with pytest.raises(ConflictError):
        HanaikadaServer(data_dir=tmp_path).replace_image_roots([])
    server = HanaikadaServer(data_dir=tmp_path, lock_image_roots=True)
    with pytest.raises(ValidationError, match="distinct"):
        server.replace_image_roots([ImageRoot(tmp_path, id="same"), ImageRoot(tmp_path, id="same")])
    assert server.services is None


def test_replacing_during_scan_cannot_restore_removed_root(tmp_path):
    import threading

    from hanaikada.core.events.models import ScanStartedEvent
    from hanaikada.core.index.models import SearchQuery
    from tests.helpers import INFOTEXT, write_png

    root = tmp_path / "images"
    root.mkdir()
    for i in range(60):
        write_png(root / f"{i}.png", {"parameters": INFOTEXT})
    server = HanaikadaServer(
        data_dir=tmp_path / "data", image_roots=[ImageRoot(root, id="r")], lock_image_roots=True, port=0, settings={"index": {"scan_on_start": False, "watch_interval": 0}}
    )
    with server:
        services = server.services
        assert services is not None
        started = threading.Event()
        services.events.subscribe(lambda event: started.set() if isinstance(event, ScanStartedEvent) else None)
        assert services.index.queue_root("r")
        assert started.wait(5)
        server.replace_image_roots([])
        assert services.index.wait_idle(10)
        assert services.index.search(SearchQuery(include_missing=True)).items == []
        assert services.index.roots_summary() == []
        assert len(list(root.glob("*.png"))) == 60


def test_new_output_folders_are_watched_after_tracking_an_empty_install(tmp_path):
    from hanaikada.core.index.models import SearchQuery
    from tests.helpers import INFOTEXT, write_png

    core = tmp_path / "comfy"
    core.mkdir()
    (core / "main.py").touch()
    (core / "folder_paths.py").touch()
    write_png(core / "source-preview.png", {"parameters": INFOTEXT})
    with HanaikadaServer(data_dir=tmp_path / "data", image_roots=[ImageRoot(core, id="r", layout="comfyui")], lock_image_roots=True, port=0) as server:
        services = server.services
        assert services is not None and services.index.wait_idle(10)
        assert services.index.search(SearchQuery()).items == []
        (core / "output").mkdir()
        write_png(core / "output" / "generated.png", {"parameters": INFOTEXT})
        # The layout plan is cached for 30 seconds; expire it without making the test wait.
        services.library.forget_plans()
        services.index.scanner.watch()
        assert services.index.wait_idle(10)
        assert [row.name for row in services.index.search(SearchQuery()).items] == ["generated.png"]


def test_host_origins_exposed_in_app_meta(tmp_path):
    import httpx

    origins = ["http://tauri.localhost", "tauri://localhost"]
    with HanaikadaServer(data_dir=tmp_path / "data", host_origins=origins, port=0) as server, httpx.Client(base_url=server.url, trust_env=False) as client:
        meta = client.get("/api/v1/app/meta").json()
        assert meta["host_origins"] == origins
