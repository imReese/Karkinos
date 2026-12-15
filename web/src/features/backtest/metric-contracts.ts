export type BacktestMetrics = {
  initial_cash: number;
  final_equity: number;
  total_return: number;
  annual_return: number;
  sharpe: number;
  sortino: number;
  max_drawdown: number;
  calmar?: number | string;
  volatility?: number;
  win_rate: number;
  duration_days: number;
  total_commission?: number;
  total_slippage?: number;
  total_trades?: number;
  gross_turnover?: number;
};

export type ValidationSegmentEvidence = {
  start_timestamp?: string;
  end_timestamp?: string;
  initial_equity?: number;
  final_equity?: number;
  net_pnl?: number;
  net_return?: number;
  total_cost?: number;
  gross_pnl_before_costs?: number;
  gross_return_before_costs?: number;
  fill_count?: number;
};

export type OutOfSampleValidation = {
  validation_mode?: string;
  strategy_id?: string;
  benchmark_role?: string;
  split_timestamp?: string;
  in_sample?: ValidationSegmentEvidence;
  out_of_sample?: ValidationSegmentEvidence;
  benchmark_return?: number | null;
  excess_return?: number | null;
  passed_benchmark?: boolean | null;
  validation_status?: string;
  assumptions?: string[];
  limitations?: string[];
};
