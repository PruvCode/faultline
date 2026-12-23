"""Local HTTP server: JSON API plus the built dashboard.

It binds to loopback. The Host header is checked so that a web page cannot reach
it through DNS rebinding, and writes need a custom header, which browsers do not
let other origins send without a CORS preflight that is never granted.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import webbrowser
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response

from .. import __version__
from ..core.config import FaultlineConfig
from ..core.errors import (
    AmbiguousReferenceError,
    ConfigError,
    FaultlineError,
    LimitExceededError,
    NotFoundError,
    PermissionDeniedError,
)  # fmt: skip
from ..storage.store import Store
from .routes import build_router

STATIC = Path(__file__).parent / "static"
MAX_BODY = 4 * 1024 * 1024
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
_STATUS: list[tuple[type[FaultlineError], int]] = [
    (NotFoundError, 404), (AmbiguousReferenceError, 409), (PermissionDeniedError, 403), (LimitExceededError, 422),
    (ConfigError, 422), (FaultlineError, 400),
]  # fmt: skip


def _error(status: int, code: str, message: str, hint: str | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "hint": hint}}, status)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def create_app(
    cfg: FaultlineConfig,
    store: Store,
    *,
    token: str | None = None,
    remote: bool = False,
    address: tuple[str, int] = ("127.0.0.1", 4400),
) -> FastAPI:
    app = FastAPI(
        title="FAULTLINE", version=__version__, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json"
    )

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await _check(request) or await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    async def _check(request: Request) -> Response | None:
        host = request.headers.get("host", "")
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if not remote and not is_loopback(name) and name != "testserver":
            return _error(
                403, "host_not_allowed", "This server only answers requests addressed to this machine."
            )
        if token is not None and request.url.path.startswith("/api"):
            given = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(given.encode(), token.encode()):
                return _error(401, "unauthorized", "A valid token is required.")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("x-faultline-client") != "1":
                return _error(
                    403, "missing_client_header", "Changes require the header X-Faultline-Client: 1."
                )
            if request.method == "POST" and not request.headers.get("content-type", "").startswith(
                "application/json"
            ):
                return _error(415, "unsupported_media_type", "Send application/json.")
            size = 0
            chunks = []
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BODY:
                    return _error(413, "too_large", f"Request bodies are limited to {MAX_BODY} bytes.")
                chunks.append(chunk)
            request._body = b"".join(chunks)  # noqa: SLF001 - lets the route read it again
        return None

    @app.exception_handler(FaultlineError)
    async def known(_: Request, e: FaultlineError) -> JSONResponse:
        return _error(next(s for t, s in _STATUS if isinstance(e, t)), e.code, e.message, e.hint)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, e: RequestValidationError) -> JSONResponse:
        first = e.errors()[0]
        return _error(422, "invalid_request", f"{'.'.join(map(str, first['loc'][1:]))}: {first['msg']}")

    @app.exception_handler(Exception)
    async def unknown(_: Request, e: Exception) -> JSONResponse:
        return _error(500, "internal", f"Unexpected {type(e).__name__}. The server log has details.")

    settings = {"host": address[0], "port": address[1], "remote": remote}
    app.include_router(build_router(cfg, store, settings), prefix="/api")

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
    def no_route(rest: str) -> JSONResponse:
        return _error(404, "not_found", f"There is no API route /api/{rest}.")

    @app.get("/{path:path}", include_in_schema=False)
    def dashboard(path: str) -> Response:
        index = STATIC / "index.html"
        if not index.exists():
            return Response(
                "The dashboard has not been built. Run scripts/build_web.sh, then restart.\nThe API is under /api.\n",
                503,
                media_type="text/plain",
            )
        target = (STATIC / path).resolve()
        if path and target.is_relative_to(STATIC.resolve()) and target.is_file():
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(target, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def run_server(
    cfg: FaultlineConfig, store: Store, *, host: str, port: int, allow_remote: bool, open_browser: bool
) -> None:
    import socket

    import uvicorn

    token = os.environ.get("FAULTLINE_TOKEN") or None
    if not is_loopback(host):
        if not allow_remote:
            raise PermissionDeniedError(
                f"{host} is reachable from other machines.",
                hint="Traces can hold sensitive data. If you mean it, add --allow-remote and set FAULTLINE_TOKEN.",
            )
        if not token:
            raise PermissionDeniedError(
                "Remote access needs a token.", hint="Set FAULTLINE_TOKEN to a long random value."
            )
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        if s.connect_ex((host if host != "0.0.0.0" else "127.0.0.1", port)) == 0:  # noqa: S104 - comparison only
            raise ConfigError(
                f"Port {port} is already in use.", hint=f"Try: faultline serve --port {port + 1}"
            )
    store.recover()
    url = f"http://{'127.0.0.1' if host == 'localhost' else host}:{port}"
    print(
        f"FAULTLINE {__version__}  {url}\nData: {store.home}   Project: {store.project}\nPress Ctrl+C to stop.",
        flush=True,
    )
    if open_browser:
        webbrowser.open(url)
    app: Any = create_app(cfg, store, token=token, remote=not is_loopback(host), address=(host, port))
    uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False)
