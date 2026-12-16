"""Pure values and response projections for the broker gateway boundary."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

FINGERPRINT_PATTERN = re.compile(r"^[a-f0-9]{64}$")
CONTROLLED_BRIDGE_REQUIRED_GATES = (
    "account_truth",
    "research_evidence",
    "risk",
    "paper_shadow",
    "manual_confirmation",
    "kill_switch_clear",
    "connector_health",
    "execution_reconciliation",
)
REQUIRED_GATEWAY_EVIDENCE: dict[str, tuple[str, set[str]]] = {
    "account_truth": ("gate_status", {"pass", "passed"}),
    "research_evidence": ("gate_status", {"pass", "passed"}),
    "risk": ("gate_status", {"pass", "passed"}),
    "paper_shadow": ("divergence_status", {"within_expectations"}),
}


def string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        values = (value,)
    elif isinstance(value, list | tuple | set):
        values = value
    else:
        values = ()
    return sorted({str(item).strip() for item in values if str(item).strip()})


def order_payload(order: dict[str, Any]) -> dict[str, Any]:
    payload = order.get("payload")
    if isinstance(payload, dict):
        return payload
    payload_json = order.get("payload_json")
    if not isinstance(payload_json, str) or not payload_json:
        return {}
    try:
        parsed = json.loads(payload_json)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def gateway_event_payload(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": event["id"],
        "gateway_id": event["gateway_id"],
        "event_type": event["event_type"],
        "status": event["status"],
        "actor": event.get("actor"),
        "created_at": event["created_at"],
    }


def broker_fill_payload(
    event: Any, *, order_quantity: Decimal | None
) -> dict[str, Any]:
    event_quantity = decimal_value(getattr(event, "quantity", None))
    match_status = (
        "matched"
        if order_quantity is not None
        and event_quantity is not None
        and abs(order_quantity) == abs(event_quantity)
        else "quantity_mismatch"
    )
    return {
        "source": "staged_broker_evidence",
        "import_run_id": getattr(event, "import_run_id", ""),
        "event_id": getattr(event, "event_id", ""),
        "event_type": getattr(event, "event_type", ""),
        "symbol": getattr(event, "symbol", ""),
        "side": "buy" if getattr(event, "event_type", "") == "trade_buy" else "sell",
        "quantity": getattr(event, "quantity", ""),
        "price": getattr(event, "price", ""),
        "fee": getattr(event, "fee", ""),
        "tax": getattr(event, "tax", ""),
        "net_amount": getattr(event, "net_amount", ""),
        "occurred_at": getattr(event, "occurred_at", ""),
        "settled_at": getattr(event, "settled_at", ""),
        "match_status": match_status,
    }


def cash_balance_payloads(events: list[Any]) -> list[dict[str, Any]]:
    by_currency: dict[str, dict[str, Any]] = {}
    for event in events:
        cash_balance = getattr(event, "cash_balance", None)
        currency = str(getattr(event, "currency", "") or "")
        if cash_balance is None or not currency or currency in by_currency:
            continue
        by_currency[currency] = {
            "source": "staged_broker_evidence",
            "import_run_id": getattr(event, "import_run_id", ""),
            "event_id": getattr(event, "event_id", ""),
            "currency": currency,
            "cash_balance": cash_balance,
            "occurred_at": getattr(event, "occurred_at", ""),
            "settled_at": getattr(event, "settled_at", ""),
        }
    return list(by_currency.values())


def position_payloads(events: list[Any]) -> list[dict[str, Any]]:
    by_symbol: dict[str, dict[str, Any]] = {}
    for event in events:
        quantity = getattr(event, "position_quantity", None)
        symbol = str(getattr(event, "symbol", "") or "")
        if quantity is None or not symbol or symbol in by_symbol:
            continue
        by_symbol[symbol] = {
            "source": "staged_broker_evidence",
            "import_run_id": getattr(event, "import_run_id", ""),
            "event_id": getattr(event, "event_id", ""),
            "symbol": symbol,
            "instrument_name": getattr(event, "instrument_name", ""),
            "asset_class": getattr(event, "asset_class", ""),
            "currency": getattr(event, "currency", ""),
            "quantity": quantity,
            "cost_basis": getattr(event, "cost_basis", None),
            "cost_basis_method": getattr(event, "cost_basis_method", ""),
            "occurred_at": getattr(event, "occurred_at", ""),
            "settled_at": getattr(event, "settled_at", ""),
        }
    return list(by_symbol.values())


def broker_account_fill_payload(event: Any) -> dict[str, Any]:
    event_type = str(getattr(event, "event_type", "") or "")
    if event_type == "trade_buy":
        side = "buy"
    elif event_type == "trade_sell":
        side = "sell"
    else:
        side = "unknown"
    return {
        "source": "staged_broker_evidence",
        "import_run_id": getattr(event, "import_run_id", ""),
        "event_id": getattr(event, "event_id", ""),
        "event_type": event_type,
        "symbol": getattr(event, "symbol", ""),
        "side": side,
        "quantity": getattr(event, "quantity", ""),
        "price": getattr(event, "price", ""),
        "gross_amount": getattr(event, "gross_amount", ""),
        "fee": getattr(event, "fee", ""),
        "tax": getattr(event, "tax", ""),
        "net_amount": getattr(event, "net_amount", ""),
        "occurred_at": getattr(event, "occurred_at", ""),
        "settled_at": getattr(event, "settled_at", ""),
    }


def decimal_value(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
