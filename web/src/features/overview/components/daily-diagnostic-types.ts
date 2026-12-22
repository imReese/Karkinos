import type { BuyScreening } from '../overview-feature-boundary';

type Section = {
  revision?: string;
  status?: string;
  as_of?: string | null;
  reason?: string | null;
  last_success_at?: string | null;
  next_at?: string | null;
};

export type DailyDiagnostics = {
  as_of: string;
  runtime: Section & { components?: Record<string, Section> };
  account: Section & { manual_action?: string };
  daily_bars: Section & {
    trade_date?: string;
    expected_date?: string;
    row_count?: number;
    provider?: string;
  };
  receipt_inventory?: Section & {
    ranges?: Array<{
      provider_name: string;
      first_day: string;
      last_day: string;
      min_rows: number;
      max_rows: number;
      sessions: number;
    }>;
  };
  research_inventory?: Section & {
    ranges?: Array<{
      first_day: string;
      last_day: string;
      instruments: number;
      dataset_id: string;
    }>;
  };
  history: Section & {
    coverage_start?: string | null;
    trade_date?: string;
    uncovered?: number;
    exchanges?: Record<string, number>;
    halted?: number;
    archived_halts?: number | null;
    exchange_halts?: number | null;
    no_transactions?: number | null;
    conflicts?: number | null;
    missing_bars?: number | null;
    unverified?: number | null;
    latest_uncovered?: number | null;
    missing_exchanges?: string[];
    measured_at?: string | null;
    recovery?: {
      attempted?: number;
      awaiting_status_days?: number;
      recovered_rows?: number;
      retry_at?: string;
      cooling_down?: boolean;
    };
    session_status?: {
      primary?: string;
      verification?: 'ready' | 'degraded' | 'stale' | 'unavailable';
      last_recovery?: { resolved: number; as_of?: string | null };
      code?: string | null;
      retry_at?: string | null;
      market_unresolved_count?: number;
      market_unresolved_symbols?: string[];
      unresolved_count?: number;
      unresolved_symbols?: string[];
      exchange_resolved_count?: number;
      eastmoney?: {
        status?: 'checked' | 'conflict' | 'invalid' | 'unavailable';
        overlap_count?: number;
        confirmed_count?: number;
        closing_confirmed_count?: number;
        conflicts?: string[];
      };
      exchange_failures?: string[];
    };
  };
  budget: Section & {
    sdk?: {
      enforcing: boolean;
      endpoints: Record<
        string,
        {
          used: number;
          limits: { daily?: number };
          retry_at?: string | null;
          background_retry_at?: string | null;
        }
      >;
    };
    delayed?: { count: number; next_at: string | null };
    groups?: Record<string, { used: number; limit: number; remaining: number }>;
    reset_at?: string;
  };
  rehearsal?: Section & {
    phase?: string;
    decision_date?: string;
    buy_screening?: BuyScreening | null;
    buy_count?: number | null;
    sell_count?: number;
    raw_signal_count?: number;
    holding_count?: number;
    required_quote_count?: number;
    required_quote_symbols?: string[];
    pending_fund_nav_count?: number;
    excluded_counts?: Record<string, number>;
    blockers?: string[];
  };
  research: Section & {
    run_date?: string;
    attempts?: number;
    first_blocker?: string;
    start_before?: string;
  };
  new_forward_window?: {
    status: string;
    checkpoint?: string;
    minimum_observations?: number;
    remaining_weekdays?: number;
    available_sessions?: number;
    calendar_verified?: boolean;
  };
  decision: Section & {
    buy_screening?: BuyScreening | null;
    candidates?: number;
    supplement?: string;
  };
  window: Section & {
    window_start?: string;
    window_end?: string;
    official_calendar_verified?: boolean;
  };
};

export type Locale = 'zh' | 'en';

export type DiagnosticItem = {
  title: string;
  state: Section;
  summary: string;
  details?: Array<string | null | undefined>;
  action: string | null;
};
