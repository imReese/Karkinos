"""Market and research HTTP schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class MarketQuote(BaseModel):
    symbol: str
    price: float
    volume: float | None = None
    timestamp: str | None = None
    asset_class: str | None = None


class WatchlistItem(BaseModel):
    symbol: str
    asset_class: str
    instrument_type: str | None = None
    identity_provenance: str | None = None
    name: str = ""
    is_holding: bool = False
    quantity: float | None = None
    avg_cost: float | None = None
    market_value: float | None = None
    unrealized_pnl: float | None = None
    realized_pnl: float | None = None
    last_snapshot_at: str | None = None


class WatchlistCreateRequest(BaseModel):
    symbol: str
    asset_class: str = "stock"
    instrument_type: (
        Literal[
            "stock",
            "etf",
            "open_end_fund",
            "gold",
            "bond",
            "index",
        ]
        | None
    ) = None


class KlineBar(BaseModel):
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class MarketHealthQuote(BaseModel):
    symbol: str
    asset_class: str
    instrument_type: str | None = None
    identity_provenance: str | None = None
    name: str | None = None
    display_name: str | None = None
    timestamp: str | None = None
    price: float | None = None
    previous_close: float | None = None
    daily_change: float | None = None
    daily_change_pct: float | None = None
    change: float | None = None
    change_pct: float | None = None
    pct_chg: float | None = None
    quote_status: str = "unknown"
    quote_source: str | None = None
    quote_age_seconds: int | None = None
    stale_reason: str | None = None
    last_refresh_attempt: str | None = None
    last_refresh_error: str | None = None
    using_persistent_cache: bool = False
    nav_date: str | None = None


class MarketDataHealthResponse(BaseModel):
    quotes: list[MarketHealthQuote]
    market_open: bool = False
    refresh_policy: str = "cache_only"
    provider_status: str = "unknown"
    provider_name: str = "unknown"
    provider_configured: bool = False
    provider_requires_token: bool = False
    provider_supports_funds: bool | None = None
    provider_last_error: str | None = None
    provider_timeout_seconds: float | None = None
    next_action: str | None = None
    metadata_configured_count: int = 0
    source_health: str = "unknown"
    cache_age_seconds: int | None = None
    latest_quote_timestamp: str | None = None
    last_refresh_attempt: str | None = None
    last_refresh_error: str | None = None
    stale_symbols_count: int = 0
    stale_symbols_sample: list[str] = Field(default_factory=list)
    real_data_available: bool = False
    has_persistent_cache: bool = False
    latest_persistent_quote_timestamp: str | None = None
    persistent_cache_status: str = "unknown"


class VerifiedSourcePairCount(BaseModel):
    primary: str
    comparison: str
    count: int = 0


class VerifiedSourceProviderCount(BaseModel):
    provider: str
    count: int = 0


class VerifiedSourceLatestResolution(BaseModel):
    timestamp: str
    outcome: str
    source_policy_id: str
    selected_pair: dict[str, str] | None = None
    selected_provider: str | None = None
    unavailable_providers: list[str] = Field(default_factory=list)
    result_ref: str | None = None
    error_type: str | None = None


class VerifiedSourceHealthResponse(BaseModel):
    schema_version: str = "karkinos.market_source_health.v1"
    status: str = "no_samples"
    window_limit: int = 100
    sample_count: int = 0
    invalid_event_count: int = 0
    outcome_counts: dict[str, int] = Field(default_factory=dict)
    failover_count: int = 0
    matched_after_failover_count: int = 0
    deferred_count: int = 0
    attempted_pair_counts: list[VerifiedSourcePairCount] = Field(default_factory=list)
    selected_pair_counts: list[VerifiedSourcePairCount] = Field(default_factory=list)
    unavailable_provider_counts: list[VerifiedSourceProviderCount] = Field(
        default_factory=list
    )
    source_policy_ids: list[str] = Field(default_factory=list)
    latest: VerifiedSourceLatestResolution | None = None


class MarketDailyProviderBudgetUsage(BaseModel):
    used: int
    limit: int
    remaining: int


class SDKEndpointUsage(BaseModel):
    transport_failures: int = 0
    deprioritized_until: str | None = None
    limits: dict[str, int]
    used: int
    minute_used: int
    hour_used: int
    completed: int
    failed: int
    deferred: int
    last_success_at: str | None
    last_error: str | None
    last_error_at: str | None
    retry_at: str | None
    reason: str | None
    background_retry_at: str | None
    background_reason: str | None


class MarketRequestUsage(BaseModel):
    mode: Literal["enforce", "observe", "next_day"]
    enforcing: bool
    first_day: str | None
    since: str | None
    endpoints: dict[str, SDKEndpointUsage]


class DeferredMarketJobs(BaseModel):
    count: int
    next_at: str | None
    history_jobs_at_provider_limit: int
    attempt_limit_per_job_provider: int


class MarketDailyProviderBudgetResponse(BaseModel):
    schema_version: str = "karkinos.market_daily_provider_budget.v1"
    scope: Literal["managed_daily_market_jobs"]
    shanghai_date: str
    reset_at: str
    groups: dict[str, MarketDailyProviderBudgetUsage]
    sdk: MarketRequestUsage
    priority_demand: dict[str, int]
    history_remaining: dict[str, int]
    delayed: DeferredMarketJobs


class DailyCollectionQualityReportResponse(BaseModel):
    quality_id: str
    status: Literal["pass", "degraded", "blocked"]
    policy_id: str
    checked_at: str
    provider: str | None = None
    revision_id: str
    materialization_id: str
    observed_instrument_count: int
    expected_instrument_count: int | None = None
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)


class DailyCollectionQualityRunResponse(BaseModel):
    job_id: str
    trade_date: str | None = None
    instrument: dict[str, str] | None = None
    source_policy_id: str | None = None
    observation_round: str | None = None
    job_status: Literal["queued", "running", "succeeded", "failed"]
    attempt: int
    created_at: str
    updated_at: str
    error: str | None = None
    result_ref: str | None = None
    failure_evidence_ref: str | None = None
    quality_read_status: Literal["not_recorded", "available", "unreadable"]
    quality_attribution_status: Literal[
        "not_checked", "verified", "unreadable", "mismatch"
    ]
    quality: DailyCollectionQualityReportResponse | None = None


class QuoteFetchRunResponse(BaseModel):
    run_id: str
    trigger: str
    provider: str | None = None
    asset_type: str | None = None
    status: str
    started_at: str
    finished_at: str | None = None
    symbol_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    cache_hit_count: int = 0
    error_message: str | None = None
    metadata: dict[str, Any] | None = None


class MarketCalendarDayResponse(BaseModel):
    schema_version: str
    date: str
    day_type: str
    reason_code: str
    reason: str
    is_trading_day: bool


class MarketCalendarSnapshotResponse(BaseModel):
    schema_version: str = "karkinos.market_calendar.v1"
    exchange: str
    year: int
    provider: str
    status: str
    trading_day_count: int = 0
    closed_day_count: int = 0
    source_fingerprint: str | None = None
    official_verification_status: str = "unverified"
    official_source_url: str | None = None
    verification_source_fingerprint: str | None = None
    official_source_fingerprint: str | None = None
    official_verified_at: str | None = None
    official_verified_by: str | None = None
    limitations: list[str] = Field(default_factory=list)
    days: list[MarketCalendarDayResponse] = Field(default_factory=list)
    updated_at: str | None = None


class MarketCalendarSyncRequest(BaseModel):
    exchange: str = "SSE"
    year: int = 2026
    provider: str | None = None


class MarketCalendarVerificationRequest(BaseModel):
    exchange: str = "SSE"
    year: int = 2026
    expected_source_fingerprint: str
    verification_status: Literal["unverified", "needs_review", "verified"]
    official_source_url: str | None = None
    official_source_fingerprint: str | None = None
    verified_by: str | None = None
    review_notes: str | None = None
    day_labels: dict[str, str] = Field(default_factory=dict)


class ResearchBoardItem(BaseModel):
    symbol: str
    asset_class: str
    name: str = ""
    is_holding: bool = False
    quantity: float | None = None
    avg_cost: float | None = None
    market_value: float | None = None
    unrealized_pnl: float | None = None
    realized_pnl: float | None = None
    last_snapshot_at: str | None = None
    price: float | None = None
    volume: float | None = None
    research_count: int = 0
    last_research_at: str | None = None


class ResearchBoardResponse(BaseModel):
    items: list[ResearchBoardItem]
    health: MarketDataHealthResponse


class ResearchNoteCreate(BaseModel):
    symbol: str
    asset_class: str = "stock"
    entry_kind: str = "note"
    title: str
    content: str
    priority: str = "normal"
    event_date: str | None = None


class ResearchNoteUpdate(BaseModel):
    entry_kind: str = "note"
    title: str
    content: str
    priority: str = "normal"
    event_date: str | None = None


class ResearchNoteResponse(BaseModel):
    id: int
    symbol: str
    asset_class: str = "stock"
    entry_kind: str
    title: str
    content: str
    priority: str = "normal"
    event_date: str | None = None
    created_at: str
    updated_at: str


class ResearchNoteListResponse(BaseModel):
    items: list[ResearchNoteResponse]
