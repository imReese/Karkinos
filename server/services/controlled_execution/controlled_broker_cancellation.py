"""Non-authorizing responses for the retired automated cancellation workflow."""

from typing import Any

from server.contracts.controlled_broker_cancellation import (
    CONTROLLED_BROKER_CANCELLATION_STATUS_SCHEMA_VERSION,
)


def cancellation_disabled(*, recovery: bool = False) -> dict[str, str]:
    return {
        "status": "disabled",
        "reason": "automated_recovery_disabled"
        if recovery
        else "automated_cancellation_disabled",
    }


def cancellation_status() -> dict[str, Any]:
    return {
        "schema_version": CONTROLLED_BROKER_CANCELLATION_STATUS_SCHEMA_VERSION,
        "contract_status": "disabled_waiting_for_explicit_write_gateway_and_release_evidence",
        "registered_gateway_ids": [],
        "duplicate_gateway_ids": [],
        "release_evidence_provider_configured": False,
        "trusted_operator_signature_configured": False,
        "default_broker_cancellation_enabled": False,
        "automatic_cancellation_enabled": False,
        "store_configured": False,
        "ready": False,
        "limitations": [
            "Automated broker cancellation is permanently disabled in Karkinos.",
            "Use manual broker workflow for order cancellation.",
        ],
    }


def unavailable_command(cancel_command_id: str) -> dict[str, Any]:
    return {
        "status": "not_found",
        "cancel_command_id": cancel_command_id,
        "default_broker_cancellation_enabled": False,
        "safety": {
            "default_off": True,
            "human_supervised": True,
            "automated_cancellation_disabled": True,
        },
    }
