"""Bounded diagnostics for a rejected freeze. They never select or authorize."""

from server.ai_runtime.contracts import content_fingerprint
from server.services.strategy_scan.universe.allocation import quote_selection_scope


def _changes(before, after):
    def group(rows):
        indexed = {}
        for row in rows:
            key = row["symbol"], row.get("direction", "buy"), row["strategy_id"]
            indexed.setdefault(key, []).append(row)
        return indexed

    old, new = group(before), group(after)
    changed = []
    for key in sorted(old.keys() | new.keys()):
        if old.get(key) == new.get(key):
            continue
        if key not in old:
            change = "added"
        elif key not in new:
            change = "removed"
        else:
            change = "changed"
        item = {"symbol": key[0], "direction": key[1], "change": change}
        for label, group_rows in (("before", old.get(key)), ("after", new.get(key))):
            if group_rows and len(group_rows) == 1:
                row = group_rows[0]
                item[label] = {
                    field: row[field]
                    for field in ("reason", "allocation_quantity", "frozen_close")
                    if field in row
                }
        changed.append(item)
    return {
        "count": len(changed),
        "sample": changed[:8],
        "order_only": not changed and before != after,
    }


def describe_selection_change(
    prepared, *, inputs, scope, expected_quote, expected_signal, selected, raw, blocked
):
    """Compare exactly the guarded fields, including order and allocation changes."""
    unavailable = {"status": "unavailable"}
    if prepared.get("preview_only") is not True or prepared.get("action_tasks"):
        return unavailable
    try:
        prior = {key: prepared[key] for key in inputs}
        if prepared.get("input_fingerprint") != "sha256:" + content_fingerprint(prior):
            return unavailable
        fields = ("selected_signals", "raw_signals", "account_blocked_buys")
        if expected_quote is not None:
            before = quote_selection_scope(
                inputs=prior,
                raw_signals=prepared["raw_signals"],
                blocked_buys=prepared["account_blocked_buys"],
                selected=prepared["selected_signals"],
            )
            if "sha256:" + content_fingerprint(before) != expected_quote:
                return unavailable
            after = scope
        else:

            def exact(core, signals, raw_signals, excluded):
                return {
                    "decision_date": core["decision_date"],
                    "market_date": core["market_date"],
                    "signals": signals,
                    "raw_signals": raw_signals,
                    "account_blocked_buys": excluded,
                }

            before = exact(prior, *(prepared[key] for key in fields))
            if "sha256:" + content_fingerprint(before) != expected_signal:
                return unavailable
            after = exact(inputs, selected, raw, blocked)
            fields = ("signals", *fields[1:])
        changes = {key for key in before if before[key] != after[key]}
        portfolio = before.get("portfolio_binding", {})
        new_portfolio = after.get("portfolio_binding", {})
        changed_portfolio = sorted(
            key
            for key in portfolio.keys() | new_portfolio.keys()
            if portfolio.get(key) != new_portfolio.get(key)
        )
        return {
            "status": "compared",
            "prepared_input_fingerprint": prepared["input_fingerprint"],
            "changed_inputs": sorted(changes - set(fields)),
            "portfolio_fields": changed_portfolio,
            "equity_changed": prior["portfolio_binding"].get("bound_equity")
            != inputs["portfolio_binding"].get("bound_equity"),
            **{
                name: _changes(before[key], after[key])
                for name, key in zip(
                    ("selected", "raw", "excluded"), fields, strict=True
                )
            },
        }
    except (KeyError, TypeError, ValueError, AttributeError):
        return unavailable
