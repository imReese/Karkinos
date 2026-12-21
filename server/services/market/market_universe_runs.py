"""Identity, ancestry, retry and durable recording of market-universe sync runs."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from server.contracts.content_identity import content_fingerprint
from server.services.market.hours import get_shanghai_now
from server.services.market.market_universe_coverage import (
    is_qualified_market_universe_coverage_run,
)

MARKET_UNIVERSE_AUTOMATION_RUN_TYPE = "market_universe_sync"
MARKET_UNIVERSE_AUTOMATION_INTERVAL_SECONDS = 60 * 60


def market_universe_legacy_candidate_ids(
    master_provider_name: str,
    daily_provider_name: str,
    trade_date: str,
    task_key: str | None = None,
) -> tuple[str, ...]:
    """Return canonical legacy candidate run IDs for historical compatibility."""
    ids = [
        f"market_universe_sync:v7:{master_provider_name}:{daily_provider_name}:{trade_date}",
        f"market_universe_sync:v8:{master_provider_name}:{daily_provider_name}:{trade_date}",
    ]
    if task_key and task_key not in ids:
        ids.append(task_key)
    return tuple(ids)


def _matches_market_universe_scope(
    payload: object,
    *,
    run_id: str | None,
    task_key: str | None,
    trade_date: str | None,
    master_provider_name: str | None,
    daily_provider_name: str | None,
    legacy_candidate_ids: Sequence[str] | None,
) -> bool:
    """Check that a payload matches task scope without explicit conflicts.

    If trade_date or providers are explicitly present in payload, they must match.
    If task_key is in payload, it must match task_key.
    If keyless, the run must either have all 3 scope fields matching or match a legacy candidate ID.
    """
    if not isinstance(payload, Mapping):
        return False

    has_scope_constraint = bool(
        task_key
        or legacy_candidate_ids
        or (trade_date and master_provider_name and daily_provider_name)
    )

    # Check explicit scope conflicts
    if trade_date and "trade_date" in payload:
        if payload["trade_date"] != trade_date:
            return False
    if master_provider_name and "security_master_provider" in payload:
        if payload["security_master_provider"] != master_provider_name:
            return False
    if daily_provider_name and "daily_bar_provider" in payload:
        if payload["daily_bar_provider"] != daily_provider_name:
            return False

    # Check task key
    if "task_key" in payload:
        anc_task = payload.get("task_key")
        if not isinstance(anc_task, str) or not anc_task.strip():
            return False
        if task_key and anc_task != task_key:
            return False
        return True

    # Truly keyless record: must either match legacy candidate ID or have full matching scope
    if legacy_candidate_ids and run_id and run_id in legacy_candidate_ids:
        return True

    if (
        trade_date
        and master_provider_name
        and daily_provider_name
        and payload.get("trade_date") == trade_date
        and payload.get("security_master_provider") == master_provider_name
        and payload.get("daily_bar_provider") == daily_provider_name
    ):
        return True

    # If no scope constraints were specified, allow
    if not has_scope_constraint:
        return True

    return False


def _row_matches_market_universe_scope(
    row: Mapping[str, Any] | None,
    *,
    run_id: str | None,
    task_key: str | None,
    trade_date: str | None,
    master_provider_name: str | None,
    daily_provider_name: str | None,
    legacy_candidate_ids: Sequence[str] | None = None,
) -> tuple[bool, Mapping[str, Any]]:
    """Verify that a row has market_universe_sync run_type and matching task scope."""
    if not isinstance(row, Mapping):
        return False, {}
    if row.get("run_type") != MARKET_UNIVERSE_AUTOMATION_RUN_TYPE:
        return False, {}
    payload = row.get("payload")
    if payload is None:
        raw_payload = row.get("payload_json")
        if raw_payload:
            try:
                payload = json.loads(str(raw_payload))
            except Exception:
                return False, {}
    if not isinstance(payload, Mapping):
        return False, {}
    matches = _matches_market_universe_scope(
        payload,
        run_id=run_id or str(row.get("run_id") or ""),
        task_key=task_key,
        trade_date=trade_date,
        master_provider_name=master_provider_name,
        daily_provider_name=daily_provider_name,
        legacy_candidate_ids=legacy_candidate_ids,
    )
    return matches, payload


def is_matching_pending_blocked_run(
    row: Mapping[str, Any] | None,
    *,
    run_date: str,
    master_provider_name: str | None = None,
    daily_provider_name: str | None = None,
) -> bool:
    """Verify that an existing blocked run matches the pending calendar-blocked scope."""
    if not isinstance(row, Mapping):
        return False
    if row.get("run_type") != MARKET_UNIVERSE_AUTOMATION_RUN_TYPE:
        return False
    if str(row.get("status") or "") != "blocked":
        return False
    if str(row.get("run_date") or "") != run_date:
        return False
    payload = row.get("payload")
    if payload is None:
        raw_payload = row.get("payload_json")
        if raw_payload:
            try:
                payload = json.loads(str(raw_payload))
            except Exception:
                return False
    if not isinstance(payload, Mapping):
        return False
    if payload.get("trade_date") is not None:
        return False
    if (
        master_provider_name is not None
        and payload.get("security_master_provider") != master_provider_name
    ):
        return False
    if (
        daily_provider_name is not None
        and payload.get("daily_bar_provider") != daily_provider_name
    ):
        return False
    recorded_task_key = payload.get("task_key")
    if recorded_task_key is not None:
        if not isinstance(recorded_task_key, str):
            return False
        clean_task_key = recorded_task_key.strip()
        expected_pending_keys = set()
        if master_provider_name and daily_provider_name:
            expected_pending_keys.add(
                f"market_universe_sync:{master_provider_name}:{daily_provider_name}"
            )
            expected_pending_keys.add(
                f"market_universe_sync:{master_provider_name}:{daily_provider_name}:pending"
            )
        if clean_task_key not in expected_pending_keys:
            return False
    blockers = payload.get("blockers")
    if (
        not isinstance(blockers, (list, tuple))
        or "verified_closed_trading_date_unavailable" not in blockers
    ):
        return False
    return True


def validate_run_predecessor_ancestry(
    run_or_row: Mapping[str, Any] | None,
    *,
    current_run_id: str | None = None,
    db: Any = None,
    task_key: str | None = None,
    trade_date: str | None = None,
    master_provider_name: str | None = None,
    daily_provider_name: str | None = None,
    legacy_candidate_ids: Sequence[str] | None = None,
    ancestry_cache: dict[str, tuple[bool, str | None]] | None = None,
    pending_run_date: str | None = None,
) -> tuple[bool, str | None]:
    """Validate predecessor ancestry of an automation run or database row.

    Returns (is_valid, predecessor_id).
    If contradictory, malformed, or self-referential, returns (False, None).
    If valid with no predecessor, returns (True, None).
    If valid with a predecessor, returns (True, predecessor_id).
    When db is provided, resolves and validates the full ancestor chain to the root.
    """
    if not run_or_row or not isinstance(run_or_row, Mapping):
        return True, None

    if pending_run_date is not None:
        if not is_matching_pending_blocked_run(
            run_or_row,
            run_date=pending_run_date,
            master_provider_name=master_provider_name,
            daily_provider_name=daily_provider_name,
        ):
            return False, None

    # Check for malformed or padded current_run_id
    if current_run_id is not None:
        if not isinstance(current_run_id, str) or not current_run_id.strip():
            return False, None
        if current_run_id != current_run_id.strip():
            return False, None
        target_self_id = current_run_id
    else:
        target_self_id = None

    raw_run_id = run_or_row.get("run_id")
    if raw_run_id is not None:
        if not isinstance(raw_run_id, str) or not raw_run_id.strip():
            return False, None
        if raw_run_id != raw_run_id.strip():
            return False, None
        if target_self_id is None:
            target_self_id = raw_run_id

    payload = run_or_row.get("payload")
    if payload is None:
        payload_raw = run_or_row.get("payload_json")
        if payload_raw:
            try:
                payload = json.loads(str(payload_raw))
            except Exception:
                return False, None
    if not isinstance(payload, Mapping):
        payload = {}

    snapshot_val = payload.get("market_universe_snapshot_id")
    if snapshot_val is not None and (
        not isinstance(snapshot_val, str) or snapshot_val != snapshot_val.strip()
    ):
        return False, None
    snapshot_id = snapshot_val if isinstance(snapshot_val, str) else None

    source_ref = run_or_row.get("source_ref")
    s_ref: str | None = None
    if source_ref is not None:
        if not isinstance(source_ref, str) or not source_ref.strip():
            return False, None
        if source_ref != source_ref.strip():
            return False, None
        s_ref = source_ref

    # Extract explicit payload predecessor aliases
    has_supersedes = "supersedes_run_id" in payload
    has_prior = "prior_run_id" in payload

    p_supersedes: str | None = None
    if has_supersedes:
        val = payload["supersedes_run_id"]
        if val is not None:
            if not isinstance(val, str) or not val.strip():
                return False, None
            if val != val.strip():
                return False, None
            p_supersedes = val

    p_prior: str | None = None
    if has_prior:
        val = payload["prior_run_id"]
        if val is not None:
            if not isinstance(val, str) or not val.strip():
                return False, None
            if val != val.strip():
                return False, None
            p_prior = val

    # If both keys are present in payload, their values must match exactly
    if has_supersedes and has_prior:
        if p_supersedes != p_prior:
            return False, None

    payload_predecessor = p_supersedes if has_supersedes else p_prior

    # An explicit run predecessor must never equal the row's snapshot ID
    if payload_predecessor and snapshot_id and payload_predecessor == snapshot_id:
        return False, None

    # Validate source_ref consistency
    if s_ref is not None:
        is_snapshot_ref = bool(snapshot_id and s_ref == snapshot_id)
        if is_snapshot_ref:
            if payload_predecessor is not None:
                return False, None
        else:
            if payload_predecessor is not None:
                if s_ref != payload_predecessor:
                    return False, None
            elif has_supersedes or has_prior:
                return False, None
            else:
                payload_predecessor = s_ref

    if payload_predecessor:
        if target_self_id and payload_predecessor == target_self_id:
            return False, None

    # Optional deep chain verification through db to the root
    if db is not None and payload_predecessor:
        getter = getattr(db, "get_automation_run_sync", None)
        if callable(getter):
            visited: set[str] = {target_self_id} if target_self_id else set()
            curr_pred_id = payload_predecessor
            chain_nodes: list[str] = []
            while True:
                if curr_pred_id in visited:
                    if ancestry_cache is not None:
                        for nid in chain_nodes:
                            ancestry_cache[nid] = (False, None)
                    return False, None  # Cycle detected
                visited.add(curr_pred_id)
                chain_nodes.append(curr_pred_id)

                if ancestry_cache is not None and curr_pred_id in ancestry_cache:
                    cached_valid, cached_pred = ancestry_cache[curr_pred_id]
                    if not cached_valid:
                        for nid in chain_nodes:
                            ancestry_cache[nid] = (False, None)
                        return False, None
                    # Cached valid to root
                    break

                ancestor = getter(curr_pred_id)
                if ancestor is None:
                    if ancestry_cache is not None:
                        for nid in chain_nodes:
                            ancestry_cache[nid] = (False, None)
                    return False, None  # Missing ancestor link

                if pending_run_date is not None:
                    if not is_matching_pending_blocked_run(
                        ancestor,
                        run_date=pending_run_date,
                        master_provider_name=master_provider_name,
                        daily_provider_name=daily_provider_name,
                    ):
                        if ancestry_cache is not None:
                            for nid in chain_nodes:
                                ancestry_cache[nid] = (False, None)
                        return False, None
                else:
                    # Ancestor must be a market-universe run with object payload
                    if ancestor.get("run_type") != MARKET_UNIVERSE_AUTOMATION_RUN_TYPE:
                        if ancestry_cache is not None:
                            for nid in chain_nodes:
                                ancestry_cache[nid] = (False, None)
                        return False, None

                    anc_payload = ancestor.get("payload")
                    if anc_payload is None:
                        raw_anc_p = ancestor.get("payload_json")
                        if raw_anc_p:
                            try:
                                anc_payload = json.loads(str(raw_anc_p))
                            except Exception:
                                if ancestry_cache is not None:
                                    for nid in chain_nodes:
                                        ancestry_cache[nid] = (False, None)
                                return False, None
                    if not isinstance(anc_payload, Mapping):
                        if ancestry_cache is not None:
                            for nid in chain_nodes:
                                ancestry_cache[nid] = (False, None)
                        return False, None

                    # Validate ancestor scope and identity without explicit conflicts
                    anc_id = str(ancestor.get("run_id") or curr_pred_id)
                    if not _matches_market_universe_scope(
                        anc_payload,
                        run_id=anc_id,
                        task_key=task_key,
                        trade_date=trade_date,
                        master_provider_name=master_provider_name,
                        daily_provider_name=daily_provider_name,
                        legacy_candidate_ids=legacy_candidate_ids,
                    ):
                        if ancestry_cache is not None:
                            for nid in chain_nodes:
                                ancestry_cache[nid] = (False, None)
                        return False, None

                # Validate ancestor's own predecessor aliases
                ancestor_valid, next_pred_id = validate_run_predecessor_ancestry(
                    ancestor,
                    current_run_id=curr_pred_id,
                    pending_run_date=pending_run_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                )
                if not ancestor_valid:
                    if ancestry_cache is not None:
                        for nid in chain_nodes:
                            ancestry_cache[nid] = (False, None)
                    return False, None

                if not next_pred_id:
                    break
                curr_pred_id = next_pred_id

            if ancestry_cache is not None:
                for nid in chain_nodes:
                    ancestry_cache[nid] = (True, payload_predecessor)

    return True, payload_predecessor


def market_sync_run_id(
    *,
    trade_date: str,
    task_key: str,
    validation_policy_id: str,
    policy_fingerprint: str,
    evidence_fingerprint: str | None,
) -> str:
    """Use the original task identity until coverage has a verifiable fingerprint."""
    suffix = task_key
    if evidence_fingerprint:
        suffix = content_fingerprint(
            {
                "task_key": task_key,
                "validation_policy_id": validation_policy_id,
                "policy_fingerprint": policy_fingerprint,
                "evidence_fingerprint": evidence_fingerprint,
            }
        )[:16]
    return f"market_universe_sync:{trade_date}:{suffix}"


def find_prior_market_universe_run(
    db: Any,
    *,
    task_key: str,
    trade_date: str,
    master_provider_name: str,
    daily_provider_name: str,
    run_date: str | None = None,
    legacy_candidate_ids: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    """Locate the most recent prior run for this task key, paging history if necessary."""
    if legacy_candidate_ids is None:
        legacy_candidate_ids = market_universe_legacy_candidate_ids(
            master_provider_name=master_provider_name,
            daily_provider_name=daily_provider_name,
            trade_date=trade_date,
            task_key=task_key,
        )
    ancestry_cache: dict[str, tuple[bool, str | None]] = {}
    lister = getattr(db, "list_automation_runs_sync", None)
    if callable(lister):
        offset = 0
        limit = 100
        while True:
            try:
                page = lister(
                    run_type=MARKET_UNIVERSE_AUTOMATION_RUN_TYPE,
                    limit=limit,
                    offset=offset,
                )
            except Exception:
                break
            if not page:
                break
            for cand in page:
                if cand.get("run_type") != MARKET_UNIVERSE_AUTOMATION_RUN_TYPE:
                    continue
                try:
                    payload = json.loads(str(cand.get("payload_json") or "{}"))
                except Exception:
                    continue
                if not isinstance(payload, Mapping):
                    continue
                cand_id = str(cand.get("run_id") or "")
                if not _matches_market_universe_scope(
                    payload,
                    run_id=cand_id,
                    task_key=task_key,
                    trade_date=trade_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                    legacy_candidate_ids=legacy_candidate_ids,
                ):
                    continue
                is_valid, _ = validate_run_predecessor_ancestry(
                    cand,
                    current_run_id=cand_id,
                    db=db,
                    task_key=task_key,
                    trade_date=trade_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                    legacy_candidate_ids=legacy_candidate_ids,
                    ancestry_cache=ancestry_cache,
                )
                if not is_valid:
                    continue
                return cand
            if len(page) < limit:
                break
            offset += limit

    getter = getattr(db, "get_automation_run_sync", None)
    if callable(getter):
        for candidate_id in legacy_candidate_ids:
            try:
                prior = getter(candidate_id)
                if prior is None:
                    continue
                if prior.get("run_type") != MARKET_UNIVERSE_AUTOMATION_RUN_TYPE:
                    continue
                try:
                    p = json.loads(str(prior.get("payload_json") or "{}"))
                except Exception:
                    continue
                if not isinstance(p, Mapping):
                    continue
                prior_id = str(prior.get("run_id") or candidate_id)
                if not _matches_market_universe_scope(
                    p,
                    run_id=prior_id,
                    task_key=task_key,
                    trade_date=trade_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                    legacy_candidate_ids=legacy_candidate_ids,
                ):
                    continue
                is_valid, _ = validate_run_predecessor_ancestry(
                    prior,
                    current_run_id=prior_id,
                    db=db,
                    task_key=task_key,
                    trade_date=trade_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                    legacy_candidate_ids=legacy_candidate_ids,
                    ancestry_cache=ancestry_cache,
                )
                if not is_valid:
                    continue
                return prior
            except Exception:
                pass
    return None


def is_failed_run_throttled(
    *,
    prior_run: Mapping[str, Any] | None,
    validation_policy_id: str,
    policy_fingerprint: str,
    evidence_fingerprint: str | None,
    latest_master: Mapping[str, Any] | None,
    current: datetime,
) -> bool:
    if not prior_run or str(prior_run.get("status")) != "failed":
        return False
    try:
        prior_payload = json.loads(str(prior_run.get("payload_json") or "{}"))
    except Exception:
        return False
    if not isinstance(prior_payload, Mapping):
        return False

    has_primary_policy = "validation_policy_id" in prior_payload
    has_alias_policy = "coverage_validation_policy_id" in prior_payload
    policy_present = bool(has_primary_policy or has_alias_policy)
    policy_id_matches = (
        not has_primary_policy
        or prior_payload["validation_policy_id"] == validation_policy_id
    ) and (
        not has_alias_policy
        or prior_payload["coverage_validation_policy_id"] == validation_policy_id
    )
    policy_fp_matches = bool(
        prior_payload.get("policy_fingerprint") == policy_fingerprint
    )
    same_policy = bool(policy_present and policy_id_matches and policy_fp_matches)
    if not same_policy:
        return False

    previous_master = prior_payload.get("market_universe_snapshot_id")
    repaired_master = bool(
        latest_master
        and latest_master.get("source_capture_ids")
        and latest_master.get("snapshot_id") != previous_master
    )
    if repaired_master:
        return False

    if evidence_fingerprint:
        primary_ev = prior_payload.get("evidence_fingerprint")
        coverage_ev = prior_payload.get("coverage_evidence_fingerprint")
        available_fps = [fp for fp in (primary_ev, coverage_ev) if fp is not None]
        if not available_fps:
            return False
        for fp in available_fps:
            if fp != evidence_fingerprint:
                return False

    if prior_payload.get("retryable") is False:
        return True

    raw_finished = prior_run.get("finished_at")
    if raw_finished:
        try:
            finished = get_shanghai_now(datetime.fromisoformat(str(raw_finished)))
            if current < finished + timedelta(
                seconds=MARKET_UNIVERSE_AUTOMATION_INTERVAL_SECONDS
            ):
                return True
        except Exception:
            pass
    return False


def resolve_reusable_completed_run(
    db,
    policy,
    *,
    run_id: str,
    prior_run: dict[str, Any] | None,
    task_key: str,
    trade_date: str,
    master_provider_name: str,
    daily_provider_name: str,
    legacy_candidate_ids: tuple[str, ...],
    latest_master: dict[str, Any] | None,
    master_members: list[str],
    evidence_fingerprint: str | None,
    validation_policy_id: str,
    policy_fingerprint: str,
) -> dict[str, Any] | None:
    # Both exact identities and earlier attempt IDs must satisfy the same
    # source, ancestry and coverage rules before reusing a completed result.
    existing = db.get_automation_run_sync(run_id)
    for candidate_id, candidate in (
        (run_id, existing),
        (str((prior_run or {}).get("run_id") or ""), prior_run),
    ):
        if (
            not candidate
            or candidate.get("status") != "completed"
            or not candidate_id
            or candidate.get("run_id") != candidate_id
        ):
            continue
        matches, _ = _row_matches_market_universe_scope(
            candidate,
            run_id=candidate_id,
            task_key=task_key,
            trade_date=trade_date,
            master_provider_name=master_provider_name,
            daily_provider_name=daily_provider_name,
            legacy_candidate_ids=legacy_candidate_ids,
        )
        if not matches:
            continue
        valid, _ = validate_run_predecessor_ancestry(
            candidate,
            current_run_id=candidate_id,
            db=db,
            task_key=task_key,
            trade_date=trade_date,
            master_provider_name=master_provider_name,
            daily_provider_name=daily_provider_name,
            legacy_candidate_ids=legacy_candidate_ids,
        )
        if valid and is_qualified_market_universe_coverage_run(
            candidate,
            expected_snapshot_id=str(latest_master.get("snapshot_id") or "")
            if latest_master
            else None,
            expected_fingerprint=evidence_fingerprint,
            expected_policy_id=validation_policy_id,
            expected_policy_fingerprint=policy_fingerprint,
            expected_task_key=task_key,
            expected_panel_size=policy.panel_size,
            expected_member_count=len(master_members) if latest_master else None,
        ):
            return candidate
    return None


def record_market_sync(
    db,
    policy,
    *,
    finished_at: datetime | None = None,
    run_id: str,
    run_date: str,
    status: str,
    now: datetime,
    payload: dict[str, Any],
    source_ref: str | None = None,
) -> dict[str, Any]:
    inserter = db.insert_automation_run_if_absent_sync
    trade_scope = payload.get("trade_date")
    if trade_scope is None and status != "blocked":
        trade_scope = run_date
    rec_master = payload.get("security_master_provider")
    rec_daily = payload.get("daily_bar_provider")
    rec_task_key = payload.get("task_key")
    rec_legacy_ids = (
        market_universe_legacy_candidate_ids(
            master_provider_name=rec_master,
            daily_provider_name=rec_daily,
            trade_date=trade_scope,
            task_key=rec_task_key,
        )
        if rec_master and rec_daily and trade_scope
        else (rec_task_key,)
        if rec_task_key
        else None
    )
    current_run_id = run_id
    initial_run_id = run_id
    if status == "blocked":
        is_valid_caller, verified_predecessor = validate_run_predecessor_ancestry(
            {
                "payload": payload,
                "source_ref": source_ref,
                "run_type": MARKET_UNIVERSE_AUTOMATION_RUN_TYPE,
                "status": "blocked",
                "run_date": run_date,
            },
            current_run_id=run_id,
            pending_run_date=run_date,
            master_provider_name=rec_master,
            daily_provider_name=rec_daily,
        )
    else:
        is_valid_caller, verified_predecessor = validate_run_predecessor_ancestry(
            {"payload": payload, "source_ref": source_ref},
            current_run_id=run_id,
        )
    if not is_valid_caller:
        verified_predecessor = None
    target_predecessor = verified_predecessor

    max_attempts = 10
    for attempt in range(max_attempts):
        resolved_predecessor = (
            target_predecessor
            if target_predecessor and str(target_predecessor) != current_run_id
            else None
        )
        resolved_source_ref = resolved_predecessor or payload.get(
            "market_universe_snapshot_id"
        )
        payload["supersedes_run_id"] = resolved_predecessor
        payload["prior_run_id"] = resolved_predecessor

        run_dict = {
            "run_id": current_run_id,
            "run_type": MARKET_UNIVERSE_AUTOMATION_RUN_TYPE,
            "run_date": run_date,
            "status": status,
            "execution_mode": "market_data_ingestion",
            "started_at": now.isoformat(),
            "finished_at": (finished_at or now).isoformat(),
            "source_ref": resolved_source_ref,
            "payload": payload,
        }

        row, inserted = inserter(run_dict)
        if inserted:
            return row
        # Collision with existing terminal run! Atomic preservation.
        existing_status = str(row.get("status") or "")
        row_matches_scope, row_payload = _row_matches_market_universe_scope(
            row,
            run_id=str(row.get("run_id") or current_run_id),
            task_key=rec_task_key,
            trade_date=trade_scope,
            master_provider_name=rec_master,
            daily_provider_name=rec_daily,
            legacy_candidate_ids=rec_legacy_ids,
        )
        if (
            status == "completed"
            and existing_status == "completed"
            and row_matches_scope
            and is_qualified_market_universe_coverage_run(
                row,
                expected_snapshot_id=payload.get("market_universe_snapshot_id"),
                expected_fingerprint=payload.get("evidence_fingerprint"),
                expected_policy_id=payload.get("validation_policy_id"),
                expected_policy_fingerprint=payload.get("policy_fingerprint"),
                expected_task_key=payload.get("task_key"),
                expected_panel_size=policy.panel_size,
                expected_member_count=payload.get("market_universe_member_count"),
            )
        ):
            is_valid_ancestry, _ = validate_run_predecessor_ancestry(
                row,
                current_run_id=str(row.get("run_id") or current_run_id),
                db=db,
                task_key=rec_task_key,
                trade_date=trade_scope,
                master_provider_name=rec_master,
                daily_provider_name=rec_daily,
                legacy_candidate_ids=rec_legacy_ids,
            )
            if is_valid_ancestry:
                return row
        if status == "blocked" and existing_status == "blocked":
            if is_matching_pending_blocked_run(
                row,
                run_date=run_date,
                master_provider_name=rec_master,
                daily_provider_name=rec_daily,
            ):
                is_valid_ancestry, _ = validate_run_predecessor_ancestry(
                    row,
                    current_run_id=str(row.get("run_id") or current_run_id),
                    db=db,
                    pending_run_date=run_date,
                    master_provider_name=rec_master,
                    daily_provider_name=rec_daily,
                )
                if is_valid_ancestry:
                    return row

        colliding_id = str(row.get("run_id") or initial_run_id)
        row_task_key = row_payload.get("task_key")

        if status == "blocked":
            is_valid_ancestry, row_supersedes = validate_run_predecessor_ancestry(
                row,
                current_run_id=colliding_id,
                db=db,
                pending_run_date=run_date,
                master_provider_name=rec_master,
                daily_provider_name=rec_daily,
            )
        else:
            is_valid_ancestry, row_supersedes = validate_run_predecessor_ancestry(
                row,
                current_run_id=colliding_id,
                db=db,
                task_key=rec_task_key,
                trade_date=trade_scope,
                master_provider_name=rec_master,
                daily_provider_name=rec_daily,
                legacy_candidate_ids=rec_legacy_ids,
            )

        expected_task_key = payload.get("task_key")
        if expected_task_key:
            is_same_task = bool(
                isinstance(row_task_key, str) and row_task_key == expected_task_key
            )
        else:
            is_same_task = bool(row_task_key is None)

        if status == "blocked":
            is_valid_pending_cand = is_matching_pending_blocked_run(
                row,
                run_date=run_date,
                master_provider_name=rec_master,
                daily_provider_name=rec_daily,
            )
            if is_valid_pending_cand and is_valid_ancestry:
                if not target_predecessor:
                    target_predecessor = colliding_id
                elif row_supersedes and row_supersedes == target_predecessor:
                    target_predecessor = colliding_id
        else:
            if is_same_task and row_matches_scope and is_valid_ancestry:
                if not target_predecessor:
                    target_predecessor = colliding_id
                elif row_supersedes and row_supersedes == target_predecessor:
                    target_predecessor = colliding_id

        if status == "blocked":
            if attempt == 0:
                current_run_id = (
                    f"market_universe_sync:pending:{run_date}:{rec_master}:{rec_daily}"
                )
            else:
                attempt_fp = content_fingerprint(
                    {
                        "initial_run_id": initial_run_id,
                        "run_date": run_date,
                        "master": rec_master,
                        "daily": rec_daily,
                        "attempt": attempt + 1,
                    }
                )
                current_run_id = (
                    f"market_universe_sync:pending:{run_date}:{attempt_fp[:16]}"
                )
        else:
            attempt_fp = content_fingerprint(
                {
                    "initial_run_id": initial_run_id,
                    "colliding_run_id": colliding_id,
                    "target_predecessor": target_predecessor,
                    "attempt": attempt + 1,
                    "started_at": now.isoformat(),
                }
            )
            current_run_id = f"market_universe_sync:{trade_scope}:{attempt_fp[:16]}"

    raise RuntimeError(
        f"automation_run_collision_exhaustion: unable to allocate run identity after {max_attempts} attempts"
    )
