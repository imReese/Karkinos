"""Retired cancellation endpoints stay closed while earlier records remain readable."""

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.persistence.controlled_broker_cancellations import (
    ControlledBrokerCancellationStore,
)
from server.routes.controlled_broker_submission import create_router


@pytest.mark.trading_safety
def test_automated_cancellation_and_recovery_refuse_without_broker_or_database():
    app = FastAPI()
    app.include_router(create_router())
    base = "/api/automation/controlled-broker-submission"
    with TestClient(app) as client:
        status = client.get(f"{base}/cancellation/status").json()
        assert status["automatic_cancellation_enabled"] is False
        assert status["ready"] is False
        for preview, command, field, reason in [
            (
                "intents/demo/cancellation/preview",
                "intents/demo/cancellations",
                "cancel_fingerprint",
                "automated_cancellation_disabled",
            ),
            (
                "cancellations/demo/recovery/preview",
                "cancellations/demo/recoveries",
                "recovery_fingerprint",
                "automated_recovery_disabled",
            ),
        ]:
            payload = {
                field: "a" * 64,
                "operator_approval_id": "b" * 64,
                "operator_proof_signature_base64": "x" * 88,
            }
            assert client.post(f"{base}/{command}", json={}).status_code == 422
            for result in (
                client.post(f"{base}/{preview}"),
                client.post(f"{base}/{command}", json=payload),
            ):
                assert result.status_code == 409
                assert result.json()["detail"] == {
                    "status": "disabled",
                    "reason": reason,
                }
        assert client.get(f"{base}/cancellations").json() == []
        assert client.get(f"{base}/cancellations/demo").json()["status"] == "not_found"


@pytest.mark.database_format
def test_prior_cancellation_and_recovery_evidence_is_read_only(tmp_path):
    path = tmp_path / "history.db"
    store = ControlledBrokerCancellationStore(path)
    assert store.list() == []
    assert not path.exists()
    with sqlite3.connect(path) as conn:
        conn.executescript("""
        CREATE TABLE controlled_broker_cancellation_commands (
            id INTEGER, cancel_command_id TEXT, submit_intent_id TEXT,
            prepared_at_epoch_ms INTEGER, payload_json TEXT, result_json TEXT);
        INSERT INTO controlled_broker_cancellation_commands VALUES
            (1, 'cmd', 'intent', 1, '{"request":"test"}', '{"status":"unknown"}');
        CREATE TABLE controlled_broker_cancellation_recovery_claims (
            id INTEGER, cancel_command_id TEXT, recovery_claim_id TEXT,
            recovery_fingerprint TEXT, operator_approval_id TEXT, status TEXT, result_json TEXT);
        INSERT INTO controlled_broker_cancellation_recovery_claims VALUES
            (1, 'cmd', 'claim', 'ref', 'operator', 'completed', '{"status":"open"}');
        """)
    before = path.read_bytes()
    command = store.get("cmd")
    assert command["result"]["status"] == "unknown"
    assert store.list() == [command] == [store.get_for_intent("intent")]
    claim = store.find_recovery(
        recovery_fingerprint="ref", operator_approval_id="operator"
    )
    assert claim["command"] == command and claim["result"]["status"] == "open"
    assert path.read_bytes() == before
