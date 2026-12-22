import { useQuery, useQueryClient } from '@tanstack/react-query';

import { apiClient, requestJson } from '../../shared/api/client';
import { visiblePersistedProjectionRefetchInterval } from '../../shared/api/query-policy';
import type { DailyOperationsSummary } from '../../shared/contracts/daily-operations';
import {
  dailyTradingPlanKey,
  type DailyTradingPlanResponse,
  type PortfolioSnapshot,
  type OperationsAttentionItem,
} from './account-feature-boundary';

export type { DailyOperationsSummary } from '../../shared/contracts/daily-operations';

export type AccountOverview = {
  total_equity: number | null;
  indicative_total_equity?: number | null;
  indicative_fund_nav_date?: string | null;
  available_cash: number;
  total_deposits: number;
  positions_count: number;
  unrealized_pnl: number | null;
  realized_pnl: number;
  cumulative_pnl?: number | null;
  cumulative_return?: number | null;
  latest_session_date?: string | null;
  cash_ratio: number | null;
  today_pnl?: number | null;
  today_pnl_breakdown?: {
    stocks?: number | null;
    funds?: number | null;
    others?: number | null;
    total?: number | null;
  } | null;
  today_contributors?: Array<{
    symbol: string;
    name?: string | null;
    display_name?: string | null;
    asset_class: string;
    today_change: number;
    today_change_pct?: number | null;
    quote_status?: string;
  }>;
  current_drawdown?: number | null;
  current_drawdown_amount?: number | null;
  drawdown_peak_equity?: number | null;
  drawdown_latest_equity?: number | null;
  drawdown_peak_timestamp?: string | null;
  drawdown_blockers?: string[];
  valuation_timestamp?: string | null;
  quote_status?: string;
  quote_age_seconds?: number | null;
  quote_source?: string | null;
  stale_reason?: string | null;
  refresh_policy?: string | null;
  using_persistent_cache?: boolean;
  daily_operations?: DailyOperationsSummary | null;
  valuation_snapshot_id?: string | null;
  valuation_as_of?: string | null;
  valuation_trade_date?: string | null;
  valuation_policy?: string | null;
  valuation_status?: string;
  ledger_cutoff_id?: number;
  ledger_fingerprint?: string | null;
  quote_set_fingerprint?: string | null;
  missing_price_symbols?: string[];
  valuation_blockers?: string[];
};

export type EquityPoint = {
  timestamp: string;
  equity: number;
};

export type EquitySeriesPoint = {
  timestamp: string;
  total: number | null;
  stocks: number | null;
  funds: number | null;
  others: number | null;
  cash: number;
  unrealized_pnl?: number | null;
  total_daily_change?: number | null;
  stocks_daily_change?: number | null;
  funds_daily_change?: number | null;
  others_daily_change?: number | null;
  quote_status?: string;
  quote_source?: string | null;
  quote_age_seconds?: number | null;
  stale_reason?: string | null;
  using_persistent_cache?: boolean;
  nav_date?: string | null;
  valuation_snapshot_id?: string | null;
  valuation_as_of?: string | null;
  valuation_trade_date?: string | null;
  valuation_policy?: string | null;
  valuation_status?: string;
  ledger_cutoff_id?: number;
  ledger_fingerprint?: string | null;
  quote_set_fingerprint?: string | null;
};

export type EquityCurveRange = '1d' | '5d' | '1m' | '6m' | '1y' | 'ytd' | 'all';

export type RiskSummaryItem = {
  kind: string;
  level: string;
  title: string;
  detail: string;
};

