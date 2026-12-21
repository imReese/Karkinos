from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import __version__
from server.app import create_app
from server.routes.service_health import (
    SERVICE_HEALTH_SCHEMA_VERSION,
    create_router,
)
from tests.route_assertions import registered_app_routes


def test_service_health_is_process_liveness_only_and_non_authorizing() -> None:
    app = FastAPI()
    app.include_router(create_router())
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "schema_version": SERVICE_HEALTH_SCHEMA_VERSION,
        "service": "karkinos",
        "version": __version__,
        "status": "alive",
        "scope": "process_liveness_only",
        "financial_readiness_claimed": False,
        "provider_contacted": False,
        "database_reads_performed": False,
        "database_writes_performed": False,
        "production_ledger_mutated": False,
        "broker_submission_enabled": False,
        "broker_cancellation_enabled": False,
        "capital_authority_changed": False,
        "authorizes_execution": False,
    }
    assert [
        route.methods
        for route in registered_app_routes(app)
        if route.path == "/api/health"
    ] == [{"GET"}]


def test_create_app_registers_service_health_before_static_fallback(
    tmp_path, monkeypatch
) -> None:
    static_dir = tmp_path / "web" / "dist"
    static_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("karkinos", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    app = create_app({"live_auto_start": False})
    routes = registered_app_routes(app)
    health_route = next(route for route in routes if route.path == "/api/health")
    static_route = next(route for route in routes if route.name == "static")

    assert routes.index(health_route) < routes.index(static_route)


def test_readiness_rejects_recent_heartbeat_from_a_previous_supervisor_or_revision(
    tmp_path, monkeypatch
):
    from datetime import datetime, timezone

    from server.db import AppDatabase
    from server.persistence.runtime_controls import RuntimeControlRepository
    from server.projections.system_readiness import build_system_readiness

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    controls = RuntimeControlRepository(db.path)
    now = datetime.now(timezone.utc)
    monkeypatch.setenv("KARKINOS_DATA_WORKER_INSTANCE", "this-boot")
    monkeypatch.setenv("KARKINOS_DEV_REVISION", "this-source")

    def status(instance, revision):
        controls.set_value(
            "data_worker_heartbeat",
            dict(
                status="ready",
                as_of=now.isoformat(),
                instance=instance,
                source_revision=revision,
            ),
        )
        return build_system_readiness(db.path, now=now, api_observed=True)[
            "subsystems"
        ]["background_worker"]

    assert status("last-boot", "this-source")["status"] == "unavailable"
    assert status("this-boot", "last-source")["blockers"] == [
        "worker_instance_or_revision_mismatch"
    ]
    assert status(None, None)["status"] == "unavailable"
    assert status("this-boot", "this-source")["status"] == "ready"
    assert (
        build_system_readiness(db.path, now=now)["subsystems"]["background_worker"][
            "status"
        ]
        == "ready"
    )
