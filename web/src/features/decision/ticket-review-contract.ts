// The server binds this assessment to one scan, never the latest provider poll.
export type BuyScreening = {
  status:
    'incomplete' | 'partial' | 'selected' | 'account_blocked' | 'no_signal';
  market_date: string | null;
  strategy_count: number;
  gaps: { strategy_id: string; unresolved: number | null }[];
};

export type AccountReview = {
  plan: {
    quantity: number;
    limit_price: string;
    quote_timestamp?: string | null;
    gross_amount: string;
    estimated_fee: string;
  };
  actual:
    | {
        status: 'fills_linked';
        quantity: string;
        average_price: string;
        fill_count: number;
        commission?: string | null;
      }
    | {
        status:
          | 'no_linked_record'
          | 'order_recorded_no_fill'
          | 'confirmed_not_executed'
          | 'review_changed'
          | 'unavailable';
      };
};

export type TicketMark = {
  within_limit?: boolean;
  valid_until?: string;
  price: string;
  timestamp: string;
  change_from_limit_pct: number;
  provider: string;
};

export type TicketReview = {
  buy_screening?: BuyScreening | null;
  day: string;
  scan_run_id: string;
  published_at: string;
  notification_status: string;
  read_only: true;
  authorizes_execution: false;
  entries: Array<{
    symbol: string;
    display_name?: string | null;
    side: 'buy' | 'sell';
    strategy_id: string;
    action_id: number;
    reference_date: string | null;
    reference_close: number | null;
    // Published shares only. Never infer them from a later allocation or fill.
    quantity?: number;
    limit_price: string;
    limit_quote_at: string | null;
    last_observation: TicketMark | null;
    actual: AccountReview['actual'];
  }>;
};

export type VisibleQuote = {
  price: string;
  timestamp: string;
  visible_at: string;
  within_limit: boolean;
  delay_seconds: number;
};

export type TicketTiming = {
  status: 'pending' | 'paired' | 'incomplete' | 'unavailable';
  reference_kind?: 'scheduler_poll' | 'decision_freeze';
  published_at?: string;
  checkpoint_at?: string;
  first?: VisibleQuote | null;
  five_minutes?: VisibleQuote | null;
  first_within?: VisibleQuote | null;
  return_after_five?: VisibleQuote | null;
  samples?: number;
  within_samples?: number;
  bracketed_seconds?: number;
};

export type PriceAttribution = {
  fill_vs_limit?: string;
  fill_improvement_bps?: number;
  modeled_gross?: string;
  modeled_fee?: string;
  modeled_net?: string;
};