export type AccountStateResponse = {
  summary: AccountOverview;
  snapshot: PortfolioSnapshot;
  risks: RiskSummaryItem[];
  next_step: string;
  overview: {
    market_session: {
      status:
        | 'pre_open'
        | 'open'
        | 'midday_break'
        | 'after_close'
        | 'non_trading_day'
        | 'unknown';
      market_date: string;
      calendar_verified: boolean;
      latest_completed_trade_date: string | null;
      expected_quote_date: string | null;
      next_trading_date: string | null;
      blockers: string[];
    };
    valuation_usability: 'usable' | 'degraded' | 'unavailable';
    pricing_as_of: string | null;
    refresh_health: {
      status: 'healthy' | 'degraded' | 'running' | 'unknown';
      latest_attempt: { status: string; updated_at?: string | null } | null;
      blockers: string[];
    };
    decision_readiness: 'ready' | 'blocked' | 'unknown';
    user_attention: OperationsAttentionItem[];
    attention_status: 'available' | 'unavailable';
  };
};

export type ExplainabilityBridgeItem = {
  key: string;
  label: string;
  value: number | null;
  detail: string;
};

export type ExplainabilityDriver = {
  kind: string;
  title: string;
  detail: string;
  timestamp: string;
  symbol: string | null;
  amount: number | null;
  quantity?: number | null;
  price?: number | null;
  commission?: number | null;
  gross_amount?: number | null;
  net_cash_impact?: number | null;
  fee_breakdown?: Record<string, number | string | null | undefined> | null;
  fee_rule_id?: string | null;
  fee_rule_version?: string | null;
  asset_class?: string | null;
};

export type ExplainabilityPositionDriver = {
  symbol: string;
  asset_class: string;
  quantity: number;
  avg_cost: number;
  market_value: number | null;
  unrealized_pnl: number | null;
  realized_pnl: number;
  last_activity_at: string | null;
  last_activity_note: string | null;
};

export type ExplainabilityResponse = {
  equity_bridge: ExplainabilityBridgeItem[];
  recent_drivers: ExplainabilityDriver[];
  positions: ExplainabilityPositionDriver[];
  timeline: Array<{
    date: string;
    equity: number | null;
    delta: number;
    external_flow: number;
    market_pnl: number;
    market_breakdown?: Array<{
      key: string;
      label: string;
      value: number;
    }>;
    external_flow_breakdown?: Array<{
      key: string;
      label: string;
      value: number;
    }>;
    valuation_status?: string;
    missing_price_symbols?: string[];
    events: Array<{
      category: string;
      impact_source: string;
      kind: string;
      title: string;
      detail: string;
      timestamp: string;
      symbol: string | null;
      amount: number | null;
      quantity?: number | null;
      price?: number | null;
      commission?: number | null;
      gross_amount?: number | null;
      net_cash_impact?: number | null;
      fee_breakdown?: Record<string, number | string | null | undefined> | null;
      fee_rule_id?: string | null;
      fee_rule_version?: string | null;
      asset_class?: string | null;
    }>;
  }>;
  valuation_snapshot_id?: string | null;
  valuation_as_of?: string | null;
  valuation_trade_date?: string | null;
  valuation_policy?: string | null;
  valuation_status?: string;
  ledger_cutoff_id?: number;
  ledger_fingerprint?: string | null;
  quote_set_fingerprint?: string | null;
};

export type RiskWorkspaceResponse = {
  status: 'complete' | 'partial' | 'blocked';
  blockers: string[];
  metrics: Array<{
    key: string;
    label: string;
    value: number | null;
    display_value: string;
    level: string;
    detail: string;
  }>;
  drawdown: {
    current_drawdown: number;
    max_drawdown: number;
    latest_equity: number;
    peak_equity: number;
    peak_timestamp: string | null;
    trough_timestamp: string | null;
  } | null;
  drawdown_series: Array<{
    timestamp: string;
    equity: number;
    peak_equity: number;
    drawdown: number;
  }>;
  exposure_buckets: Array<{
    bucket: string;
    label: string;
    value: number;
    weight: number;
    positions_count: number;
    symbols: string[];
  }>;
  concentration: Array<{
    symbol: string;
    asset_class: string;
    market_value: number;
    weight: number;
    unrealized_pnl: number;
    avg_cost: number;
    quantity: number;
  }>;
};

