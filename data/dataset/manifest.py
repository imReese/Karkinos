"""不可变 Dataset Manifest 的发布与读取。

Dataset Snapshot 是内存中的 PIT selection：

    DailyBarDatasetSnapshot

Manifest 将这份 selection 编码成稳定、规范的 JSON，并存入
ContentAddressedObjectStore：

    DailyBarDatasetSnapshot
        ↓
    canonical JSON
        ↓
    ObjectRef
        ↓
    DatasetRef

DatasetRef 的 identity 就是 manifest bytes 的内容地址。

本模块不负责：

- 解析哪些 MarketRevision 应当被选择；
- 判断交易日覆盖是否完整；
- 查询 Provider；
- 维护 latest/current Dataset；
- 读取 Market Data Parquet；
- 执行 Research。

这些职责分别属于 resolver.py、catalog.py 和 reader.py。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any, Mapping

from core.types import InstrumentKey, InstrumentType
from data.dataset.model import (
    DATASET_KIND_DAILY_BARS,
    DailyBarDatasetMembership,
    DailyBarDatasetPartition,
    DailyBarDatasetSnapshot,
    DatasetRef,
)
from data.storage.objects import (
    ContentAddressedObjectStore,
    ObjectStoreError,
)

# 旧 manifest 的 `schema_version` 仍出现在已发布的数据里。
# 新写入的 manifest 不再携带版本号；读取时只接受这个命名空间前缀，
# 结构由字段本身决定。
_LEGACY_SCHEMA_PREFIX = "karkinos.dataset_manifest."


class DatasetManifestError(RuntimeError):
    """Dataset Manifest 基础异常。"""


class DatasetManifestIntegrityError(DatasetManifestError):
    """Dataset Manifest 无法通过完整性或语义验证。"""


def publish_daily_bar_dataset_manifest(
    store: ContentAddressedObjectStore,
    snapshot: DailyBarDatasetSnapshot,
) -> DatasetRef:
    """发布一份不可变的日线 PIT Dataset Manifest。

    相同 Snapshot 会生成完全相同的 canonical JSON，
    因此得到相同的 DatasetRef。

    Manifest 不包含 published_at、created_at 等运行时字段，
    避免同一个逻辑 Dataset 因发布时间不同而产生不同 identity。
    """
    if not isinstance(
        snapshot,
        DailyBarDatasetSnapshot,
    ):
        raise TypeError("dataset_manifest_snapshot_invalid")

    payload = serialize_daily_bar_dataset_manifest(snapshot)

    manifest_ref = store.put_bytes(payload)

    return DatasetRef(manifest_ref=manifest_ref)


def read_daily_bar_dataset_manifest(
    store: ContentAddressedObjectStore,
    ref: DatasetRef,
) -> DailyBarDatasetSnapshot:
    """读取并验证一个 Dataset Manifest。

    验证包括：

    1. Content-addressed Object 完整性；
    2. JSON 格式；
    3. Dataset kind；
    4. Snapshot 结构与 domain invariants；
    5. JSON 是否采用唯一 canonical encoding。

    旧 manifest 可能带 `schema_version`；读取时接受该标记，
    但不再据此分支。新 manifest 不写版本号。
    """
    if not isinstance(
        ref,
        DatasetRef,
    ):
        raise TypeError("dataset_manifest_ref_invalid")

    try:
        payload = store.read_bytes(ref.manifest_ref)
    except ObjectStoreError as exc:
        raise DatasetManifestIntegrityError(
            "dataset_manifest_object_unreadable"
        ) from exc

    value = _decode_manifest_json(payload)
    try:
        canonical_payload = _canonical_json(value)
    except DatasetManifestError as exc:
        raise DatasetManifestIntegrityError("dataset_manifest_not_canonical") from exc

    if payload != canonical_payload:
        raise DatasetManifestIntegrityError("dataset_manifest_not_canonical")

    del payload, canonical_payload
    return _snapshot_from_payload(value)


def serialize_daily_bar_dataset_manifest(
    snapshot: DailyBarDatasetSnapshot,
) -> bytes:
    """把 Dataset Snapshot 编码成唯一 canonical JSON bytes。"""
    if not isinstance(
        snapshot,
        DailyBarDatasetSnapshot,
    ):
        raise TypeError("dataset_manifest_snapshot_invalid")

    instrument_payloads: dict[InstrumentKey, dict[str, Any]] = {}
    payload: dict[str, Any] = {
        "kind": snapshot.kind,
        "start_date": (snapshot.start_date.isoformat()),
        "end_date": (snapshot.end_date.isoformat()),
        "cutoff": _format_utc_instant(snapshot.cutoff),
        "resolver_policy_id": (snapshot.resolver_policy_id),
        "market_schema_version": (snapshot.market_schema_version),
        "instruments": [
            _instrument_payload(instrument, instrument_payloads=instrument_payloads)
            for instrument in snapshot.instruments
        ],
        "partitions": [
            _partition_payload(
                partition,
                instrument_payloads=instrument_payloads,
            )
            for partition in snapshot.partitions
        ],
        "corporate_action_observation_ids": list(
            snapshot.corporate_action_observation_ids
        ),
        "universe_policy_id": snapshot.universe_policy_id,
        "session_memberships": [
            _membership_payload(item, instrument_payloads=instrument_payloads)
            for item in snapshot.session_memberships
        ],
        "verification_required": snapshot.verification_required,
    }

    return _canonical_json(payload)


def _membership_payload(
    item: DailyBarDatasetMembership,
    *,
    instrument_payloads: dict[InstrumentKey, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "partition_date": item.partition_date.isoformat(),
        "instruments": [
            _instrument_payload(key, instrument_payloads=instrument_payloads)
            for key in item.instruments
        ],
        "available_at": _format_utc_instant(item.available_at),
        "source_observation_ids": list(item.source_observation_ids),
        "decision_at": _format_utc_instant(item.decision_at)
        if item.decision_at
        else None,
        "maintenance_instruments": [
            _instrument_payload(key, instrument_payloads=instrument_payloads)
            for key in item.maintenance_instruments
        ],
    }


def deserialize_daily_bar_dataset_manifest(
    payload: bytes,
) -> DailyBarDatasetSnapshot:
    """从 canonical Dataset Manifest bytes 重建 Snapshot。

    本函数验证 manifest 的 schema 和 domain 语义，但不会访问
    ObjectStore 中被引用的 Revision / Materialization。
    """
    return _snapshot_from_payload(_decode_manifest_json(payload))


def _snapshot_from_payload(value: object) -> DailyBarDatasetSnapshot:
    root = _require_object(
        value,
        field="root",
    )

    _require_allowed_keys(
        root,
        required={
            "kind",
            "start_date",
            "end_date",
            "cutoff",
            "resolver_policy_id",
            "market_schema_version",
            "instruments",
            "partitions",
        },
        optional={
            "schema_version",
            "corporate_action_observation_ids",
            "universe_policy_id",
            "session_memberships",
            "verification_required",
        },
        field="root",
    )

    legacy_schema_version = root.get("schema_version")
    if legacy_schema_version is not None and not _require_text(
        legacy_schema_version,
        field="schema_version",
    ).startswith(_LEGACY_SCHEMA_PREFIX):
        raise DatasetManifestIntegrityError("dataset_manifest_schema_unsupported")

    verification_required = root.get("verification_required", True)
    if not isinstance(verification_required, bool):
        raise DatasetManifestIntegrityError(
            "dataset_manifest_verification_required_invalid"
        )

    kind = _require_text(
        root["kind"],
        field="kind",
    )

    if kind != DATASET_KIND_DAILY_BARS:
        raise DatasetManifestIntegrityError("dataset_manifest_kind_unsupported")

    instruments_value = _require_list(
        root["instruments"],
        field="instruments",
    )

    partitions_value = _require_list(
        root["partitions"],
        field="partitions",
    )

    instrument_keys: dict[tuple[str, InstrumentType], InstrumentKey] = {}
    instruments = tuple(
        _instrument_from_payload(item, instrument_keys=instrument_keys)
        for item in instruments_value
    )

    partitions = tuple(
        _partition_from_payload(
            item,
            instrument_keys=instrument_keys,
        )
        for item in partitions_value
    )

    if not verification_required and any(
        partition.verification_id is not None for partition in partitions
    ):
        raise DatasetManifestIntegrityError(
            "dataset_manifest_single_source_verification_present"
        )

    corporate_action_observation_ids = tuple(
        _require_text(item, field="corporate_action_observation_id")
        for item in _require_list(
            root.get("corporate_action_observation_ids", []),
            field="corporate_action_observation_ids",
        )
    )

    session_memberships = tuple(
        _membership_from_payload(item, instrument_keys=instrument_keys)
        for item in _require_list(
            root.get("session_memberships", []),
            field="session_memberships",
        )
    )

    universe_policy_id_value = root.get("universe_policy_id")
    universe_policy_id = (
        None
        if universe_policy_id_value is None
        else _require_text(universe_policy_id_value, field="universe_policy_id")
    )

    try:
        return DailyBarDatasetSnapshot(
            start_date=_parse_date(
                root["start_date"],
                field="start_date",
            ),
            end_date=_parse_date(
                root["end_date"],
                field="end_date",
            ),
            cutoff=_parse_utc_instant(
                root["cutoff"],
                field="cutoff",
            ),
            instruments=instruments,
            resolver_policy_id=_require_text(
                root["resolver_policy_id"],
                field="resolver_policy_id",
            ),
            market_schema_version=_require_text(
                root["market_schema_version"],
                field="market_schema_version",
            ),
            partitions=partitions,
            corporate_action_observation_ids=corporate_action_observation_ids,
            session_memberships=session_memberships,
            universe_policy_id=universe_policy_id,
            verification_required=verification_required,
        )
    except DatasetManifestIntegrityError:
        raise
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise DatasetManifestIntegrityError(
            "dataset_manifest_semantics_invalid"
        ) from exc


def _instrument_payload(
    instrument: InstrumentKey,
    *,
    instrument_payloads: dict[InstrumentKey, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if instrument_payloads is not None and instrument in instrument_payloads:
        return instrument_payloads[instrument]
    payload = {
        "symbol": instrument.symbol,
        "instrument_type": (instrument.instrument_type.value),
    }
    if instrument_payloads is not None:
        instrument_payloads[instrument] = payload
    return payload


def _partition_payload(
    partition: DailyBarDatasetPartition,
    *,
    instrument_payloads: dict[InstrumentKey, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "partition_date": partition.partition_date.isoformat(),
        "provider": partition.provider,
        "revision_id": partition.revision_id,
        "materialization_id": partition.materialization_id,
    }
    if partition.verification_id is not None:
        payload["verification_id"] = partition.verification_id
    if partition.instruments:
        payload["instruments"] = [
            _instrument_payload(key, instrument_payloads=instrument_payloads)
            for key in partition.instruments
        ]
    return payload


def _membership_from_payload(
    value: object,
    *,
    instrument_keys: dict[tuple[str, InstrumentType], InstrumentKey] | None = None,
) -> DailyBarDatasetMembership:
    payload = _require_object(value, field="membership")
    _require_exact_keys(
        payload,
        {
            "partition_date",
            "instruments",
            "available_at",
            "source_observation_ids",
            "decision_at",
            "maintenance_instruments",
        },
        field="membership",
    )
    return DailyBarDatasetMembership(
        partition_date=_parse_date(payload["partition_date"], field="membership_date"),
        instruments=tuple(
            _instrument_from_payload(item, instrument_keys=instrument_keys)
            for item in _require_list(
                payload["instruments"], field="membership_instruments"
            )
        ),
        available_at=_parse_utc_instant(
            payload["available_at"], field="membership_available_at"
        ),
        source_observation_ids=tuple(
            _require_text(item, field="membership_observation_id")
            for item in _require_list(
                payload["source_observation_ids"], field="membership_observation_ids"
            )
        ),
        decision_at=_parse_utc_instant(
            payload["decision_at"], field="membership_decision_at"
        )
        if payload["decision_at"] is not None
        else None,
        maintenance_instruments=tuple(
            _instrument_from_payload(item, instrument_keys=instrument_keys)
            for item in _require_list(
                payload["maintenance_instruments"],
                field="membership_maintenance_instruments",
            )
        ),
    )


def bind_stock_master_observation(
    store: ContentAddressedObjectStore, snapshot: Mapping[str, Any]
) -> str:
    """Copy an existing content-addressed stock-master observation into CAS.

    Its identity and capture times stay unchanged. This does not convert a
    current-active master into historical membership evidence.
    """
    core = dict(snapshot)
    identity = core.pop("snapshot_id", None)
    if core.get("schema_version") not in {
        "karkinos.market_universe_snapshot.v2",
        "karkinos.market_universe_snapshot.v3",
    }:
        raise DatasetManifestError("dataset_membership_observation_time_unknown")
    ref = store.put_bytes(_canonical_json(core))
    if ref.object_id != identity:
        raise DatasetManifestError("dataset_membership_observation_identity_mismatch")
    return ref.object_id


def _instrument_from_payload(
    value: object,
    *,
    instrument_keys: dict[tuple[str, InstrumentType], InstrumentKey] | None = None,
) -> InstrumentKey:
    payload = _require_object(
        value,
        field="instrument",
    )

    _require_exact_keys(
        payload,
        {
            "symbol",
            "instrument_type",
        },
        field="instrument",
    )

    symbol = _require_text(
        payload["symbol"],
        field="instrument_symbol",
    )

    instrument_type_text = _require_text(
        payload["instrument_type"],
        field="instrument_type",
    )

    try:
        instrument_type = InstrumentType(instrument_type_text)
    except ValueError as exc:
        raise DatasetManifestIntegrityError(
            "dataset_manifest_instrument_type_invalid"
        ) from exc

    try:
        identity = symbol, instrument_type
        if instrument_keys is not None and identity in instrument_keys:
            return instrument_keys[identity]
        instrument = InstrumentKey(
            symbol=symbol,
            instrument_type=instrument_type,
        )
        if instrument_keys is not None:
            instrument_keys[identity] = instrument
        return instrument
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise DatasetManifestIntegrityError(
            "dataset_manifest_instrument_invalid"
        ) from exc


def _partition_from_payload(
    value: object,
    *,
    instrument_keys: dict[tuple[str, InstrumentType], InstrumentKey] | None = None,
) -> DailyBarDatasetPartition:
    payload = _require_object(
        value,
        field="partition",
    )
    _require_allowed_keys(
        payload,
        required={
            "partition_date",
            "provider",
            "revision_id",
            "materialization_id",
        },
        optional={"verification_id", "instruments"},
        field="partition",
    )

    try:
        return DailyBarDatasetPartition(
            partition_date=_parse_date(
                payload["partition_date"],
                field="partition_date",
            ),
            provider=_require_text(
                payload["provider"],
                field="partition_provider",
            ),
            revision_id=_require_text(
                payload["revision_id"],
                field="revision_id",
            ),
            materialization_id=_require_text(
                payload["materialization_id"],
                field="materialization_id",
            ),
            verification_id=(
                None
                if "verification_id" not in payload
                else _require_text(
                    payload["verification_id"],
                    field="verification_id",
                )
            ),
            instruments=tuple(
                _instrument_from_payload(item, instrument_keys=instrument_keys)
                for item in _require_list(
                    payload["instruments"], field="shard_instruments"
                )
            )
            if "instruments" in payload
            else (),
        )
    except DatasetManifestIntegrityError:
        raise
    except (TypeError, ValueError) as exc:
        raise DatasetManifestIntegrityError(
            "dataset_manifest_partition_invalid"
        ) from exc


def _decode_manifest_json(payload: bytes) -> object:
    if not isinstance(
        payload,
        bytes,
    ):
        raise TypeError("dataset_manifest_payload_must_be_bytes")

    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DatasetManifestIntegrityError("dataset_manifest_utf8_invalid") from exc

    # A large manifest repeats the same stock descriptors in thousands of
    # shards and memberships. Share only exact pairs within this decode.
    instruments: dict[tuple[str, str], dict[str, Any]] = {}

    def share_instrument(item):
        if len(item) == 2:
            symbol, kind = item.get("symbol"), item.get("instrument_type")
            if isinstance(symbol, str) and isinstance(kind, str):
                return instruments.setdefault((symbol, kind), item)
        return item

    try:
        return json.loads(text, object_hook=share_instrument)
    except json.JSONDecodeError as exc:
        raise DatasetManifestIntegrityError("dataset_manifest_json_invalid") from exc


def _canonical_json(
    value: object,
) -> bytes:
    """生成稳定的 JSON bytes。

    sort_keys 固定 object key 顺序；
    separators 去掉无语义空白；
    ensure_ascii=False 保持 UTF-8；
    allow_nan=False 防止非标准 JSON 数值。
    """
    try:
        text = json.dumps(
            value,
            sort_keys=True,
            separators=(
                ",",
                ":",
            ),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise DatasetManifestError(
            "dataset_manifest_json_serialization_failed"
        ) from exc

    return text.encode("utf-8")


def _format_utc_instant(
    value: datetime,
) -> str:
    """使用唯一 UTC 表示写入 manifest。"""
    if not isinstance(
        value,
        datetime,
    ):
        raise TypeError("dataset_manifest_datetime_invalid")

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("dataset_manifest_datetime_naive")

    utc = value.astimezone(timezone.utc)

    return utc.isoformat(timespec="microseconds").replace(
        "+00:00",
        "Z",
    )


def _parse_utc_instant(
    value: object,
    *,
    field: str,
) -> datetime:
    text = _require_text(
        value,
        field=field,
    )

    # v1 manifest 固定使用 UTC 的 Z 表示。
    if not text.endswith("Z"):
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_invalid")

    try:
        result = datetime.fromisoformat(text[:-1] + "+00:00")
    except ValueError as exc:
        raise DatasetManifestIntegrityError(
            f"dataset_manifest_{field}_invalid"
        ) from exc

    result = result.astimezone(timezone.utc)

    # 拒绝语义相同但编码方式不同的时间字符串，
    # 保证一份 Snapshot 只有一种 manifest 表达。
    if _format_utc_instant(result) != text:
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_not_canonical")

    return result


def _parse_date(
    value: object,
    *,
    field: str,
) -> date:
    text = _require_text(
        value,
        field=field,
    )

    try:
        result = date.fromisoformat(text)
    except ValueError as exc:
        raise DatasetManifestIntegrityError(
            f"dataset_manifest_{field}_invalid"
        ) from exc

    if result.isoformat() != text:
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_not_canonical")

    return result


def _require_object(
    value: object,
    *,
    field: str,
) -> dict[str, object]:
    if not isinstance(
        value,
        dict,
    ):
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_must_be_object")

    if not all(isinstance(key, str) for key in value):
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_keys_invalid")

    return value


def _require_list(
    value: object,
    *,
    field: str,
) -> list[object]:
    if not isinstance(
        value,
        list,
    ):
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_must_be_list")

    return value


def _require_text(
    value: object,
    *,
    field: str,
) -> str:
    if not isinstance(
        value,
        str,
    ):
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_must_be_text")

    normalized = value.strip()

    if not normalized:
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_missing")

    return normalized


def _require_allowed_keys(
    value: dict[str, object],
    *,
    required: set[str],
    optional: set[str],
    field: str,
) -> None:
    keys = set(value)
    if not required.issubset(keys) or not keys.issubset(required | optional):
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_fields_invalid")


def _require_exact_keys(
    value: dict[str, object],
    expected: set[str],
    *,
    field: str,
) -> None:
    if set(value) != expected:
        raise DatasetManifestIntegrityError(f"dataset_manifest_{field}_fields_invalid")
