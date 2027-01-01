"""Run Hanaikada inside another application.

    from hanaikada import HanaikadaServer, ImageRoot

    server = HanaikadaServer(
        data_dir="./hanaikada-data",                            # database, thumbnails, and by default the settings
                                                                # (a relative folder is taken from the working directory)
        settings_path="./my-app/hanaikada.toml",                # put the settings file where you like
        image_roots=[ImageRoot("/srv/ComfyUI", layout="comfyui", name="ComfyUI", id="comfyui")],  # an id keeps tags when the folder moves
        lock_image_roots=True,                                  # the user cannot change them
        combined_view=True,                                     # Browse offers "All folders"
        port=0,                                                 # 0: any free port
        api_prefix="/images",                                   # keeps our routes out of yours
    )
    url = server.start()   # returns as soon as it is listening: http://127.0.0.1:54123/images
    ...
    server.stop()

``server.run()`` serves in the foreground instead. The object is also a context manager, and
``server.services`` exposes the library, the index and the settings for direct use.
"""

import hashlib
import logging
import socket
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from hanaikada.core.context import Services, build_services
from hanaikada.core.net.ports import PortUnavailableError, bind_first_free_port, is_loopback
from hanaikada.core.settings.models import LayoutName

logger = logging.getLogger(__name__)

START_TIMEOUT = 30.0


@dataclass(frozen=True)
class ImageRoot:
    """A folder of images the host application provides.

    ``layout`` says what the folder is: ``sd-webui``, ``comfyui`` or ``invokeai`` for an
    installation (or its output folder), ``custom`` for any folder. ``auto`` detects it. An
    explicit ``id`` stays stable across restarts; otherwise one is derived from the resolved path.
    ``index`` false makes the root browse-only.
    """

    path: str | Path
    layout: str = "auto"
    name: str | None = None
    id: str | None = None
    index: bool = True
    group: str | None = None

    def to_settings(self) -> dict[str, Any]:
        path = Path(self.path).expanduser().resolve()
        from hanaikada.core.library.service import default_root_name

        layout = self.layout
        if layout == "auto":
            from hanaikada.core.library.layouts import detect_layout

            layout = detect_layout(path)[0]
        return {
            "id": self.id or f"host-{hashlib.sha256(str(path).encode()).hexdigest()[:16]}",
            "name": self.name or default_root_name(path),
            "path": str(path),
            "layout": layout,
            "enabled": True,
            "index": self.index,
            "group": self.group,
        }


