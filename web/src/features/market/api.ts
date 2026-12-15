import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import {
  apiClient,
  deleteJson,
  postJson,
  putJson,
} from '../../shared/api/client';
import { visiblePersistedProjectionRefetchInterval } from '../../shared/api/query-policy';

export type MarketHealthQuote = {
  symbol: string;
  asset_class: string;
  instrument_type?: string | null;
  identity_provenance?: string | null;
  name?: string | null;
  display_name?: string | null;
  timestamp: string | null;
  price: number | null;
  previous_close?: number | null;
  daily_change?: number | null;
  daily_change_pct?: number | null;
  change?: number | null;
  change_pct?: number | null;
  pct_chg?: number | null;
  quote_status:
    | 'cache'
    | 'confirmed'
    | 'confirmed_nav_missing'
    | 'estimated'
    | 'live'
    | 'missing'
    | 'stale'
    | 'error'
    | 'unknown';
  quote_source: string | null;
  quote_age_seconds: number | null;
  stale_reason: string | null;
  last_refresh_attempt: string | null;
  last_refresh_error: string | null;
  using_persistent_cache?: boolean;
  nav_date?: string | null;
};

export type MarketDataHealthResponse = {
  quotes: MarketHealthQuote[];
  market_open: boolean;
  refresh_policy: string;
  provider_status: string;
  provider_name: string;
  provider_configured: boolean;
  provider_requires_token: boolean;
  provider_supports_funds: boolean | null;
  provider_last_error: string | null;
  provider_timeout_seconds: number | null;
  next_action: string | null;
  metadata_configured_count: number;
  source_health: string;
  cache_age_seconds: number | null;
  latest_quote_timestamp: string | null;
  last_refresh_attempt: string | null;
  last_refresh_error: string | null;
  stale_symbols_count: number;
  stale_symbols_sample: string[];
  real_data_available?: boolean;
  has_persistent_cache?: boolean;
  latest_persistent_quote_timestamp?: string | null;
  persistent_cache_status?: string;
};

export type ResearchBoardItem = {
  symbol: string;
  asset_class: string;
  name: string;
  is_holding: boolean;
  quantity: number | null;
  avg_cost: number | null;
  market_value: number | null;
  unrealized_pnl: number | null;
  realized_pnl: number | null;
  last_snapshot_at: string | null;
  price: number | null;
  volume: number | null;
  research_count: number;
  last_research_at: string | null;
};

export type ResearchBoardResponse = {
  items: ResearchBoardItem[];
  health: MarketDataHealthResponse;
};

export type ResearchNoteResponse = {
  id: number;
  symbol: string;
  asset_class: string;
  entry_kind: string;
  title: string;
  content: string;
  priority: string;
  event_date: string | null;
  created_at: string;
  updated_at: string;
};

export type ResearchNoteListResponse = {
  items: ResearchNoteResponse[];
};

