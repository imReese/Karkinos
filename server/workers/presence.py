"""Persist process liveness separately from job success or financial readiness."""

from __future__ import annotations

import asyncio
import contextlib
import os
from datetime import datetime, timezone

from server.persistence.connection import is_sqlite_lock_contention


async def run_with_presence(controls, key: str, owner: str, work) -> None:
    instance = os.environ.get(
        f"KARKINOS_{key.removesuffix('_heartbeat').upper()}_INSTANCE"
    )

    def write(status):
        controls.set_value(
            key,
            {
                "status": status,
                "owner": owner,
                "as_of": datetime.now(timezone.utc).isoformat(),
                "release_sha": os.environ.get("KARKINOS_RELEASE_SHA"),
                "instance": instance,
                "source_revision": os.environ.get("KARKINOS_DEV_REVISION"),
            },
        )

    async def heartbeat():
        while True:
            try:
                write("ready")
            except Exception as exc:
                if not is_sqlite_lock_contention(exc):
                    raise
                # A blocked heartbeat is not a successful readiness observation.
                # Retry the write without cancelling otherwise healthy job work.
                await asyncio.sleep(1)
                continue
            await asyncio.sleep(20)

    try:
        async with asyncio.TaskGroup() as group:
            pulse = group.create_task(heartbeat())

            async def run():
                try:
                    await work
                finally:
                    pulse.cancel()

            group.create_task(run())
    finally:
        # Stale timestamps also report worker loss when the database is locked.
        with contextlib.suppress(Exception):
            write("stopped")
