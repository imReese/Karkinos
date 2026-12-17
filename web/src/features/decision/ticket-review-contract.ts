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
    limit_price: string;
    limit_quote_at: string | null;
    last_observation: TicketMark | null;
    actual: AccountReview['actual'];
  }>;
};