export type KlineBar = {
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

export type MarketQuoteRefreshResult = {
  symbol: string;
  asset_class?: string;
  status: 'refreshed' | 'stale' | 'failed' | 'skipped';
  quote_timestamp: string | null;
  quote_source: string | null;
  quote_age_seconds: number | null;
  error: string | null;
  reason: string | null;
  last_refresh_attempt: string | null;
  last_refresh_error: string | null;
  using_persistent_cache?: boolean;
};

export type MarketQuoteRefreshResponse = {
  requested_symbols: string[];
  refreshed: MarketQuoteRefreshResult[];
  failed: MarketQuoteRefreshResult[];
  skipped: MarketQuoteRefreshResult[];
  refresh_policy: string;
  market_open: boolean;
  started_at: string;
  completed_at: string;
  duration_ms: number;
  quote_status: 'live' | 'stale' | 'partial' | 'error';
  last_refresh_attempt: string | null;
  last_refresh_error: string | null;
  message: string;
  real_data_available?: boolean;
  has_persistent_cache?: boolean;
};

export type QuoteFetchRun = {
  run_id: string;
  trigger: string;
  provider: string | null;
  asset_type: string | null;
  status: string;
  started_at: string;
  finished_at: string | null;
  symbol_count: number;
  success_count: number;
  failure_count: number;
  cache_hit_count: number;
  error_message: string | null;
  metadata: Record<string, unknown> | null;
};

export type DailyCollectionQualityRun = {
  job_id: string;
  trade_date: string | null;
  instrument: { symbol: string; instrument_type: string } | null;
  observation_round: string | null;
  job_status: 'queued' | 'running' | 'succeeded' | 'failed';
  attempt: number;
  error: string | null;
  quality_read_status: 'not_recorded' | 'available' | 'unreadable';
  quality_attribution_status:
    'not_checked' | 'verified' | 'unreadable' | 'mismatch';
  quality: {
    status: 'pass' | 'degraded' | 'blocked';
    provider: string | null;
    checked_at: string;
  } | null;
};

export type MarketDailyProviderBudget = {
  scope: 'managed_daily_market_jobs';
  history_remaining?: Record<string, number>;
  priority_demand?: Record<string, number>;
  delayed?: {
    count: number;
    next_at: string | null;
    history_jobs_at_provider_limit?: number;
    attempt_limit_per_job_provider?: number;
  };
  sdk?: {
    mode: 'observe' | 'enforce' | 'next_day';
    enforcing: boolean;
    first_day: string | null;
    since?: string | null;
    endpoints: Record<
      string,
      {
        limits: Partial<
          Record<
            | 'daily'
            | 'minute'
            | 'hour'
            | 'background_daily'
            | 'background_minute',
            number
          >
        >;
        used: number;
        minute_used: number;
        hour_used: number;
        completed: number;
        failed: number;
        deferred: number;
        reason: string | null;
        retry_at: string | null;
        background_reason: string | null;
        background_retry_at: string | null;
        transport_failures?: number;
        deprioritized_until?: string | null;
        last_success_at: string | null;
        last_error: string | null;
        last_error_at: string | null;
      }
    >;
  };
  shanghai_date: string;
  reset_at: string;
  groups: Record<string, { used: number; limit: number; remaining: number }>;
};

export type ConfirmedFundNavRefreshResponse = {
  schema_version: 'karkinos.confirmed_fund_nav_refresh.v1';
  request_id: string;
  idempotent_replay: boolean;
  status: string;
  next_manual_action: string;
  requested_symbols: string[];
  refreshed_symbols: string[];
  skipped_symbols: string[];
  failed_symbols: Record<string, string>;
  run: QuoteFetchRun;
  valuation_snapshot_id: string | null;
  provider_contact_performed: boolean;
  writes_market_data_only: boolean;
  does_not_mutate_oms: boolean;
  does_not_mutate_production_ledger: boolean;
  does_not_mutate_risk: boolean;
  does_not_mutate_kill_switch: boolean;
  does_not_change_capital_authority: boolean;
  authorizes_execution: boolean;
};

export type MarketCalendarDay = {
  schema_version: string;
  date: string;
  day_type: 'trading_day' | 'weekend' | 'holiday' | 'closed';
  reason_code:
    | 'trading_day'
    | 'extra_trading_day'
    | 'weekend'
    | 'market_holiday'
    | 'market_closed';
  reason: string;
  is_trading_day: boolean;
};

export type MarketCalendarSnapshot = {
  schema_version: string;
  exchange: string;
  year: number;
  provider: string;
  status: string;
  trading_day_count: number;
  closed_day_count: number;
  source_fingerprint: string | null;
  official_verification_status: string;
  official_source_url: string | null;
  official_verified_at: string | null;
  official_verified_by: string | null;
  limitations: string[];
  days: MarketCalendarDay[];
  updated_at: string | null;
};

export type InstrumentMetadataBackfillResponse = {
  provider: string;
  requested_count: number;
  updated_count: number;
  skipped_count: number;
  failed_count: number;
};

export type MarketBarsBackfillResponse = {
  provider: string;
  interval: string;
  start: string;
  end: string;
  requested_count: number;
  updated_count: number;
  cached_count: number;
  failed_count: number;
};

export function useResearchBoardQuery() {
  return useQuery({
    queryKey: ['market-research-board'],
    queryFn: () =>
      apiClient<ResearchBoardResponse>('/api/market/research-board'),
  });
}

export function useMarketDataHealthQuery(enabled = true) {
  return useQuery({
    queryKey: ['market-data-health'],
    queryFn: () =>
      apiClient<MarketDataHealthResponse>('/api/market/data-health'),
    enabled,
    staleTime: 10_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useMarketCalendarQuery(
  year: string | number | null,
  exchange = 'SSE',
  enabled = true,
) {
  return useQuery({
    queryKey: ['market-calendar', exchange, year],
    enabled: enabled && year !== null && year !== '',
    queryFn: () => {
      const params = new URLSearchParams({
        exchange,
        year: String(year),
      });
      return apiClient<MarketCalendarSnapshot>(
        `/api/market/calendar?${params.toString()}`,
      );
    },
    staleTime: 60_000,
  });
}

export function useRefreshMarketQuotesMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload?: { symbols?: string[]; force?: boolean }) =>
      postJson<MarketQuoteRefreshResponse>(
        '/api/market/quotes/refresh',
        payload ?? {},
      ),
    onSuccess: () => {
      void Promise.allSettled([
        queryClient.invalidateQueries({ queryKey: ['market-data-health'] }),
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-snapshot'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-positions'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-allocation'] }),
        queryClient.invalidateQueries({
          queryKey: ['portfolio-live-holdings'],
        }),
        queryClient.invalidateQueries({ queryKey: ['account-overview'] }),
        queryClient.invalidateQueries({
          queryKey: ['account-equity-curve-series'],
        }),
        queryClient.invalidateQueries({ queryKey: ['account-state'] }),
        queryClient.invalidateQueries({
          queryKey: ['current-holding-market-evidence-review'],
        }),
      ]);
    },
  });
}

export function useRefreshConfirmedFundNavMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: { symbols: string[]; request_id: string }) =>
      postJson<ConfirmedFundNavRefreshResponse>(
        '/api/market/fund-nav/confirmed/refresh',
        payload,
      ),
    onSuccess: () => {
      void Promise.allSettled([
        queryClient.invalidateQueries({ queryKey: ['market-data-health'] }),
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
        queryClient.invalidateQueries({
          queryKey: ['market-quote-fetch-runs'],
        }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-snapshot'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-positions'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-allocation'] }),
        queryClient.invalidateQueries({
          queryKey: ['portfolio-live-holdings'],
        }),
        queryClient.invalidateQueries({ queryKey: ['account-overview'] }),
        queryClient.invalidateQueries({ queryKey: ['account-state'] }),
        queryClient.invalidateQueries({
          queryKey: ['current-holding-market-evidence-review'],
        }),
        queryClient.invalidateQueries({ queryKey: ['decision', 'today'] }),
        queryClient.invalidateQueries({
          queryKey: ['decision', 'trading-plan'],
        }),
        queryClient.invalidateQueries({ queryKey: ['operations', 'today'] }),
      ]);
    },
  });
}

export function useQuoteFetchRunsQuery(enabled = true) {
  return useQuery({
    queryKey: ['market-quote-fetch-runs'],
    queryFn: () =>
      apiClient<QuoteFetchRun[]>('/api/market/quote-fetch-runs?limit=8'),
    staleTime: 10_000,
    enabled,
    refetchOnWindowFocus: true,
  });
}

export function useDailyCollectionQualityQuery(enabled = true) {
  return useQuery({
    queryKey: ['market-daily-collection-quality'],
    queryFn: () =>
      apiClient<DailyCollectionQualityRun[]>(
        '/api/market/daily-collection-quality?limit=8',
      ),
    enabled,
    staleTime: 10_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useVerifiedSourceHealthQuery(enabled = true) {
  return useQuery({
    queryKey: ['market-verified-source-health'],
    queryFn: () =>
      apiClient<{
        sample_count: number;
        outcome_counts: Record<string, number>;
        matched_after_failover_count: number;
        deferred_count: number;
        unavailable_provider_counts: Array<{ provider: string; count: number }>;
      }>('/api/market/verified-source-health?limit=100'),
    enabled,
    staleTime: 30_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
  });
}

export function useMarketDailyProviderBudgetQuery(enabled = true) {
  return useQuery({
    queryKey: ['market-daily-provider-budget'],
    queryFn: () =>
      apiClient<MarketDailyProviderBudget>('/api/market/daily-provider-budget'),
    enabled,
    staleTime: 10_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useInstrumentMetadataBackfillMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      postJson<InstrumentMetadataBackfillResponse>(
        '/api/market/instrument-metadata/backfill',
        { force: false },
      ),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
        queryClient.invalidateQueries({ queryKey: ['market-data-health'] }),
      ]);
    },
  });
}

