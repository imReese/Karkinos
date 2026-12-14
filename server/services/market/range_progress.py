"""Resume validated daily-bar inputs without trusting a job's previous outcome."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from data.market.capture import read_provider_capture
from data.market.contracts import DailyBarRequest, MarketDataProviderDescriptor
from data.market.ingestion import DailyBarIngestionResult
from data.market.provider_requests import RequestProgress, range_progress
from data.market.quality import RESEARCH_STRICT_DAILY, evaluate_daily_bar_revision
from data.market.revision import (
    read_market_revision,
    read_market_revision_materialization,
)
from data.storage.objects import ContentAddressedObjectStore
from server.contracts.jobs import JobRun

_PREFIX = "market_range:"


@contextmanager
def range_job_progress(
    store: ContentAddressedObjectStore, job: JobRun, checkpoint: Callable[[str], None]
):
    """Store only hashes in the index. Raw responses stay in the private object store."""
    ref = job.failure_evidence_ref or ""
    identity = {"job_id": job.job_id, "input_fingerprint": job.input_fingerprint}
    parts: dict[str, str] = {}
    if ref.startswith(_PREFIX):
        saved = json.loads(store.read_bytes_by_id(ref.removeprefix(_PREFIX)))
        if saved.get("identity") != identity:
            raise ValueError("market_range_progress_job_mismatch")
        parts = saved["parts"]

    def put(payload):
        return store.put_bytes(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode()
        ).object_id

    def save(key: str, payload: dict[str, Any]) -> None:
        oid = put({"identity": identity, "key": key, "payload": payload})
        if parts.get(key) == oid:
            return
        parts[key] = oid
        checkpoint(_PREFIX + put({"identity": identity, "parts": parts}))

    def read(key: str) -> dict[str, Any] | None:
        if key not in parts:
            return None
        part = json.loads(store.read_bytes_by_id(parts[key]))
        if part.get("identity") != identity or part.get("key") != key:
            raise ValueError("market_range_progress_part_mismatch")
        return part["payload"]

    token = range_progress.set(RequestProgress(read, save))
    try:
        yield
    finally:
        range_progress.reset(token)


def remember_sources(sources: Mapping, checked_at: datetime | None) -> None:
    progress = range_progress.get()
    if progress is None:
        return
    for rows in sources.values():
        if not rows or not all(r.eligible_for_dataset_publication for r in rows):
            continue
        progress.save(
            "source:" + rows[0].capture.provider,
            {
                "checked_at": checked_at.isoformat() if checked_at else None,
                "capture": rows[0].capture.capture_id,
                "materials": [
                    [
                        row.materialization.materialization_id,
                        row.quality.checked_at.isoformat(),
                    ]
                    for row in rows
                ],
            },
        )


def restore_source(
    store: ContentAddressedObjectStore,
    descriptor: MarketDataProviderDescriptor,
    request: DailyBarRequest,
    expected: Mapping,
    normalizer: str,
    checked_at: datetime | None,
) -> tuple[DailyBarIngestionResult, ...] | None:
    progress = range_progress.get()
    if not progress:
        return None
    item = progress.read("source:" + descriptor.provider)
    if not item or item["checked_at"] != (
        checked_at.isoformat() if checked_at else None
    ):
        return None
    now = checked_at or datetime.now(timezone.utc)
    capture = read_provider_capture(store, store.resolve_ref(item["capture"]))
    if not timedelta(0) <= now - capture.completed_at < timedelta(days=1):
        return None
    if (
        capture.provider != descriptor.provider
        or capture.adapter_version != descriptor.adapter_version
        or capture.operation != "daily_bars"
        or json.loads(capture.request_json) != request.to_capture_request()
    ):
        raise ValueError("market_range_progress_capture_mismatch")
    result = []
    for day, (object_id, observed) in zip(
        sorted(expected), item["materials"], strict=True
    ):
        material = read_market_revision_materialization(
            store, store.resolve_ref(object_id)
        )
        revision = read_market_revision(store, material.revision_ref)
        original = datetime.fromisoformat(observed)
        if (
            material.capture_ref != capture.capture_ref
            or material.normalizer_version != normalizer
            or revision.partition_date != day
            or not capture.completed_at <= original <= now
        ):
            raise ValueError("market_range_progress_materialization_mismatch")
        quality = evaluate_daily_bar_revision(
            store,
            revision=revision,
            materialization=material,
            policy=RESEARCH_STRICT_DAILY,
            expected_instruments=expected[day],
            checked_at=original,
        )
        if quality.blocks_publication:
            raise ValueError("market_range_progress_quality_rejected")
        result.append(DailyBarIngestionResult(capture, revision, material, quality))
    return tuple(result)
