"""Stable contracts and canonical values for controlled broker cancellation."""

from __future__ import annotations

import json
from typing import Any

CONTROLLED_BROKER_CANCELLATION_SCHEMA_VERSION = (
    "karkinos.controlled_broker_cancellation.v1"
)
CONTROLLED_BROKER_CANCELLATION_STATUS_SCHEMA_VERSION = (
    "karkinos.controlled_broker_cancellation_status.v1"
)
CONTROLLED_BROKER_CANCELLATION_ACKNOWLEDGEMENT = (
    "request_one_exact_broker_cancellation_once"
)
CONTROLLED_BROKER_CANCELLATION_RECOVERY_SCHEMA_VERSION = (
    "karkinos.controlled_broker_cancellation_recovery.v1"
)
CONTROLLED_BROKER_CANCELLATION_RECOVERY_ACKNOWLEDGEMENT = (
    "query_exact_broker_cancellation_outcome_once_without_recancel"
)


def cancellation_json_object(value: Any) -> dict[str, Any]:
    """Decode a persisted JSON object, failing closed to an empty mapping."""

    if isinstance(value, dict):
        return dict(value)
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def cancellation_mapping(value: Any) -> dict[str, Any]:
    """Copy a mapping-shaped value without accepting arbitrary objects."""

    return dict(value) if isinstance(value, dict) else {}
