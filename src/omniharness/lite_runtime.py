"""Zero-Docker 60-second Lite Mode runtime for instant local onboarding.

Launches OmniHarness in a single local process with:
- Automatic SQLite database + secret initialization + loopback ``local_auto`` binding.
- Embedded background ``Worker`` managed cleanly by FastAPI lifespan.
- Pre-seeded offline Mock model so a first-time user can immediately test
  streaming, host deterministic verification, and ``.omnirun.json`` receipts.
- Optional governed read-only local workspace outline/read + PEP 578 ``sandbox_calc``.

Epistemic honesty boundary:
Lite Mode explicitly reports ``runtime_profile="lite"`` and
``isolation_tier="lite_local_process"``; it does NOT claim PostgreSQL checkpoint
fencing or OpenSandbox container isolation (use Hardened Docker Mode for those).
"""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .api import COOKIE, create_app
from .db import Base, make_engine, make_session_factory
from .models import ModelConfig, Provider
from .sandbox_calc import run_isolated_calc
from .sdk import LocalWorkspaceGuard
from .security import init_secrets, request_authenticated
from .services import ServiceError
from .settings import Settings
from .worker import Worker
from .workspace_io import WorkspaceError

ROOT = Path(__file__).resolve().parents[2]


def build_lite_settings(
    *,
    data_dir: str | Path | None = None,
    secret_dir: str | Path | None = None,
    static_dir: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8799,
) -> Settings:
    """Create loopback-only, SQLite-backed Settings for zero-Docker Lite Mode."""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Lite Mode only binds loopback hosts (127.0.0.1 / localhost)")
    resolved_data = Path(data_dir).expanduser().resolve() if data_dir else (ROOT / ".omniharness" / "lite" / "data")
    resolved_secrets = (
        Path(secret_dir).expanduser().resolve()
        if secret_dir
        else (resolved_data.parent / "secrets")
    )
    resolved_static = Path(static_dir).expanduser().resolve() if static_dir else (ROOT / "web" / "dist")
    resolved_data.mkdir(parents=True, exist_ok=True)
    resolved_secrets.mkdir(parents=True, exist_ok=True)
    db_file = resolved_data / "omniharness-lite.sqlite"
    origins = f"http://127.0.0.1:{port},http://localhost:{port}"
    return Settings(
        database_url=f"sqlite:///{db_file.as_posix()}",
        allow_sqlite=True,
        runtime_profile="lite",
        data_dir=resolved_data,
        secret_dir=resolved_secrets,
        static_dir=resolved_static,
        allowed_origins=origins,
        auth_mode="local_auto",
        enable_demo=True,
        enable_agent=False,
        enable_tools=False,
        instance_id="lite-local",
        host=host,
        port=port,
        poll_seconds=0.1,
    )


def bootstrap_lite_instance(settings: Settings, *, seed_mock_model: bool = True) -> dict[str, Any]:
    """Initialize secrets, host binding, SQLite schema, and an optional demo Mock model."""
    init_secrets(settings)
    engine = make_engine(settings)
    try:
        Base.metadata.create_all(engine)
        factory = make_session_factory(engine)
        seeded_model_id: str | None = None
        if seed_mock_model:
            with factory.begin() as db:
                existing_count = db.scalar(select(func.count()).select_from(ModelConfig)) or 0
                if existing_count == 0:
                    provider = Provider(
                        adapter_type="mock",
                        base_url=None,
                        encrypted_api_key=None,
                        enabled=True,
                    )
                    db.add(provider)
                    db.flush()
                    model = ModelConfig(
                        provider_id=provider.id,
                        name="Lite Demo · Mock (离线体验)",
                        model_name="omniharness-lite-mock",
                        parameters={},
                        timeout_seconds=30,
                        max_output_tokens=4096,
                    )
                    db.add(model)
                    db.flush()
                    seeded_model_id = model.id
        return {
            "database_url": settings.database_url,
            "data_dir": str(settings.data_dir),
            "seeded_mock_model_id": seeded_model_id,
        }
    finally:
        engine.dispose()


class LiteCalcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=16_384)
    variables: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=5.0, ge=0.5, le=15.0)


def create_lite_app(
    settings: Settings,
    *,
    workspace_root: str | Path | None = None,
    embed_worker: bool = True,
    seed_mock_model: bool = True,
) -> FastAPI:
    """Create a self-contained Lite Mode FastAPI app with optional embedded Worker & workspace tools."""
    bootstrap_lite_instance(settings, seed_mock_model=seed_mock_model)
    app = create_app(settings)

    def _lite_auth(request):
        if not request_authenticated(
            settings,
            app.state.sessions,
            cookie_token=request.cookies.get(COOKIE),
            client_host=request.client.host if request.client else None,
        ):
            raise ServiceError("AUTH_REQUIRED", "请通过本机回环地址访问 Lite Mode。", 401)

    def auth_dep(request: Request):
        _lite_auth(request)

    guard: LocalWorkspaceGuard | None = None
    if workspace_root is not None:
        ws_path = Path(workspace_root).expanduser().resolve()
        if not ws_path.is_dir():
            raise ValueError(f"Lite workspace directory does not exist: {ws_path}")
        guard = LocalWorkspaceGuard(
            ws_path,
            storage_root=settings.data_dir / "lite-workspace-storage",
            write_allow=(),  # Strictly read-only in Lite HTTP surface by default
            workspace_id="lite-workspace",
            instance_id=settings.instance_id,
        )

    lite_router = APIRouter(prefix="/api/v1/lite", dependencies=[Depends(auth_dep)])

    @lite_router.get("/info")
    def lite_info():
        return {
            "runtime_profile": "lite",
            "isolation_tier": "lite_local_process",
            "docker_required": False,
            "workspace_attached": guard is not None,
            "workspace_write_enabled": False,
            "embedded_worker": embed_worker,
        }

    @lite_router.post("/calc")
    def lite_calc(body: LiteCalcRequest):
        return run_isolated_calc(
            body.code,
            variables=body.variables,
            timeout_seconds=body.timeout_seconds,
        )

    if guard is not None:
        @lite_router.get("/workspace/outline")
        def lite_outline(
            path_prefix: str = Query(default=".", max_length=4096),
            max_files: int = Query(default=60, ge=1, le=200),
        ):
            try:
                return guard.outline(path_prefix=path_prefix, max_files=max_files)
            except WorkspaceError as exc:
                raise ServiceError(exc.code.upper(), exc.message, 400) from None

        @lite_router.get("/workspace/read")
        def lite_read(path: str = Query(min_length=1, max_length=4096)):
            try:
                return guard.read(path)
            except WorkspaceError as exc:
                raise ServiceError(exc.code.upper(), exc.message, 400) from None

    # Insert Lite routes BEFORE the catch-all `/api/{path:path}` and static mount.
    before_count = len(app.router.routes)
    app.include_router(lite_router)
    added_routes = app.router.routes[before_count:]
    existing_routes = app.router.routes[:before_count]
    app.router.routes[:] = added_routes + existing_routes

    if embed_worker:
        @asynccontextmanager
        async def _lifespan(_app: FastAPI):
            worker = Worker(settings)
            task = asyncio.create_task(worker.serve(), name="omniharness-lite-worker")
            try:
                yield
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        app.router.lifespan_context = _lifespan

    return app


def run_lite_server(
    *,
    workspace_root: str | Path | None = None,
    data_dir: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8799,
    embed_worker: bool = True,
) -> None:
    """Start the single-process zero-Docker OmniHarness Lite server."""
    import uvicorn

    settings = build_lite_settings(data_dir=data_dir, host=host, port=port)
    app = create_lite_app(settings, workspace_root=workspace_root, embed_worker=embed_worker)
    print(f"OmniHarness Lite Mode ready at http://{host}:{port} (zero-Docker, isolation=lite_local_process)")
    if workspace_root is not None:
        print("Read-only governed workspace outline attached.")
    uvicorn.run(app, host=host, port=port, access_log=False)