export function useMarketBarsBackfillMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      postJson<MarketBarsBackfillResponse>('/api/market/bars/backfill', {
        interval: '1d',
        force: false,
      }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['market-kline'] }),
        queryClient.invalidateQueries({
          queryKey: ['market-quote-fetch-runs'],
        }),
        queryClient.invalidateQueries({
          queryKey: ['account-equity-curve-series'],
        }),
        queryClient.invalidateQueries({ queryKey: ['account-equity-curve'] }),
        queryClient.invalidateQueries({ queryKey: ['account-state'] }),
        queryClient.invalidateQueries({ queryKey: ['account-overview'] }),
      ]);
    },
  });
}

export function useKlineQuery(
  symbol: string,
  options?: { start?: string; end?: string; interval?: string },
) {
  return useQuery({
    queryKey: ['market-kline', symbol, options],
    enabled: symbol.length > 0,
    queryFn: () => {
      const params = new URLSearchParams();
      if (options?.start) params.set('start', options.start);
      if (options?.end) params.set('end', options.end);
      if (options?.interval) params.set('interval', options.interval);
      const query = params.toString() ? `?${params.toString()}` : '';
      return apiClient<KlineBar[]>(
        `/api/market/kline/${encodeURIComponent(symbol)}${query}`,
      );
    },
  });
}

export function useResearchNotesQuery(
  symbol: string,
  filters?: {
    entry_kind?: string;
    priority?: string;
    event_date_from?: string;
    event_date_to?: string;
  },
) {
  return useQuery({
    queryKey: ['market-research-notes', symbol, filters],
    enabled: symbol.length > 0,
    queryFn: () => {
      const params = new URLSearchParams({ symbol });
      if (filters?.entry_kind) params.set('entry_kind', filters.entry_kind);
      if (filters?.priority) params.set('priority', filters.priority);
      if (filters?.event_date_from)
        params.set('event_date_from', filters.event_date_from);
      if (filters?.event_date_to)
        params.set('event_date_to', filters.event_date_to);
      return apiClient<ResearchNoteListResponse>(
        `/api/market/research-notes?${params.toString()}`,
      );
    },
  });
}

export function useAddWatchlistItemMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: { symbol: string; asset_class: string }) =>
      postJson('/api/market/watchlist', payload),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
        queryClient.invalidateQueries({ queryKey: ['settings'] }),
        queryClient.invalidateQueries({
          queryKey: ['settings-asset-metadata'],
        }),
        queryClient.invalidateQueries({ queryKey: ['settings-data-source'] }),
      ]);
    },
  });
}

export function useCreateResearchNoteMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      symbol: string;
      asset_class: string;
      entry_kind: string;
      title: string;
      content: string;
      priority: string;
      event_date: string | null;
    }) => postJson<ResearchNoteResponse>('/api/market/research-notes', payload),
    onSuccess: async (note) => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['market-research-notes', note.symbol],
        }),
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
      ]);
    },
  });
}

export function useUpdateResearchNoteMutation(symbol: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      noteId: number;
      entry_kind: string;
      title: string;
      content: string;
      priority: string;
      event_date: string | null;
    }) =>
      putJson<ResearchNoteResponse>(
        `/api/market/research-notes/${payload.noteId}`,
        payload,
      ),
    onSuccess: async (note) => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['market-research-notes', note.symbol || symbol],
        }),
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
      ]);
    },
  });
}

export function useDeleteResearchNoteMutation(symbol: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (noteId: number) =>
      deleteJson<{ status: string }>(`/api/market/research-notes/${noteId}`),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['market-research-notes', symbol],
        }),
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
      ]);
    },
  });
}

export function useRemoveWatchlistItemMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (symbol: string) =>
      deleteJson(`/api/market/watchlist/${encodeURIComponent(symbol)}`),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
        queryClient.invalidateQueries({ queryKey: ['settings'] }),
        queryClient.invalidateQueries({
          queryKey: ['settings-asset-metadata'],
        }),
        queryClient.invalidateQueries({ queryKey: ['settings-data-source'] }),
      ]);
    },
  });
}
