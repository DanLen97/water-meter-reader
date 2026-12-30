"""Local HTTP entry point. This slice is exclusively synthetic demo mode."""
from contextlib import asynccontextmanager
import os
import re
import unicodedata
from uuid import uuid4
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .store import Store
from .volume import parse_m3
from .security import check_request, configured_hosts, json_body


# Match ECMAScript String.prototype.trim() exactly, not Python str.strip()
# (notably U+FEFF is trimmed by the browser). Raw control characters and
# lone surrogate code points are still rejected.
_BROWSER_TRIM = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def check_meter_id(meter_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", meter_id):
        raise HTTPException(404, "Meter not found")


def validate_changes(data: object, *, create: bool) -> dict:
    allowed = {"name", "baseline_m3"}
    if (not isinstance(data, dict) or not data or data.keys() - allowed
            or (create and data.keys() != allowed)):
        raise HTTPException(422, "Expected name and baseline_m3 fields")
    changes = {}
    if "name" in data:
        name = data["name"]
        if (not isinstance(name, str)
                or any(unicodedata.category(char) in {"Cc", "Cs"} for char in name)):
            raise HTTPException(422, "Name must contain 1–100 characters without control characters")
        name = name.strip(_BROWSER_TRIM)
        if not 1 <= len(name) <= 100:
            raise HTTPException(422, "Name must contain 1–100 characters without control characters")
        changes["name"] = name
    if "baseline_m3" in data:
        try:
            changes["baseline_ml"] = parse_m3(data["baseline_m3"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return changes


def create_app(database: Path | str | None = None, *, web_dir: Path | None = None) -> FastAPI:
    store = Store(Path(database if database is not None else
                       os.environ.get("WMR_DATABASE", "data/reader.sqlite3")))

    web = web_dir if web_dir is not None else Path(__file__).resolve().parents[1] / 'web'
    explicit_hosts = configured_hosts(os.environ.get("WMR_ALLOWED_HOSTS", ""))

    @asynccontextmanager
    async def lifespan(_app):
        await run_in_threadpool(store.initialize)
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def private_network(request: Request, call_next):
        try:
            check_request(request, explicit_hosts)
        except HTTPException as exc:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    def asset(name: str, media_type: str):
        path = web / name
        if not path.is_file():
            raise HTTPException(503, "Workspace asset not installed")
        return FileResponse(path, media_type=media_type)

    @app.get("/")
    def workspace():
        return asset("index.html", "text/html")

    @app.get("/app.js")
    def javascript():
        return asset("app.js", "text/javascript")

    @app.get("/styles.css")
    def stylesheet():
        return asset("styles.css", "text/css")

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/meters")
    def meters():
        return {"meters": store.meters()}

    @app.get("/api/v1/meters/{meter_id}")
    def meter(meter_id: str):
        check_meter_id(meter_id)
        row = store.get(meter_id)
        if row is None:
            raise HTTPException(404, "Meter not found")
        return row

    @app.post("/api/v1/meters", status_code=201)
    async def create_meter(request: Request):
        changes = validate_changes(await json_body(request), create=True)
        try:
            return await run_in_threadpool(store.create, str(uuid4()), **changes)
        except OverflowError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.patch("/api/v1/meters/{meter_id}")
    async def update_meter(meter_id: str, request: Request):
        check_meter_id(meter_id)
        changes = validate_changes(await json_body(request), create=False)
        row = await run_in_threadpool(store.update, meter_id, changes)
        if row is None:
            raise HTTPException(404, "Meter not found")
        return row

    return app


app = create_app()