class HanaikadaServer:
    """The web UI and API, embedded in another program."""

    def __init__(
        self,
        *,
        data_dir: str | Path | None = None,
        settings_path: str | Path | None = None,
        image_roots: Iterable[ImageRoot | str | Path] | None = None,
        lock_image_roots: bool = False,
        combined_view: bool | None = None,
        host: str | None = None,
        port: int | None = None,
        strict_port: bool = False,
        api_prefix: str | None = None,
        public_base_url: str | None = None,
        open_browser: bool = False,
        access_token: str | None = None,
        host_origins: Iterable[str] | None = None,
        settings: dict[str, Any] | None = None,
        log_level: str = "warning",
    ) -> None:
        """
        ``data_dir`` holds the settings file, the database and the caches. ``settings_path`` puts
        the settings file somewhere else — your own configuration folder, for instance — while the
        database and caches stay in ``data_dir``.

        ``image_roots`` are folders of images, each with its own layout. With
        ``lock_image_roots`` they are fixed: the API refuses to add, change or remove a folder
        and the interface hides those actions.

        ``combined_view`` pins Browse's "All folders" entry, which lists every folder's output
        folders side by side: ``True`` offers it, ``False`` hides it, and ``None`` leaves the
        choice to the user (it is off by default). A pinned value shows locked in the settings.

        ``port`` is ``0`` for any free port, a number to ask for that one (moving up when it is
        taken, unless ``strict_port``), or ``None`` for the port in the settings.

        ``api_prefix`` moves the API, the socket and the web UI under one path, so they cannot
        collide with the host application's own routes.

        ``public_base_url`` is the trusted external URL of the UI, including any deployment
        path, when it sits behind a proxy. It does not change routing.

        ``settings`` pins any other setting, in the same shape as the settings file, for example
        ``{"index": {"watch_interval": 0}}``. Pinned values cannot be changed through the UI.
        """
        self.data_dir = Path(data_dir).expanduser() if data_dir else None
        self.settings_path = Path(settings_path).expanduser() if settings_path else None
        self.lock_image_roots = lock_image_roots
        self.api_prefix = api_prefix or ""
        self.public_base_url = public_base_url
        self.open_browser = open_browser
        self.strict_port = strict_port
        self._requested_port = port
        self._log_level = log_level

        roots = [r if isinstance(r, ImageRoot) else ImageRoot(r) for r in (image_roots or [])]
        overrides: dict[str, Any] = {k: dict(v) if isinstance(v, dict) else v for k, v in (settings or {}).items()}
        server_overrides: dict[str, Any] = dict(overrides.get("server") or {})
        if host is not None:
            server_overrides["host"] = host
        if access_token is not None:
            server_overrides["access_token"] = access_token
        if host_origins is not None:
            existing_origins = list(server_overrides.get("allowed_origins") or [])
            merged_origins = list(dict.fromkeys([*existing_origins, *(o.strip().rstrip("/") for o in host_origins if o and o.strip())]))
            server_overrides["allowed_origins"] = merged_origins
        server_overrides["open_browser"] = open_browser
        if server_overrides:
            overrides["server"] = server_overrides
        if combined_view is not None:
            overrides["library"] = {**(overrides.get("library") or {}), "combined_view": combined_view}
        # Locked roots are an override, so they cannot be edited or lost; unlocked ones are a
        # starting point the user may add to, so they are saved normally at start-up.
        if lock_image_roots:
            from hanaikada.core.library.service import validate_host_roots

            specs = validate_host_roots([r.to_settings() for r in roots])
            overrides["paths"] = {**(overrides.get("paths") or {}), "roots": [r.model_dump() for r in specs]}
        self._roots = roots
        self._overrides = overrides

        self.services: Services | None = None
        self._socket: socket.socket | None = None
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._url: str | None = None

    def replace_image_roots(self, image_roots: Iterable[ImageRoot | str | Path]) -> None:
        """Replace the entire locked, host-supplied library, without restarting the server.

        IDs stay stable across renames and moves. A removed root stops being tracked; its files
        are never deleted. An empty iterable means no roots. The caller owns discovery and grouping.
        """
        if not self.lock_image_roots:
            from hanaikada.core.errors import ConflictError

            raise ConflictError("Replacing host roots requires lock_image_roots=True")
        from hanaikada.core.library.service import validate_host_roots

        roots = [r if isinstance(r, ImageRoot) else ImageRoot(r) for r in image_roots]
        specs = validate_host_roots([r.to_settings() for r in roots])
        if self.services is not None:
            self.services.library.replace_host_roots(specs)
        self._roots = roots
        self._overrides["paths"] = {**(self._overrides.get("paths") or {}), "roots": [r.model_dump() for r in specs]}

    # -- lifecycle ----------------------------------------------------------

    def _build(self) -> Services:
        services = build_services(
            data_dir=self.data_dir,
            settings_path=self.settings_path,
            settings_overrides=self._overrides,
            roots_locked=self.lock_image_roots,
        )
        if self._roots and not self.lock_image_roots:
            self._seed_roots(services)
        return services

    def _seed_roots(self, services: Services) -> None:
        """Add the host's folders to the saved settings, keeping any the user added; a host root with its own id that
        moved is re-pointed."""
        from hanaikada.core.errors import HanaikadaError
        from hanaikada.core.library.models import RootCreate, RootUpdate

        existing = {r.id: r for r in services.library.list_roots()}
        known = {Path(r.path).resolve() for r in existing.values()}
        for root in self._roots:
            spec = root.to_settings()
            if Path(spec["path"]).resolve() in known:
                continue
            if root.id is not None and root.id in existing:
                # The host's root under its own id, at another folder now: re-pointed, so its rows and tags are kept.
                try:
                    services.library.update_root(root.id, RootUpdate(path=spec["path"], layout=spec["layout"]))
                    known.add(Path(spec["path"]).resolve())
                except HanaikadaError as e:
                    logger.warning("Could not move the image folder %s to %s: %s", root.id, spec["path"], e)
                continue
            try:
                services.library.add_root(RootCreate(name=spec["name"], path=spec["path"], layout=spec["layout"], index=spec["index"]), root_id=spec["id"])
                known.add(Path(spec["path"]).resolve())
            except HanaikadaError as e:
                logger.warning("Could not add the image folder %s: %s", spec["path"], e)

    def _bind(self, services: Services) -> socket.socket:
        server_settings = services.settings.settings.server
        host = server_settings.host
        port = server_settings.port if self._requested_port is None else self._requested_port
        if not is_loopback(host) and not server_settings.access_token:
            raise PortUnavailableError(f"Refusing to listen on {host} without an access token. Pass access_token=... to HanaikadaServer.")
        sock = bind_first_free_port(host, port, strict=self.strict_port or port == 0)
        return sock

    def _make_app(self, services: Services, port: int) -> Any:
        from hanaikada.api.app import create_app

        host = services.settings.settings.server.host
        return create_app(services, bound_host=host, bound_port=port, api_prefix=self.api_prefix, public_base_url=self.public_base_url)

    def start(self, timeout: float = START_TIMEOUT) -> str:
        """Start serving in a background thread and return the URL of the web UI."""
        import uvicorn

        if self._thread is not None:
            return self.url
        services = self._build()
        self.services = services
        try:
            self._socket = self._bind(services)
            port = self._socket.getsockname()[1]
            self._url = self._public_url(services.settings.settings.server.host, port)
            app = self._make_app(services, port)
            self._server = uvicorn.Server(uvicorn.Config(app=app, log_level=self._log_level, lifespan="on"))
            sock = self._socket
            self._thread = threading.Thread(target=lambda: self._server.run(sockets=[sock]), name="hanaikada", daemon=True)
            self._thread.start()
            self._wait_until_started(timeout)
        except BaseException:
            self.stop()
            raise
        if self.open_browser:
            import webbrowser

            threading.Timer(0.5, lambda: webbrowser.open(self._url or "")).start()
        logger.info("Hanaikada is running on %s", self._url)
        return self._url or ""

    def _wait_until_started(self, timeout: float) -> None:
        deadline = threading.Event()
        waited = 0.0
        while waited < timeout:
            if getattr(self._server, "started", False):
                return
            if self._thread is not None and not self._thread.is_alive():
                raise RuntimeError("The server stopped while starting; see the log for the reason.")
            deadline.wait(0.05)
            waited += 0.05
        raise TimeoutError(f"The server did not start within {timeout} seconds")

    def run(self) -> None:
        """Serve in the foreground until interrupted."""
        self.start()
        try:
            while self._thread is not None and self._thread.is_alive():
                self._thread.join(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self, timeout: float = 10.0) -> None:
        """Stop serving and release everything. Safe to call more than once."""
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
        self._server = None
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        if self.services is not None:
            self.services.close()
            self.services = None
        self._url = None

    # -- information --------------------------------------------------------

    @property
    def url(self) -> str:
        """Where the web UI is, once started."""
        if not self._url:
            raise RuntimeError("The server is not running; call start() first.")
        return self._url

    @property
    def port(self) -> int:
        return int(self.url.rsplit(":", 1)[1].split("/")[0])

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _public_url(self, host: str, port: int) -> str:
        from hanaikada.api.app import normalize_prefix

        shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        if ":" in shown and not shown.startswith("["):
            shown = f"[{shown}]"
        return f"http://{shown}:{port}{normalize_prefix(self.api_prefix)}"

    # typing.Self needs Python 3.11; this package supports 3.10.
    def __enter__(self) -> "HanaikadaServer":  # noqa: PYI034
        self.start()
        return self

    def __exit__(self, _type: type[BaseException] | None, _value: BaseException | None, _tb: TracebackType | None) -> None:
        self.stop()


def serve(block: bool = False, **options: Any) -> HanaikadaServer:
    """Start a server with ``HanaikadaServer`` options. With ``block`` it serves in the foreground.

    Returns the server, so a caller can read ``server.url`` and later ``server.stop()``.
    """
    server = HanaikadaServer(**options)
    if block:
        server.run()
    else:
        server.start()
    return server


__all__ = ["HanaikadaServer", "ImageRoot", "LayoutName", "serve"]
