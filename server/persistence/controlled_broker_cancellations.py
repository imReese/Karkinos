"""Read historical broker cancellation evidence without creating or updating tables."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from server.contracts.controlled_broker_cancellation import cancellation_json_object
from server.persistence.connection import connect_sqlite


class ControlledBrokerCancellationStore:
    """Read-only access to commands and recovery claims from older databases."""

    def __init__(self, db_path: str | Path) -> None:
        self._path = Path(db_path)

    def schema_available(self) -> bool:
        return _table_exists(
            self._path,
            "controlled_broker_cancellation_commands",
        )

    def get(self, cancel_command_id: str) -> dict[str, Any] | None:
        if not self.schema_available():
            return None
        with closing(connect_sqlite(self._path, readonly=True)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                """
                SELECT * FROM controlled_broker_cancellation_commands
                WHERE cancel_command_id = ?
                LIMIT 1
                """,
                (str(cancel_command_id or ""),),
            ).fetchone()
        return _command_row(row) if row is not None else None

    def get_for_intent(self, submit_intent_id: str) -> dict[str, Any] | None:
        if not self.schema_available():
            return None
        with closing(connect_sqlite(self._path, readonly=True)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                """
                SELECT * FROM controlled_broker_cancellation_commands
                WHERE submit_intent_id = ?
                LIMIT 1
                """,
                (str(submit_intent_id or ""),),
            ).fetchone()
        return _command_row(row) if row is not None else None

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not self.schema_available():
            return []
        with closing(connect_sqlite(self._path, readonly=True)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT * FROM controlled_broker_cancellation_commands
                ORDER BY prepared_at_epoch_ms DESC, id DESC
                LIMIT ?
                """,
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [_command_row(row) for row in rows]

    def find_recovery(
        self,
        *,
        recovery_fingerprint: str,
        operator_approval_id: str,
    ) -> dict[str, Any] | None:
        if not _table_exists(
            self._path,
            "controlled_broker_cancellation_recovery_claims",
        ):
            return None
        with closing(connect_sqlite(self._path, readonly=True)) as connection:
            connection.row_factory = sqlite3.Row
            claim = connection.execute(
                """
                SELECT * FROM controlled_broker_cancellation_recovery_claims
                WHERE recovery_fingerprint = ? AND operator_approval_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (recovery_fingerprint, operator_approval_id),
            ).fetchone()
            if claim is None:
                return None
            command = connection.execute(
                """
                SELECT * FROM controlled_broker_cancellation_commands
                WHERE cancel_command_id = ? LIMIT 1
                """,
                (str(claim["cancel_command_id"]),),
            ).fetchone()
        if command is None:
            return None
        return {
            "recovery_claim_id": str(claim["recovery_claim_id"]),
            "status": str(claim["status"]),
            "result": cancellation_json_object(claim["result_json"]),
            "command": _command_row(command),
        }


def _table_exists(
    database_path: str | Path,
    table_name: str,
) -> bool:
    """Check schema availability without creating files or tables."""

    path = Path(database_path)
    if not path.exists():
        return False
    with closing(connect_sqlite(path, readonly=True)) as connection:
        row = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = ? LIMIT 1
            """,
            (table_name,),
        ).fetchone()
        return row is not None


def _command_row(
    row: sqlite3.Row | None,
) -> dict[str, Any]:
    """Map one SQLite row to the stable persistence record shape."""

    if row is None:
        return {}
    result = dict(row)
    result["payload"] = cancellation_json_object(result.get("payload_json"))
    result["result"] = cancellation_json_object(result.get("result_json"))
    result["last_query_result"] = cancellation_json_object(
        result.get("last_query_result_json")
    )
    return result