export function useAccountOverviewQuery(enabled = true) {
  return useQuery({
    queryKey: ['account-overview'],
    queryFn: () => apiClient<AccountOverview>('/api/portfolio/overview'),
    enabled,
    staleTime: 10_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useEquityCurveQuery() {
  return useQuery({
    queryKey: ['account-equity-curve'],
    queryFn: () => apiClient<EquityPoint[]>('/api/portfolio/equity-curve'),
    staleTime: 15_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useEquityCurveSeriesQuery(
  range: EquityCurveRange = 'all',
  enabled = true,
) {
  return useQuery({
    queryKey: ['account-equity-curve-series', range],
    queryFn: () =>
      apiClient<EquitySeriesPoint[]>(
        `/api/portfolio/equity-curve/series?range=${range}`,
      ),
    staleTime: 15_000,
    placeholderData: (previousData) => previousData,
    enabled,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useAccountStateQuery({
  enabled = true,
  includePlan = false,
} = {}) {
  const client = useQueryClient();
  return useQuery({
    queryKey: ['account-state'],
    enabled,
    queryFn: async ({ signal }) => {
      // Only the first overview read can supply the initial review. Polls and
      // invalidations stay on the independent, shorter Decision schedule.
      const requestPlan =
        includePlan && !client.getQueryData(dailyTradingPlanKey);
      const { trading_plan, ...state } = await requestJson<
        AccountStateResponse & {
          trading_plan?: DailyTradingPlanResponse | null;
        }
      >(
        requestPlan
          ? '/api/portfolio/state?include_plan=true'
          : '/api/portfolio/state',
        { signal },
      );
      if (!requestPlan || !trading_plan || signal.aborted) return state;

      // A refresh or a later plan may have arrived while the account was loading.
      const cached = client.getQueryState(dailyTradingPlanKey);
      if (
        cached &&
        (cached.status !== 'pending' ||
          cached.fetchStatus !== 'idle' ||
          cached.isInvalidated)
      )
        return state;

      const recommendation = trading_plan.account_action_recommendation;
      const evidence = recommendation?.account_evidence;
      if (
        recommendation?.read_only === true &&
        recommendation.authorizes_execution === false &&
        trading_plan.plan_date === state.overview.market_session.market_date &&
        evidence?.valuation_snapshot_id &&
        evidence.valuation_snapshot_id ===
          state.snapshot.valuation_snapshot_id &&
        evidence.ledger_cutoff_id === state.snapshot.ledger_cutoff_id &&
        evidence.quote_set_fingerprint === state.snapshot.quote_set_fingerprint
      ) {
        client.setQueryData(dailyTradingPlanKey, trading_plan);
      }
      return state;
    },
    staleTime: 10_000,
    placeholderData: (previousData) => previousData,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useRiskSummaryQuery(enabled = true) {
  return useQuery({
    queryKey: ['portfolio-risk-summary'],
    queryFn: () => apiClient<RiskSummaryItem[]>('/api/portfolio/risk-summary'),
    staleTime: 15_000,
    enabled,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useExplainabilityQuery(
  filters?: {
    from_date?: string;
    to_date?: string;
    event_kind?: string;
  },
  enabled = true,
) {
  return useQuery({
    queryKey: ['portfolio-explainability', filters],
    queryFn: () => {
      const params = new URLSearchParams();
      if (filters?.from_date) params.set('from_date', filters.from_date);
      if (filters?.to_date) params.set('to_date', filters.to_date);
      if (filters?.event_kind) params.set('event_kind', filters.event_kind);
      const suffix = params.size > 0 ? `?${params.toString()}` : '';
      return apiClient<ExplainabilityResponse>(
        `/api/portfolio/explainability${suffix}`,
      );
    },
    staleTime: 15_000,
    enabled,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useRiskWorkspaceQuery(enabled = true) {
  return useQuery({
    queryKey: ['portfolio-risk-workspace'],
    queryFn: () =>
      apiClient<RiskWorkspaceResponse>('/api/portfolio/risk-workspace'),
    enabled,
    staleTime: 15_000,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
    refetchOnWindowFocus: true,
  });
}
