"""Exploratory paired ranking replay on the original manual scan, never a grant."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd

from data.features import FeatureEngine
from server.contracts.content_identity import content_fingerprint
from server.services.account.account_board_permissions import (
    resolve_board_buy_permissions,
)
from server.services.account.valuation import (
    portfolio_stock_valuation_from_snapshot,
    valuation_snapshot_from_row,
)
from server.services.market.market_universe_automation import verified_trading_dates
from server.services.market.market_universe_truth import MarketUniversePolicy
from server.services.portfolio.entry_costs import modeled_stock_amount
from server.services.strategy_scan.universe.allocation import (
    allocate_ranked_account_signals,
    board_buy_blocker,
    liquidity_rank,
)


def _close_panel(receipts, dates, buys, provider, fingerprints):
    closes = {}
    for day in dates:
        values = {}
        for row in buys:
            symbol = row["symbol"]
            bar, reason = receipts.bar(day, symbol=symbol, provider=provider)
            if (
                reason == "symbol_absent_from_verified_receipt"
                or reason == "symbol_session_not_traded"
            ):
                continue
            if not bar or bar["receipt_fingerprint"] not in fingerprints:
                raise ValueError("unbound_ranking_history")
            if day == dates[-1] and Decimal(str(row["frozen_close"])) != Decimal(
                bar["close"]
            ):
                raise ValueError("ranking_close_mismatch")
            values[symbol] = float(bar["close"])
        closes[day] = values
    return pd.DataFrame.from_dict(closes, orient="index").reindex(dates)


def _measure(entries, *, first, last, as_of, receipts, provider, config, available):
    """Net contribution on deployable cash, leaving idle capital at zero return."""
    if last is None:
        return {
            "status": "unavailable",
            "reason_code": "verified_horizon_calendar_missing",
        }
    if last > as_of:
        return {"status": "pending"}
    if available <= 0:
        return {"status": "unavailable"}
    spent = proceeds = Decimal(0)
    for row in entries:
        symbol = row["symbol"]
        opening, _ = receipts.bar(first, symbol=symbol, provider=provider)
        ending, _ = receipts.bar(last, symbol=symbol, provider=provider)
        if not opening or not ending:
            return {"status": "unavailable"}
        quantity = Decimal(row["allocation_quantity"])
        paid = modeled_stock_amount(
            config, symbol, Decimal(opening["open"]), quantity, direction="buy"
        )
        received = modeled_stock_amount(
            config, symbol, Decimal(ending["close"]), quantity, direction="sell"
        )
        if paid is None or received is None or spent + paid > available:
            return {"status": "unavailable"}
        spent += paid
        proceeds += received
    return {
        "status": "observed",
        "net_pct": float((proceeds - spent) * 100 / available),
    }


def compare_rankings(db, config, scan, *, report_day, receipts, sessions, as_of):
    """Compare one manual selection with an alternate rank, with no new market I/O."""
    if not scan.get("integrity_valid") or scan.get("status") not in {
        "completed",
        "blocked",
    }:
        return None
    try:
        record = db.get_automation_run_sync(scan["run_id"])
        source = json.loads(record["payload_json"])
        signature = source.pop("output_fingerprint")
        if signature != scan[
            "output_fingerprint"
        ] or signature != "sha256:" + content_fingerprint(source):
            return None
        raw = source["raw_signals"]
        if not raw or any(row.get("portfolio_policy_id") for row in raw):
            return None
        day = report_day.isoformat()
        binding = source["portfolio_binding"]
        permissions = resolve_board_buy_permissions(config, day)
        if binding["board_buy_permissions_fingerprint"] != permissions.get(
            "evidence_fingerprint"
        ):
            return None
        book = valuation_snapshot_from_row(
            db.get_valuation_snapshot_sync(binding["valuation_snapshot_id"])
        )
        if book["ledger_fingerprint"] != binding["ledger_fingerprint"]:
            return None
        portfolio = portfolio_stock_valuation_from_snapshot(db, book, config=config)
        equity = portfolio["evaluation_equity"]
        if (
            float(equity) != binding["bound_equity"]
            or float(portfolio["cash"]) != binding["available_cash"]
        ):
            return None
        portfolio.update(
            total_equity=equity,
            board_buy_permissions=permissions,
            fact_authority="persisted_valuation_snapshot",
        )
        ratio = Decimal(binding["cash_buffer_ratio"])
        available = max(Decimal(0), portfolio["cash"] - equity * ratio)
        buys = [
            r
            for r in raw
            if r["direction"] == "buy"
            and not board_buy_blocker(r["symbol"], permissions, day)
        ]
        if not buys or len({r["symbol"] for r in buys}) != len(buys):
            return None
        days = verified_trading_dates(
            db,
            start_date=(report_day - timedelta(days=55)).isoformat(),
            end_date=(report_day - timedelta(days=1)).isoformat(),
        )[-21:]
        if len(days) != 21 or days[-1] != source["market_date"] or not sessions:
            return None
        dates = [date.fromisoformat(d) for d in days]
        fingerprints = set(source["receipt_fingerprints"])
        anchor, _ = receipts.anchor(
            dates[-1], symbol=buys[0]["symbol"], allowed_fingerprints=fingerprints
        )
        if not anchor:
            return None
        provider = anchor["provider"]
        panel = _close_panel(receipts, dates, buys, provider, fingerprints)
        scores = FeatureEngine.risk_adjusted_momentum(panel).iloc[-1].dropna().to_dict()
        common = [row for row in buys if row["symbol"] in scores]
        if not common:
            return None
        result: dict[str, Any] = {
            "research_only": True,
            "authorizes_execution": False,
            "comparable": len(common),
            "permitted": len(buys),
            "market_date": days[-1],
            "cost_basis": "current_config_hypothetical",
            "entry": sessions[0].isoformat(),
        }
        for key, rank in (
            ("liquidity", liquidity_rank),
            (
                "risk_adjusted_momentum",
                lambda row: (-scores[row["symbol"]], liquidity_rank(row)),
            ),
        ):
            chosen, _ = allocate_ranked_account_signals(
                raw,
                ranked_buys=sorted(common, key=rank),
                config=config,
                decision_date=day,
                portfolio=portfolio,
                policy=MarketUniversePolicy(),
                cash_buffer_ratio=ratio,
                db=db,
            )
            entries = [row for row in chosen if row["direction"] == "buy"]
            result[key] = {
                "entry_count": len(entries),
                **{
                    f"T+{n}": _measure(
                        entries,
                        first=sessions[0],
                        last=sessions[n - 1] if len(sessions) >= n else None,
                        as_of=as_of,
                        receipts=receipts,
                        provider=provider,
                        config=config,
                        available=available,
                    )
                    for n in (5, 20)
                },
            }
        return result
    except (
        AttributeError,
        KeyError,
        LookupError,
        TypeError,
        ValueError,
        ArithmeticError,
    ):
        return None
