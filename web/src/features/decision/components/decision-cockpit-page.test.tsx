import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import { PreferencesProvider } from '../../../app/providers/preferences-provider';
import type {
  ControlledOrderJourney,
  DailyStrategyOperatingConstraints,
} from '../decision-feature-boundary';
import type {
  DecisionQualityView,
  DecisionResponse,
  PublishedTicketSummary,
} from '../api';
import { DecisionCockpitPage } from './decision-cockpit-page';

const strategyOperatingConstraintsFixture: DailyStrategyOperatingConstraints = {
  schema_version: 'karkinos.ai.strategy_operating_constraints.v1',
  candidate_id: 'fixture',
  strategy_artifact_fingerprint: '3'.repeat(64),
  source_backup_artifact_fingerprint: '2'.repeat(64),
  economic_hypothesis: 'After-cost momentum persists in the reviewed universe.',
  risk_impact: 'The bounded strategy can still lose capital.',
  failure_conditions: ['OOS excess return turns non-positive.'],
  limitations: ['Historical evidence does not prove future profit.'],
  anti_lookahead_assumptions: ['Signals use closed persisted bars only.'],
  automatic_enforcement_enabled: false,
  human_review_required: true,
  authorizes_execution: false,
  changes_capital_authority: false,
  evidence_fingerprint: '4'.repeat(64),
};

function jsonResponse(body: unknown, init?: ResponseInit) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
}

const controlledOrderJourneyFixture: ControlledOrderJourney = {
  submit_intent_id: '1'.repeat(64),
  order_id: 'OMS-FIXTURE-1',
  broker_order_id: 'BROKER-FIXTURE-1',
  client_order_id: 'KARKINOS-FIXTURE-1',
  gateway_id: 'fixture-write-edge',
  status: 'ledger_posted_account_truth_review_required',
  next_operator_action: 'review_account_truth_after_ledger_posting',
  attention_required: true,
  attention_severity: 'warning',
  blocks_new_submissions: false,
  prepared_at: '2026-07-13T07:45:00+00:00',
  updated_at: '2026-07-13T07:45:02+00:00',
  last_recovery_at: '',
  stages: [
    {
      key: 'controlled_submission',
      status: 'submitted',
      evidence_id: '1'.repeat(64),
      complete: true,
      required: true,
    },
    {
      key: 'execution_reconciliation',
      status: 'matched',
      evidence_id: 'recon-fixture-1',
      complete: true,
      required: true,
    },
    {
      key: 'terminal_reconciliation_clearance',
      status: 'cleared',
      evidence_id: '2'.repeat(64),
      complete: true,
      required: true,
      terminal_status: 'filled',
      fill_count: 1,
      fill_quantity: '100',
      cancelled_quantity: '0',
    },
    {
      key: 'reconciled_ledger_posting',
      status: 'applied',
      evidence_id: '3'.repeat(64),
      complete: true,
      required: true,
      ledger_entry_count: 2,
      post_ledger_cutoff_id: 42,
    },
    {
      key: 'append_only_ledger_correction',
      status: 'not_required',
      evidence_id: '',
      complete: false,
      required: false,
    },
    {
      key: 'post_ledger_account_truth',
      status: 'blocked',
      evidence_id: 'account-truth-import-fixture',
      complete: false,
      required: true,
      account_truth_gate_status: 'degraded',
      ledger_coverage_status: 'covered',
      source_fingerprint: 'a'.repeat(64),
      captured_at: '2026-07-13T07:59:30+00:00',
      post_ledger_cutoff_id: 42,
      blockers: ['post_ledger_account_truth_gate_not_pass'],
    },
  ],
  reads_persisted_facts_only: true,
  provider_contact_performed: false,
  broker_submission_performed: false,
  broker_cancel_performed: false,
  ledger_mutation_performed: false,
  authority_changed: false,
};

const rejectedOrderJourneyFixture: ControlledOrderJourney = {
  ...controlledOrderJourneyFixture,
  submit_intent_id: '4'.repeat(64),
  order_id: 'OMS-RECENT-REJECTED',
  broker_order_id: '',
  client_order_id: 'KARKINOS-RECENT-REJECTED',
  status: 'submission_rejected',
  next_operator_action: 'review_rejection_evidence_without_retry',
  stages: [
    {
      key: 'controlled_submission',
      status: 'rejected',
      evidence_id: '4'.repeat(64),
      complete: true,
      required: true,
    },
    {
      key: 'controlled_submission_rejection_review',
      status: 'not_recorded',
      evidence_id: '',
      complete: false,
      required: true,
    },
    {
      key: 'execution_reconciliation',
      status: 'not_applicable',
      evidence_id: '',
      complete: false,
      required: false,
    },
    {
      key: 'terminal_reconciliation_clearance',
      status: 'not_applicable',
      evidence_id: '',
      complete: false,
      required: false,
    },
    {
      key: 'reconciled_ledger_posting',
      status: 'not_applicable',
      evidence_id: '',
      complete: false,
      required: false,
    },
    {
      key: 'append_only_ledger_correction',
      status: 'not_applicable',
      evidence_id: '',
      complete: false,
      required: false,
    },
  ],
};

const dailyDecision: DecisionResponse = {
  lane: 'daily',
  decision_date: '2026-06-12',
  generated_at: '2026-06-12T09:31:00+08:00',
  decision: 'buy',
  requires_manual_confirmation: true,
  summary: {
    candidate_count: 1,
    risk_blocked_count: 0,
    ready_for_manual_confirmation_count: 1,
    portfolio: {
      status: 'available',
      cash: 12000,
      position_count: 2,
      symbols: ['600519', '510300'],
      total_market_value: 28000,
      total_equity: 40000,
    },
    market_data: {
      source_health: 'partial',
      quote_count: 2,
      live_quote_count: 1,
      stale_quote_count: 1,
      missing_symbols: [],
      latest_quote_timestamp: '2026-06-12T09:30:00+08:00',
      has_persistent_cache: true,
    },
    action_tasks: {
      total_count: 1,
      pending_count: 1,
      deferred_count: 0,
      symbols: ['600519'],
    },
    audit: {
      signal_count: 1,
      journal_entry_count: 1,
      risk_checked_count: 1,
      risk_blocked_count: 0,
    },
    account_truth: {
      gate_status: 'pass',
      score: 98,
      has_evidence: true,
      unresolved_mismatch_count: 0,
      required_actions: [],
      blocking_reasons: [],
      limitations: [],
      components: {
        cash: { status: 'pass' },
        position: { status: 'pass' },
        fee: { status: 'pass' },
        cost_basis: { status: 'pass' },
      },
    },
  },
  candidates: [
    {
      action_id: 9,
      action: 'buy',
      symbol: '600519',
      display_name: '贵州茅台',
      asset_class: 'stock',
      title: 'Increase 600519',
      detail:
        '双均线策略触发目标权重 20%，需要人工确认；这是一段很长的中文证据说明，用来验证窄屏和浏览器 125% 缩放时不会把候选动作卡片从右侧裁掉。',
      urgency: 'high',
      target_weight: 0.2,
      price: 123.45,
      risk_gate_status: 'passed',
      manual_confirmation_required: true,
      manual_confirmation_status: 'ready_for_manual_confirmation',
      evidence: {
        strategy: { strategy_id: 'dual_ma' },
        signal: {
          id: 1,
          timestamp: '2026-06-12T09:30:00+08:00',
          strategy_id: 'dual_ma',
          symbol: '600519',
          display_name: '贵州茅台',
          target_weight: 0.2,
        },
        risk_gate: {
          status: 'passed',
          decision_id: 'RISK-1',
          passed: true,
          severity: 'info',
          reasons: [],
        },
        after_cost_oos_validation: {
          status: 'attached',
          strategy_id: 'dual_ma',
          backtest_result_id: 101,
          has_after_cost_report: true,
          has_out_of_sample_validation: true,
          missing_requirements: [],
          after_cost: { net_return: 0.08 },
          oos_validation: { validation_status: 'passed' },
          cost_summary: { commission: 12.3, slippage: 4.5 },
          limitations: ['Backtest evidence is not a profitability claim.'],
        },
        data_freshness: {
          status: 'live',
          quote_timestamp: '2026-06-12T09:30:00+08:00',
          quote_source: 'fixture',
          price: 123.45,
        },
        manual_confirmation: {
          required: true,
          status: 'ready_for_manual_confirmation',
          reason: 'Risk gate passed; operator confirmation is still required.',
        },
        journal: {
          has_journal_entry: true,
          latest_event_type: 'risk.signal.recorded',
          latest_event_source: 'risk_decisions',
          latest_event_ref: 'RISK-1',
        },
        account_truth: {
          gate_status: 'pass',
          score: 98,
          has_evidence: true,
          unresolved_mismatch_count: 0,
          required_actions: [],
          blocking_reasons: [],
          limitations: [],
          components: {
            cash: { status: 'pass' },
            position: { status: 'pass' },
            fee: { status: 'pass' },
            cost_basis: { status: 'pass' },
          },
        },
        paper_shadow: {
          status: 'review_required',
          has_evidence: false,
          required_actions: ['review_paper_shadow_evidence'],
          blocking_reasons: [
            'paper_shadow_evidence_required_before_manual_confirmation',
          ],
        },
        cost_impact: {
          status: 'estimated_from_research_costs',
          source: 'after_cost_oos_validation',
          total_commission: 12.3,
          total_slippage: 4.5,
          cost_summary: { commission: 12.3, slippage: 4.5 },
        },
        uncertainty: {
          status: 'review_required',
          factors: [
            'Backtest evidence is not a profitability claim.',
            'review_paper_shadow_evidence',
          ],
        },
      },
    },
  ],
  no_action_reasons: [],
  limitations: ['Decision platform output is research and portfolio evidence.'],
};

const intradayDecision: DecisionResponse = {
  ...dailyDecision,
  lane: 'intraday',
  decision: 'no_action',
  requires_manual_confirmation: false,
  summary: {
    ...dailyDecision.summary,
    candidate_count: 0,
    ready_for_manual_confirmation_count: 0,
    excluded_daily_count: 1,
  },
  candidates: [],
  excluded_daily_symbols: ['019999'],
  no_action_reasons: ['no_intraday_stock_or_etf_action_tasks'],
};

const decisionQualityTarget = {
  schema_version: 'karkinos.decision_quality_target.v1' as const,
  decision_date: '2026-06-12',
  decision: 'buy',
  candidate_count: 1,
  decision_fingerprint: 'a'.repeat(64),
  dimensions: [
    ['data_complete', 'pass'],
    ['risk_checked', 'pass'],
    ['benchmark_aware', 'pass'],
    ['journaled', 'pass'],
    ['later_reviewable', 'pass'],
  ].map(([name, status]) => ({
    name: name as
      | 'data_complete'
      | 'risk_checked'
      | 'benchmark_aware'
      | 'journaled'
      | 'later_reviewable',
    passed: true,
    status,
    evidence: {},
    blockers: [],
  })),
  passed_dimension_count: 5,
  dimension_count: 5,
  diagnostic_score_percent: 100,
  qualified: true,
  qualification_status: 'qualified' as const,
  blockers: [],
  valuation_snapshot_id: 'valuation-decision-quality-fixture',
  ledger_cutoff_id: 42,
  ledger_fingerprint: 'ledger-decision-quality-fixture',
  quote_set_fingerprint: 'quote-decision-quality-fixture',
  target_fingerprint: 'b'.repeat(64),
  persisted_facts_only: true as const,
  runtime_cache_used: false as const,
  provider_contacted: false as const,
  database_writes_performed: false as const,
  authorizes_execution: false as const,
  authority_effect: 'none' as const,
  limitations: [],
};

const decisionQualityResponse: DecisionQualityView = {
  schema_version: 'karkinos.decision_quality_view.v1',
  current_target: decisionQualityTarget,
  report: {
    schema_version: 'karkinos.decision_quality_report.v1',
    status: 'empty',
    score_percent: null,
    evaluated_day_count: 0,
    qualified_day_count: 0,
    blocked_day_count: 0,
    total_capture_count: 0,
    coverage_start: null,
    coverage_end: null,
    latest_by_day: [],
    blockers: ['no_captured_decision_days'],
    coverage_scope: 'explicitly_captured_decision_days_only',
    limitations: [],
  },
  current_day_capture: null,
  current_day_captured: false,
  current_binding_valid: null,
  persisted_facts_only: true,
  provider_contacted: false,
  database_writes_performed: false,
  authorizes_execution: false,
  authority_effect: 'none',
};

function installDecisionFetchMock({
  todayResponse = dailyDecision,
  intradayResponse = intradayDecision,
  persistedManualTicketCandidates = [],
  tradingPlanResponse = {
    review_expires_at: new Date(Date.now() + 120_000).toISOString(),
    account_action_recommendation: {
      decision_date: '2026-06-12',
      status: 'manual_review_required',
      reason_codes: ['manual_confirmation_required'],
    },
    schema_version: 'karkinos.daily_trading_plan.v1',
    plan_date: '2026-06-12',
    generated_at: '2026-06-12T09:31:00+08:00',
    source_decision: 'buy',
    conclusion_status: 'manual_confirmation_ready',
    primary_target: 'trading',
    candidate_pool_count: 1,
    manual_ready_count: 1,
    order_intent_count: 1,
    blocked_count: 0,
    available_cash: 100000,
    total_equity: 40000,
    default_execution_mode: 'manual_confirmation',
    broker_bridge_status: 'disabled',
    order_intents: [
      {
        action_id: 9,
        symbol: '600519',
        asset_class: 'stock',
        side: 'buy',
        target_weight: 0.2,
        estimated_price: 123.45,
        estimated_quantity: 600,
        quantity_basis: 'target_weight_total_equity_lot_rounded',
        estimated_gross_amount: 74070,
        estimated_total_fee: 12.3,
        estimated_net_cash_impact: -74082.3,
        available_cash_before: 100000,
        available_cash_after: 25917.7,
        cash_status: 'sufficient',
        cash_shortfall: 0,
        constraint_checks: [
          {
            id: 'trading_unit',
            status: 'pass',
            target: 'market',
          },
          {
            id: 'cash_buffer',
            status: 'pass',
            target: 'portfolio',
          },
          {
            id: 'fee_tax_preview',
            status: 'pass',
            target: 'cost',
          },
        ],
        position_effect: {
          current_quantity: 200,
          current_avg_cost: 100,
          current_market_value: 24690,
          estimated_quantity_after: 800,
          estimated_avg_cost_after: 117.5875,
          cost_basis_method: 'weighted_average_preview',
        },
        fee_breakdown: {
          commission: '11.11',
          stamp_tax: '0',
          transfer_fee: '0.740700',
          other_fees: '0',
          total_fee: '11.85',
        },
        risk_gate_status: 'passed',
        manual_confirmation_status: 'ready_for_manual_confirmation',
        submission_status: 'manual_confirmation_required',
        does_not_submit_broker_order: true,
        evidence_refs: ['decision_action:9', 'strategy:dual_ma'],
      },
    ],
    blockers: [],
    limitations: [
      'Order intents are manual-confirmation previews, not broker submissions.',
    ],
  },
  operationsTodayResponse = {
    schema_version: 'karkinos.operations_today.v1',
    operations_date: '2026-06-12',
    generated_at: '2026-06-12T09:32:00+08:00',
    conclusion_status: 'manual_action_required',
    primary_target: 'paper-shadow',
    health: {
      total: 8,
      pass: 5,
      degraded: 0,
      blocked: 0,
      manual_action_required: 2,
      skipped: 1,
    },
    subsystems: [
      {
        id: 'paper_shadow',
        status: 'manual_action_required',
        tone: 'warning',
        target: 'paper-shadow',
        last_run_at: null,
        next_action: 'review_shadow_divergence',
        limitations: [],
        detail_status: 'review_required',
      },
    ],
    daily_plan: {
      candidate_pool_count: 1,
      manual_ready_count: 1,
      blocked_count: 0,
      order_intent_count: 1,
      conclusion_status: 'manual_confirmation_ready',
    },
    paper_shadow: {
      status: 'review_required',
      run_id: 'shadow:2026-06-12',
      order_intent_count: 1,
      simulated_order_count: 1,
      simulated_fill_count: 1,
      divergence_reviewed_count: 0,
      divergence_status: 'review_required',
      next_manual_review_step: 'review_shadow_divergence',
      last_run_at: '2026-06-12T09:32:00+08:00',
      divergence_summary: {
        expected_strategy_behavior: {
          source_decision: 'buy',
          expected_order_count: 1,
          symbols: ['600519'],
          side_counts: { buy: 1 },
          strategy_refs: ['strategy_signal:dual_ma'],
          risk_refs: ['risk_decision:risk-001'],
          signal_refs: ['signal:signal-001'],
          risk_gate_status_counts: { passed: 1 },
          manual_confirmation_status_counts: {
            ready_for_manual_confirmation: 1,
          },
          submission_status_counts: { manual_pending: 1 },
        },
        execution_comparison: {
          matched_order_count: 1,
          missing_order_intent_refs: [],
          diverged_order_refs: ['paper_shadow_order:SHADOW-2026-06-12-9'],
          failed_order_refs: [],
          simulated_status_counts: { partially_filled: 1 },
          fill_count_by_order: { 'SHADOW-2026-06-12-9': 1 },
          filled_quantity_by_order: { 'SHADOW-2026-06-12-9': '40' },
          remaining_quantity_by_order: { 'SHADOW-2026-06-12-9': '60' },
        },
        realized_market_context: {
          symbol_count: 1,
          price_basis_counts: { latest_quote: 1 },
          symbols: [
            {
              symbol: '600519',
              expected_price: '10.00',
              price_basis: 'latest_quote',
              simulated_fill_prices: ['10.05'],
              simulated_slippage_cost: '2.00',
            },
          ],
        },
        cost_summary: {
          estimated_total_fee: '12.3',
          simulated_fee_tax_cost: '12.35',
          simulated_slippage_cost: '4.50',
          simulated_total_execution_cost: '16.85',
          fee_rule_ids: ['stock_a_commission_v1'],
          fill_count_with_cost_evidence: 1,
        },
        does_not_submit_broker_order: true,
        does_not_mutate_production_ledger: true,
      },
      orders: [
        {
          order_id: 'SHADOW-2026-06-12-9',
          symbol: '600519',
          status: 'shadow_recorded',
          divergence_status: null,
        },
      ],
    },
    limitations: [],
  },
  automationCockpitResponse = {
    schema_version: 'karkinos.automation_cockpit.v4',
    broker_submission_enabled: false,
    automation_status: {
      schema_version: 'karkinos.automation_status.v1',
      default_execution_mode: 'paper_shadow',
      broker_submission_enabled: false,
      manual_confirmation_required: true,
      kill_switch_enabled: false,
      policies: {
        default: {
          policy_id: 'default',
          mode: 'paper_shadow',
          broker_submission_enabled: false,
          manual_confirmation_required: true,
          max_single_order_amount: 50000,
          max_daily_traded_amount: 100000,
          deny_buy_symbols: [],
          deny_sell_symbols: [],
        },
      },
      latest_runs: [],
      limitations: ['Live broker submission is disabled by default.'],
    },
    gateways: [
      {
        gateway_id: 'manual_ticket',
        status: 'available',
        mode: 'manual_confirmation',
        capabilities: ['create_manual_ticket'],
        limitations: ['Creates a manual ticket only.'],
      },
      {
        gateway_id: 'live_disabled',
        status: 'disabled',
        mode: 'live',
        capabilities: [],
        limitations: ['Live submission is disabled.'],
      },
    ],
    open_alert_count: 1,
    open_alerts: [
      {
        id: 7,
        alert_type: 'execution_reconciliation_gap',
        severity: 'warning',
        status: 'open',
        title: 'Execution reconciliation needs review',
        detail: '2 OMS items need broker evidence.',
        created_at: '2026-06-12T09:33:00+08:00',
      },
    ],
    daily_candidate_trial: {
      schema_version: 'karkinos.daily_candidate_trial.v2',
      status: 'collecting_forward_operating_evidence',
      trial_epoch_id: 'b'.repeat(64),
      trial_epoch_start_date: '2026-06-03',
      target_qualifying_trading_days: 20,
      target_simulated_orders: 50,
      qualifying_trading_day_count: 7,
      simulated_order_count: 18,
      remaining_trading_days: 13,
      remaining_simulated_orders: 32,
      strategy_advancement_refs: ['strategy_advancement:fixture'],
      reviewed_fee_schedule_refs: ['reviewed_fee_schedule:fixture'],
      superseded_qualifying_day_count: 0,
      run_scan_truncated: false,
      latest_daily_run: {
        run_date: '2026-06-12',
        status: 'qualifying',
        run_id: 'daily-candidate:2026-06-12:fixture',
        decision_outcome: 'manual_order_ticket_candidate',
        simulated_order_count: 2,
        manual_order_ticket_candidates: persistedManualTicketCandidates,
        production_record_fingerprint: 'c'.repeat(64),
        blockers: [],
      },
      current_execution_evidence: {
        schema_version:
          'karkinos.daily_candidate_execution_evidence_summary.v1',
        status: 'pass',
        current_execution_closure_fingerprint: 'd'.repeat(64),
        population_scope: 'all_current_non_paper_shadow_oms_orders',
        production_order_count: 3,
        clear_order_count: 3,
        reconciled_actual_order_count: 2,
        reconciled_no_fill_order_count: 1,
        comparison_coverage_complete: true,
        blockers: [],
        actual_orders_attributed_to_trial: false,
        actual_orders_count_toward_simulated_trial_threshold: false,
        persisted_evidence_only: true,
        provider_contact_performed: false,
        manual_review_required: false,
        authorizes_execution: false,
        does_not_submit_broker_order: true,
        does_not_mutate_oms: true,
        does_not_mutate_production_ledger: true,
        does_not_change_capital_authority: true,
        evidence_fingerprint: 'e'.repeat(64),
      },
      blockers: [
        'qualifying_trading_days_insufficient',
        'simulated_order_count_insufficient',
      ],
      eligible_for_human_go_no_go_review: false,
      trial_fingerprint: 'a'.repeat(64),
      latest_review: null,
      background_schedule: {
        schema_version: 'karkinos.daily_candidate_background_schedule.v3',
        status: 'due',
        evaluated_at: '2026-06-13T09:40:00+08:00',
        timezone: 'Asia/Shanghai',
        run_date: '2026-06-13',
        decision_window_start: '09:35',
        decision_window_end: '09:45',
        due: true,
        existing_run_id: null,
        blockers: [],
        next_reviewed_window: {
          schema_version: 'karkinos.daily_candidate_next_reviewed_window.v1',
          status: 'available',
          market_date: '2026-06-13',
          window_start: '2026-06-13T09:35:00+08:00',
          window_end: '2026-06-13T09:45:00+08:00',
          is_current_market_date: true,
          official_calendar_verified: true,
          blockers: [],
          provider_contact_performed: false,
          database_writes_performed: false,
          permits_retry_or_backfill: false,
          changes_attempt_eligibility: false,
          broker_submission_enabled: false,
          authorizes_execution: false,
          changes_capital_authority: false,
        },
        background_writes_enabled: true,
        broker_submission_enabled: false,
        authorizes_execution: false,
      },
      next_safe_action: 'continue_daily_paper_shadow_collection',
      profitability_claim: 'not_established',
      does_not_establish_future_profitability: true,
      manual_confirmation_required: true,
      broker_submission_enabled: false,
      automatic_order_submission_enabled: false,
      automatic_capital_scaling_enabled: false,
      authorizes_execution: false,
      changes_capital_authority: false,
      limitations: ['Forward operating evidence does not guarantee profit.'],
    },
    daily_candidate_runtime: {
      schema_version: 'karkinos.daily_candidate_runtime_status.v1',
      status: 'monitor_running_due',
      background_monitor_configured: true,
      background_monitor_running: true,
      monitor_task_state: 'running',
      monitor_task_failure_type: null,
      run_date: '2026-06-13',
      schedule_status: 'due',
      background_attempt_due: true,
      background_attempt_writes_permitted: true,
      manual_run_window_open: true,
      operational_blockers: [],
      next_safe_action: 'allow_single_claimed_fail_closed_background_attempt',
      financial_readiness_claimed: false,
      provider_contact_performed: false,
      database_writes_performed: false,
      does_not_submit_broker_order: true,
      broker_submission_enabled: false,
      authorizes_execution: false,
      changes_capital_authority: false,
      limitations: ['Monitor liveness does not prove financial readiness.'],
    },
    daily_candidate_financial_preflight: {
      schema_version: 'karkinos.daily_candidate_financial_preflight.v1',
      status: 'ready_for_paper_shadow_attempt',
      run_date: '2026-06-13',
      financial_gate_status: 'pass',
      operational_gate_status: 'pass',
      eligible_candidate_count: 1,
      eligible_to_start_manual_attempt: true,
      eligible_for_background_attempt: true,
      eligible_to_create_manual_ticket: false,
      gates: [
        { gate: 'account_truth', status: 'pass', blockers: [] },
        { gate: 'market_data', status: 'pass', blockers: [] },
        { gate: 'strategy', status: 'pass', blockers: [] },
        { gate: 'reviewed_fees', status: 'pass', blockers: [] },
        { gate: 'execution_closure', status: 'pass', blockers: [] },
      ],
      financial_blockers: [],
      operational_blockers: [],
      no_action_reasons: [],
      next_safe_action: 'allow_single_claimed_fail_closed_background_attempt',
      operator_checklist: [
        {
          step: 1,
          gate: 'ready',
          action: 'allow_single_claimed_fail_closed_background_attempt',
          completion_mode: 'canonical_runtime',
          blockers: [],
          evidence_contract_version:
            'karkinos.daily_candidate_operator_evidence.v1',
          required_evidence: ['persisted_current_preflight_facts'],
          completion_criteria: [
            'start_only_one_canonical_risk_and_paper_shadow_attempt',
            'separate_post_shadow_gate_and_human_confirmation_remain_required',
          ],
          accepted_evidence_authority: 'canonical_persisted_evidence_only',
          owner_attestation_is_financial_fact: false,
          private_xls_rows_required: false,
          private_account_identifiers_required: false,
          automatic_action_performed: false,
          authorizes_execution: false,
          changes_capital_authority: false,
        },
      ],
      preflight_fingerprint: '9'.repeat(64),
      financial_readiness_scope: 'risk_and_paper_shadow_attempt_only',
      risk_evaluation_performed: false,
      paper_shadow_run_performed: false,
      manual_ticket_created: false,
      persisted_facts_only: true,
      provider_contact_performed: false,
      database_writes_performed: false,
      manual_confirmation_required: true,
      does_not_submit_broker_order: true,
      does_not_mutate_oms: true,
      does_not_mutate_production_ledger: true,
      broker_submission_enabled: false,
      authorizes_execution: false,
      changes_capital_authority: false,
      profitability_claim: 'not_established',
      limitations: [
        'Passing this preflight permits only the canonical risk and paper/shadow attempt.',
      ],
    },
    recent_runs: [
      {
        run_id: 'market-session:2026-06-12:0931',
        run_type: 'market_session',
        mode: 'paper_shadow',
        status: 'blocked',
        started_at: '2026-06-12T09:31:00+08:00',
        finished_at: '2026-06-12T09:31:01+08:00',
        reason: 'outside_market_session',
      },
    ],
    promotion_states: [
      {
        strategy_id: 'dual_ma',
        stage: 'paper_shadow',
        status: 'active',
        updated_at: '2026-06-12T09:30:00+08:00',
      },
    ],
    execution_reconciliation_open_items: [
      {
        item_id: 1,
        order_id: 'OMS-1',
        status: 'awaiting_manual_confirmation',
        recommended_action: 'review_manual_confirmation',
      },
      {
        item_id: 2,
        order_id: 'OMS-2',
        status: 'awaiting_broker_evidence',
        recommended_action: 'import_broker_evidence',
      },
    ],
    current_per_order_reviews: {
      schema_version: 'karkinos.automation_current_per_order_reviews.v1',
      source_schema_version:
        'karkinos.current_per_order_confirmation_candidates.v1',
      status: 'no_current_candidates',
      candidate_count: 0,
      review_ready_count: 0,
      blocked_review_count: 0,
      source_truncated: false,
      next_operator_action: 'none_default_disabled',
      primary_candidate: null,
      candidates: [],
      source_blockers: [],
      reads_persisted_facts_only: true,
      provider_contact_performed: false,
      runtime_connector_query_performed: false,
      does_not_mutate_oms: true,
      does_not_mutate_production_ledger: true,
      does_not_mutate_risk: true,
      does_not_mutate_kill_switch: true,
      does_not_change_capital_authority: true,
      broker_submission_enabled: false,
      broker_cancel_enabled: false,
      authorizes_execution: false,
    },
    controlled_execution: {
      schema_version: 'karkinos.controlled_execution_operator_view.v3',
      as_of: '2026-06-12T09:33:00+08:00',
      status: 'no_session_evidence',
      next_operator_action: 'no_action_default_disabled',
      session_count: 0,
      visible_session_count: 0,
      current_window_session_count: 0,
      blocked_current_session_count: 0,
      paused_session_count: 0,
      sessions: [],
      latest_submission: null,
      latest_reconciliation: null,
      order_journey_count: 0,
      visible_order_journey_count: 0,
      latest_order_journey: null,
      recent_order_journeys: [],
      attention_order_journey_count: 0,
      visible_attention_order_journey_count: 0,
      attention_queue_truncated: false,
      primary_attention_order_journey: null,
      attention_order_journeys: [],
      source_blockers: [],
      reads_persisted_facts_only: true,
      provider_contact_performed: false,
      runtime_connector_query_performed: false,
      broker_submission_enabled: false,
      broker_cancel_enabled: false,
      authority_issue_enabled: false,
      authority_renew_enabled: false,
      authority_resume_enabled: false,
      automatic_scale_up_enabled: false,
      does_not_mutate_account_truth: true,
      does_not_mutate_oms: true,
      does_not_mutate_production_ledger: true,
      limitations: [],
    },
    limitations: [
      'Cockpit summary is read-only and does not submit broker orders.',
    ],
  },
  brokerGatewayStatusResponse = {
    schema_version: 'karkinos.broker_gateway_status.v1',
    broker_submission_enabled: false,
    kill_switch_enabled: false,
    kill_switch_reason: '',
    gateways: [
      {
        gateway_id: 'manual_ticket',
        display_name: 'Manual ticket',
        status: 'available',
        can_preview_orders: true,
        can_export_tickets: true,
        can_dry_run_orders: true,
        can_submit_orders: false,
        can_cancel_orders: false,
        can_query_orders: true,
        can_query_fills: true,
        can_query_positions: false,
        can_query_cash: false,
        blockers: [],
        limitations: ['Manual ticket only; no broker order is submitted.'],
      },
      {
        gateway_id: 'live_disabled',
        display_name: 'Live broker execution',
        status: 'disabled',
        can_preview_orders: false,
        can_export_tickets: false,
        can_dry_run_orders: false,
        can_submit_orders: false,
        can_cancel_orders: false,
        can_query_orders: false,
        can_query_fills: false,
        can_query_positions: false,
        can_query_cash: false,
        blockers: ['live_broker_disabled'],
        blocked_reason: 'Live broker submission is disabled by default.',
        limitations: ['Live broker submission remains disabled.'],
      },
    ],
  },
  brokerConnectorHealthResponse = {
    schema_version: 'karkinos.broker_connector_health_list.v2',
    broker_submission_enabled: false,
    provider_contact_performed: false,
    reads_persisted_facts_only: true,
    connectors: [],
  },
  brokerAccountFactsResponse = {
    schema_version: 'karkinos.broker_gateway_status.v1',
    gateway_id: 'staged_broker_evidence',
    status: 'empty',
    query_scope: 'staged_broker_evidence',
    submitted_to_broker: false,
    can_submit_orders: false,
    source_import_run_ids: [],
    broker_event_count: 0,
    cash_balances: [],
    positions: [],
    fills: [],
    limitations: ['This query reads staged broker evidence only.'],
  },
  brokerFillsQueryResponse = {
    schema_version: 'karkinos.broker_gateway.v1',
    gateway_id: 'staged_broker_evidence',
    status: 'empty',
    query_scope: 'staged_broker_fills',
    submitted_to_broker: false,
    can_submit_orders: false,
    symbol: null,
    source_import_run_ids: [],
    broker_event_count: 0,
    fill_count: 0,
    fills: [],
    limitations: ['This query reads staged broker fill evidence only.'],
  },
  brokerOrderQueryResponse = {
    schema_version: 'karkinos.broker_gateway.v1',
    gateway_id: 'manual_ticket',
    status: 'empty',
    query_scope: 'local_audit_and_staged_broker_evidence',
    submitted_to_broker: false,
    can_submit_orders: false,
    oms_order: null,
    gateway_event_count: 0,
    gateway_events: [],
    staged_broker_fill_count: 0,
    staged_broker_fills: [],
    limitations: ['This query reads local Karkinos facts only.'],
  },
  executionReconciliationRunsResponse = [],
  executionReconciliationRunDetailResponse = undefined,
  dailyCandidateRunResponse = undefined,
  signalActionDetail = 'Risk gate passed; prepare a manual order only if approved.',
  signalActionsResponse = [
    {
      id: 9,
      source_signal_id: 1,
      symbol: '600519',
      display_name: '贵州茅台',
      title: 'Increase 600519',
      detail: signalActionDetail,
      direction: 'buy',
      urgency: 'high',
      target_weight: 0.2,
      price: 123.45,
      strategy_id: 'dual_ma',
      timestamp: '2026-06-12T09:31:00+08:00',
      asset_class: 'stock',
      status: 'pending',
      risk_decision_id: 'RISK-1',
      risk_gate_passed: true,
      risk_gate_status: 'passed',
      risk_gate_severity: 'info',
      risk_gate_reasons: [],
      manual_confirmation_required: true,
      manual_confirmation_status: 'ready_for_manual_confirmation',
      manual_confirmation_reason: 'Risk gate passed.',
    },
  ],
  journalSourceRef = 'RISK-1',
  decisionQuality = decisionQualityResponse,
}: {
  todayResponse?: DecisionResponse;
  intradayResponse?: DecisionResponse;
  persistedManualTicketCandidates?: unknown[];
  tradingPlanResponse?: unknown;
  operationsTodayResponse?: unknown;
  automationCockpitResponse?: unknown;
  brokerGatewayStatusResponse?: unknown;
  brokerConnectorHealthResponse?: unknown;
  brokerAccountFactsResponse?: unknown;
  brokerFillsQueryResponse?: unknown;
  brokerOrderQueryResponse?: unknown;
  executionReconciliationRunsResponse?: unknown;
  executionReconciliationRunDetailResponse?: unknown;
  dailyCandidateRunResponse?: unknown;
  signalActionDetail?: string;
  signalActionsResponse?: unknown;
  journalSourceRef?: string | null;
  decisionQuality?: DecisionQualityView;
} = {}) {
  let currentDecisionQuality = decisionQuality;
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString();

      if (url.includes('/api/decision/quality/capture')) {
        const request = JSON.parse(String(init?.body ?? '{}')) as {
          captured_by?: string;
        };
        const capture = {
          schema_version: 'karkinos.decision_quality_capture.v1' as const,
          snapshot_id: 'decision-quality-fixture',
          decision_date: decisionQualityTarget.decision_date,
          captured_at: '2026-07-17T12:00:00+00:00',
          captured_by: request.captured_by ?? 'local-operator',
          qualified: true,
          request_fingerprint: 'c'.repeat(64),
          stored_target_fingerprint: decisionQualityTarget.target_fingerprint,
          stored_target: decisionQualityTarget,
        };
        const report = {
          ...currentDecisionQuality.report,
          status: 'complete' as const,
          score_percent: 100,
          evaluated_day_count: 1,
          qualified_day_count: 1,
          total_capture_count: 1,
          coverage_start: decisionQualityTarget.decision_date,
          coverage_end: decisionQualityTarget.decision_date,
          blockers: [],
          latest_by_day: [
            {
              snapshot_id: capture.snapshot_id,
              decision_date: capture.decision_date,
              captured_at: capture.captured_at,
              qualified: true,
              diagnostic_score_percent: 100,
              target_fingerprint: decisionQualityTarget.target_fingerprint,
              audit_valid: true,
            },
          ],
        };
        currentDecisionQuality = {
          ...currentDecisionQuality,
          report,
          current_day_capture: capture,
          current_day_captured: true,
          current_binding_valid: true,
        };
        return jsonResponse({
          schema_version: 'karkinos.decision_quality_capture.v1',
          capture,
          current_target: decisionQualityTarget,
          target_binding_valid: true,
          report,
          audit_replay: { valid: true, event_count: 1, errors: [] },
          reused: false,
          persisted_facts_only: true,
          provider_contacted: false,
          database_writes_performed: true,
          does_not_mutate_financial_state: true,
          authorizes_execution: false,
          authority_effect: 'none',
        });
      }
      if (url.includes('/api/decision/quality')) {
        return jsonResponse(currentDecisionQuality);
      }
      if (url.includes('/api/decision/daily-reports')) {
        return jsonResponse({
          schema_version: 'karkinos.decision.daily_report_index.v1',
          status: 'complete',
          reports: [],
          has_more: false,
          blockers: [],
        });
      }
      if (url.includes('/api/decision/today')) {
        return jsonResponse({
          ...todayResponse,
          trading_plan: tradingPlanResponse,
        });
      }
      if (url.includes('/api/decision/intraday')) {
        return jsonResponse(intradayResponse);
      }
      if (url.includes('/api/decision/trading-plan')) {
        return jsonResponse(tradingPlanResponse);
      }
      if (url.includes('/api/operations/today')) {
        return jsonResponse(operationsTodayResponse);
      }
      if (
        url.includes('/api/automation/daily-candidate/trial/reviews') &&
        init?.method === 'POST'
      ) {
        const request = JSON.parse(String(init.body ?? '{}')) as {
          expected_trial_fingerprint: string;
          decision: string;
          reviewed_by: string;
          note: string;
        };
        return jsonResponse({
          schema_version: 'karkinos.daily_candidate_trial_review.v2',
          review_id: 'daily-candidate-review-fixture',
          trial_fingerprint: request.expected_trial_fingerprint,
          execution_evidence_fingerprint: 'e'.repeat(64),
          decision: request.decision,
          reviewed_by: request.reviewed_by,
          note: request.note,
          status: 'recorded',
          rejection_reasons: [],
          broker_submission_enabled: false,
          authorizes_execution: false,
          changes_capital_authority: false,
        });
      }
      if (url.includes('/api/automation/run/daily-candidate')) {
        return jsonResponse(
          dailyCandidateRunResponse ?? {
            schema_version: 'karkinos.daily_decision_evidence_automation.v3',
            status: 'paper_shadow_completed',
            run_id: 'daily-candidate:2026-06-12:fixture',
            plan_date: '2026-06-12',
            input_fingerprint: 'b'.repeat(64),
            production_record_fingerprint: 'c'.repeat(64),
            decision_outcome: 'no_action',
            manual_ticket_candidate_count: 0,
            manual_order_ticket_candidates: [],
            no_action_reasons: ['market_data_not_trusted'],
            production_gate: {
              schema_version: 'karkinos.daily_candidate_production_gate.v1',
              status: 'blocked',
              blockers: ['market_data_not_trusted'],
              broker_submission_enabled: false,
              authorizes_execution: false,
              changes_capital_authority: false,
            },
            execution_closure: {
              schema_version: 'karkinos.daily_candidate_execution_closure.v1',
              status: 'blocked',
              production_order_count: 1,
              clear_order_count: 0,
              blockers: ['execution_reconciliation_not_clear:fixture'],
              evidence_fingerprint: 'd'.repeat(64),
              authorizes_execution: false,
              does_not_submit_broker_order: true,
              does_not_mutate_production_ledger: true,
              does_not_change_capital_authority: true,
            },
            profitability_claim: 'not_established_by_daily_run',
            manual_confirmation_required: true,
            broker_submission_enabled: false,
            does_not_submit_broker_order: true,
            does_not_mutate_production_ledger: true,
          },
        );
      }
      if (url.includes('/api/automation/cockpit')) {
        return jsonResponse(automationCockpitResponse);
      }
      if (url.includes('/api/broker-gateway/status')) {
        return jsonResponse(brokerGatewayStatusResponse);
      }
      if (url.includes('/api/broker-gateway/connectors/health')) {
        return jsonResponse(brokerConnectorHealthResponse);
      }
      if (url.includes('/api/broker-gateway/account-facts')) {
        return jsonResponse(brokerAccountFactsResponse);
      }
      if (url.includes('/api/broker-gateway/fills/query')) {
        return jsonResponse(brokerFillsQueryResponse);
      }
      if (url.includes('/api/broker-gateway/orders/')) {
        return jsonResponse(brokerOrderQueryResponse);
      }
      if (url.includes('/api/execution-reconciliation/runs/')) {
        const executionReconciliationRunDetail =
          executionReconciliationRunDetailResponse ??
          (Array.isArray(executionReconciliationRunsResponse)
            ? executionReconciliationRunsResponse[0]
            : executionReconciliationRunsResponse);
        return jsonResponse(executionReconciliationRunDetail ?? null);
      }
      if (url.includes('/api/execution-reconciliation/runs')) {
        return jsonResponse(executionReconciliationRunsResponse);
      }
      if (url.includes('/api/operations/paper-shadow/run')) {
        return jsonResponse({
          run_id: 'shadow:2026-06-12:abc123',
          status: 'within_expectations',
          does_not_submit_broker_order: true,
          does_not_mutate_production_ledger: true,
        });
      }
      if (url.includes('/api/signals/actions')) {
        return jsonResponse(signalActionsResponse);
      }
      if (url.includes('/api/signals/journal/1/review/preview')) {
        return jsonResponse({
          schema_version: 'karkinos.decision_outcome_review_target.v1',
          signal_id: 1,
          signal_fingerprint: 'a'.repeat(64),
          execution_evidence: {
            status: 'not_executed',
            order_count: 0,
            fill_count: 0,
          },
          strategy_contribution_report: {
            schema_version: 'karkinos.account_strategy_contribution.v2',
            contribution_status: 'no_linked_fills',
            evidence_binding_status: 'not_applicable',
            net_contribution: null,
            valuation_snapshot_id: null,
            ledger_cutoff_id: 0,
            contribution_fingerprint: null,
          },
          financial_evidence_status: 'not_applicable',
          valuation_snapshot_id: null,
          ledger_cutoff_id: 0,
          contribution_fingerprint: null,
          allowed_outcomes: ['inconclusive', 'not_executed'],
          blockers: [],
          limitations: [],
          target_fingerprint: 'b'.repeat(64),
          persisted_facts_only: true,
          provider_contacted: false,
          database_writes_performed: false,
          authorizes_execution: false,
          authority_effect: 'none',
        });
      }
      if (url.endsWith('/api/signals/journal/1/review')) {
        return jsonResponse({
          schema_version: 'karkinos.decision_outcome_review.v1',
          review: {
            review_id: 'decision-review-fixture',
            signal_id: 1,
            reviewed_at: '2026-07-17T12:00:00+00:00',
            reviewed_by: 'local-operator',
            user_decision: 'ignored',
            outcome: 'not_executed',
            note: 'No order was created.',
            stored_target_fingerprint: 'b'.repeat(64),
          },
          current_target: {
            schema_version: 'karkinos.decision_outcome_review_target.v1',
            signal_id: 1,
            signal_fingerprint: 'a'.repeat(64),
            execution_evidence: {
              status: 'not_executed',
              order_count: 0,
              fill_count: 0,
            },
            strategy_contribution_report: {
              schema_version: 'karkinos.account_strategy_contribution.v2',
              contribution_status: 'no_linked_fills',
              evidence_binding_status: 'not_applicable',
              net_contribution: null,
              valuation_snapshot_id: null,
              ledger_cutoff_id: 0,
              contribution_fingerprint: null,
            },
            financial_evidence_status: 'not_applicable',
            valuation_snapshot_id: null,
            ledger_cutoff_id: 0,
            contribution_fingerprint: null,
            allowed_outcomes: ['inconclusive', 'not_executed'],
            blockers: [],
            limitations: [],
            target_fingerprint: 'b'.repeat(64),
            persisted_facts_only: true,
            provider_contacted: false,
            database_writes_performed: false,
            authorizes_execution: false,
            authority_effect: 'none',
          },
          target_binding_valid: true,
          audit_replay: { valid: true, event_count: 1, errors: [] },
          reused: false,
          persisted_facts_only: true,
          provider_contacted: false,
          database_writes_performed: true,
          does_not_mutate_financial_state: true,
          authorizes_execution: false,
          authority_effect: 'none',
        });
      }
      if (url.includes('/api/signals/journal')) {
        return jsonResponse([
          {
            signal: {
              id: 1,
              timestamp: '2026-06-12T09:30:00+08:00',
              strategy_id: 'dual_ma',
              symbol: '600519',
              display_name: '贵州茅台',
              direction: 'buy',
              target_weight: 0.2,
              price: 123.45,
              asset_class: 'stock',
            },
            action_task: null,
            risk_decision: null,
            review: null,
            latest_event: {
              event_type: 'risk.signal.recorded',
              timestamp: '2026-06-12T09:31:00+08:00',
              source: 'risk_decisions',
              source_ref: journalSourceRef,
            },
          },
        ]);
      }
      if (url.includes('/api/trading/actions/9/manual-order')) {
        return jsonResponse({
          order_id: 'manual-order-9',
          status: 'pending_confirm',
        });
      }
      return new Response('Not found', { status: 404 });
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

type RenderDecisionOptions = Parameters<typeof installDecisionFetchMock>[0] & {
  locale?: 'en' | 'zh';
};

function renderDecisionCockpit(options?: RenderDecisionOptions) {
  window.localStorage.clear();
  if (options?.locale) {
    window.localStorage.setItem('karkinos.locale', options.locale);
  }
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes('prefers-color-scheme: dark'),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const { locale: _locale, ...fetchOptions } = options ?? {};
  const fetchMock = installDecisionFetchMock(fetchOptions);
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <DecisionCockpitPage />
      </QueryClientProvider>
    </PreferencesProvider>,
  );
  return { fetchMock };
}

async function findDailyTradingPlanWith(expectedText: string) {
  const plan = await screen.findByTestId('decision-daily-trading-plan');
  await waitFor(() => {
    expect(plan.textContent).toContain(expectedText);
  });
  return plan;
}

async function openAutomationDisclosure() {
  const details = await screen.findByTestId('decision-automation-disclosure');
  fireEvent.click(details.querySelector('summary')!);
}

async function openDecisionSupportingDetails() {
  const details = await screen.findByTestId('decision-supporting-details');
  if (!details.hasAttribute('open')) {
    fireEvent.click(details.querySelector('summary') as HTMLElement);
  }
  return details;
}

async function expandDecisionSummary(locale: 'en' | 'zh' = 'en') {
  await openDecisionSupportingDetails();
  fireEvent.click(
    await screen.findByRole('button', {
      name: locale === 'zh' ? '展开状态明细' : 'Expand status details',
    }),
  );
}

async function expandDecisionWorkflow(locale: 'en' | 'zh' = 'en') {
  await openDecisionSupportingDetails();
  fireEvent.click(
    await screen.findByRole('button', {
      name: locale === 'zh' ? '展开通道明细' : 'Expand channel details',
    }),
  );
}

async function expandDecisionCandidates(locale: 'en' | 'zh' = 'en') {
  await openDecisionSupportingDetails();
  const buttons = await screen.findAllByRole('button', {
    name: locale === 'zh' ? '展开证据明细' : 'Expand evidence',
  });
  for (const button of buttons) {
    fireEvent.click(button);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('shows a failed daily generation separately from the action queue', async () => {
  renderDecisionCockpit({
    locale: 'zh',
    todayResponse: {
      ...dailyDecision,
      decision: 'no_action',
      candidates: [],
      generation: {
        run_date: '2026-06-12',
        status: 'failed_closed',
        attempt_run_id: 'attempt-1',
        daily_evidence_run_id: null,
        scan_run_id: null,
        failure_stage: 'initial_plan_read',
        failure_code: 'portfolio_snapshot_revision_changed',
        recommendation_authoritative: false,
      },
    },
  });

  const status = await screen.findByTestId('decision-daily-generation-status');
  expect(status.textContent).toContain('今日候选生成失败');
  expect(status.textContent).toContain('2026-06-12');
  expect(
    await screen.findByTestId('decision-daily-reports-disclosure'),
  ).toBeTruthy();
});

test('does not offer a manual ticket for an unbound daily scan signal', async () => {
  renderDecisionCockpit({
    locale: 'zh',
    todayResponse: {
      ...dailyDecision,
      decision: 'no_action',
      candidates: [],
      generation: {
        run_date: '2026-06-12',
        status: 'failed_closed',
        attempt_run_id: 'attempt-1',
        daily_evidence_run_id: null,
        scan_run_id: null,
        failure_stage: 'after_scan',
        failure_code: 'final_evidence_missing',
        bound_scan_action_ids: [91],
        formal_candidate_action_ids: [91],
        recommendation_authoritative: false,
      },
    },
    signalActionsResponse: [
      {
        id: 91,
        source_signal_id: 11,
        symbol: '600869',
        title: 'Unbound scan signal',
        detail: 'Pending',
        direction: 'buy',
        urgency: 'medium',
        target_weight: 0.25,
        price: 22.03,
        strategy_id: 'ai_formula_shadow:candidate-1',
        timestamp: '2026-06-12T09:35:00+08:00',
        asset_class: 'stock',
        status: 'pending',
        risk_decision_id: 'RISK-91',
        risk_gate_passed: true,
        risk_gate_status: 'passed',
        risk_gate_severity: 'info',
        risk_gate_reasons: [],
        manual_confirmation_required: true,
        manual_confirmation_status: 'ready_for_manual_confirmation',
        manual_confirmation_reason: 'Risk passed',
      },
    ],
  });

  expect(await screen.findByText(/此信号未绑定今日最终报告/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: '准备手工订单' })).toBeNull();
});

test('renders a structured workspace while primary decision evidence loads', () => {
  window.localStorage.clear();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes('prefers-color-scheme: dark'),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  vi.stubGlobal(
    'fetch',
    vi.fn(() => new Promise<Response>(() => undefined)),
  );
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <DecisionCockpitPage />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  const loadingWorkspace = screen.getByTestId('decision-loading-workspace');
  expect(loadingWorkspace.getAttribute('aria-busy')).toBe('true');
  expect(
    screen.getByRole('heading', { level: 1, name: 'Decision platform' }),
  ).toBeTruthy();
  expect(screen.getByTestId('decision-loading-metrics').textContent).toContain(
    'Candidate pool',
  );
  expect(screen.getByTestId('decision-loading-metrics').textContent).toContain(
    'Manual confirmations',
  );
  expect(
    screen.getByLabelText('Today operating posture · Loading'),
  ).toBeTruthy();
  expect(
    screen.getByRole('heading', {
      level: 2,
      name: 'Evidence-first review order',
    }),
  ).toBeTruthy();
  expect(
    screen.getByTestId('decision-loading-gate-rows').children,
  ).toHaveLength(5);
  expect(
    screen.getByRole('heading', {
      level: 2,
      name: 'Manual-confirmation plan',
    }),
  ).toBeTruthy();
  expect(
    document.querySelector(
      '[data-workbench-primitive="evidence-loading-layout"]',
    ),
  ).toBeNull();
  expect(loadingWorkspace.textContent).not.toContain('--');
  expect(
    within(screen.getByTestId('decision-loading-gate-rows')).getAllByText(
      'Loading',
    ),
  ).toHaveLength(5);
  expect(loadingWorkspace.textContent).not.toMatch(/[¥$€£]|\d+[,.]\d{2}/);
});

test('loads the saved daily decision before starting dependent reads', async () => {
  window.localStorage.clear();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes('prefers-color-scheme: dark'),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const baseFetch = installDecisionFetchMock();
  let resolveToday!: (response: Response) => void;
  let resolveIntraday!: (response: Response) => void;
  const todayRequest = new Promise<Response>((resolve) => {
    resolveToday = resolve;
  });
  const intradayRequest = new Promise<Response>((resolve) => {
    resolveIntraday = resolve;
  });
  const published = {
    read_only: true,
    authorizes_execution: false,
    scan_run_id: 'scan',
    day: '2026-09-23',
    published_at: '2026-09-23T09:36:00+08:00',
    notification_status: 'console_only',
    entries: [
      {
        symbol: '600001',
        side: 'buy',
        action_id: 1,
        limit_price: '10.25',
        actual: { status: 'no_linked_record' },
      },
    ],
  };
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/api/decision/ticket-review'))
      return jsonResponse({
        read_only: true,
        authorizes_execution: false,
        decision_date: '2026-09-23',
        generation: {
          run_date: '2026-09-23',
          status: 'completed_with_candidates',
          scan_run_id: 'scan',
        },
        ticket_review: published,
      });
    if (url.includes('/api/decision/today')) return todayRequest;
    if (url.includes('/api/decision/intraday')) return intradayRequest;
    return baseFetch(input, init);
  });
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <DecisionCockpitPage />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([input]) =>
        String(input).includes('/api/decision/today'),
      ),
    ).toBe(true),
  );
  expect(
    (await screen.findByTestId('morning-ticket-review')).textContent,
  ).toContain('600001');
  expect(document.querySelector('a[href="/trading"]')).toBeNull();
  expect(fetchMock.mock.calls.map(([path]) => String(path))).toContain(
    '/api/decision/today?include_plan=true',
  );
  const dependentPaths = [
    '/api/decision/trading-plan',
    '/api/decision/intraday',
    '/api/decision/quality',
    '/api/signals/actions',
    '/api/signals/journal',
    '/api/operations/today',
    '/api/automation/cockpit',
    '/api/broker-gateway/status',
    '/api/broker-gateway/connectors/health',
    '/api/broker-gateway/account-facts',
    '/api/broker-gateway/fills/query',
    '/api/execution-reconciliation/runs',
  ];
  for (const path of dependentPaths) {
    expect(
      fetchMock.mock.calls.some(([input]) => String(input).includes(path)),
    ).toBe(false);
  }

  await act(async () => {
    resolveToday(
      jsonResponse({
        ...dailyDecision,
        decision_date: '2026-09-23',
        generation: {
          run_date: '2026-09-23',
          status: 'completed_with_candidates',
          scan_run_id: 'scan',
        },
        trading_plan: {
          plan_date: '2026-09-23',
          buy_screening: {
            status: 'incomplete',
            market_date: '2026-09-22',
            strategy_count: 1,
            gaps: [{ strategy_id: 'demo', unresolved: 1 }],
          },
          account_action_recommendation: {
            decision_date: '2026-09-23',
            promoted_scan: { run_id: 'scan' },
            reason_codes: [],
          },
          ticket_review: published,
          order_intents: [],
          candidate_pool: [],
          blockers: [],
          order_intent_count: 0,
          candidate_pool_count: 0,
        },
      }),
    );
  });

  const result = await screen.findByTestId('decision-daily-generation-status');
  expect(result.textContent).toContain('Buy screening incomplete');
  expect(result.textContent).toContain('Data unverified for 1 stock');
  expect(await screen.findByText('Decision platform')).toBeTruthy();
  expect(screen.getByTestId('decision-intraday-state').textContent).toContain(
    'Intraday evidence is still loading.',
  );
  await waitFor(() => {
    for (const path of dependentPaths) {
      const needed = [
        '/api/decision/intraday',
        '/api/signals/actions',
        '/api/signals/journal',
        '/api/operations/today',
      ].includes(path);
      expect(
        fetchMock.mock.calls.some(([input]) => String(input).includes(path)),
      ).toBe(needed);
    }
  });

  await act(async () => {
    resolveIntraday(jsonResponse(intradayDecision));
  });

  await waitFor(() =>
    expect(screen.queryByTestId('decision-intraday-state')).toBeNull(),
  );

  const original = queryClient.getQueryData<PublishedTicketSummary>([
    'decision',
    'ticket-review',
  ])!;
  const morning = original.ticket_review!;
  await act(async () => {
    queryClient.setQueryData(['decision', 'ticket-review'], {
      ...original,
      ticket_review: {
        ...morning,
        entries: morning.entries.map((row) => ({ ...row, symbol: '600002' })),
      },
    });
  });
  expect(
    await screen.findByText(/Manual confirmation is paused/),
  ).toBeVisible();
  expect(screen.getByTestId('morning-ticket-review')).toHaveTextContent(
    '600002',
  );
  await act(async () => {
    queryClient.setQueryData(['decision', 'ticket-review'], original);
  });
  await waitFor(() =>
    expect(screen.queryByText(/Manual confirmation is paused/)).toBeNull(),
  );

  // A newer publication must remove stale actions even while a plan refresh
  // is in flight. History remains readable without requesting a new ticket.
  await act(async () => {
    const key = ['decision', 'ticket-review'];
    queryClient.setQueryData<PublishedTicketSummary>(key, (previous) =>
      previous?.ticket_review && previous.generation
        ? {
            ...previous,
            generation: { ...previous.generation, scan_run_id: 'replacement' },
            ticket_review: {
              ...previous.ticket_review,
              scan_run_id: 'replacement',
            },
          }
        : previous,
    );
  });
  expect(await screen.findByText(/Manual confirmation is paused/)).toBeTruthy();
  expect(screen.getByTestId('morning-ticket-review')).toBeTruthy();
  expect(screen.queryByTestId('decision-loading-workspace')).toBeNull();
  expect(screen.queryByTestId('decision-daily-trading-plan')).toBeNull();
  expect(
    document.querySelector('a.app-button-primary[href="/trading"]'),
  ).toBeNull();
  await screen.findByRole('button', { name: 'Recheck plan' });
  const history = screen.getByTestId('decision-daily-reports-disclosure');
  fireEvent.click(history.querySelector('summary')!);
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([path]) =>
        String(path).includes('/api/decision/daily-reports'),
      ),
    ).toBe(true),
  );
});

function contributionDecision(): DecisionResponse {
  return {
    ...dailyDecision,
    summary: {
      ...dailyDecision.summary,
      strategy_attribution: {
        gate_status: 'pass',
        strategy_id: 'dual_ma',
        assignment_status: 'active',
        attribution_status: 'complete',
        contribution_status: 'estimated_from_linked_fills',
        has_evidence: true,
        linked_fill_count: 2,
        net_contribution: 129.5,
        gross_realized_pnl: 8,
        gross_unrealized_pnl: 128.5,
        total_commission: 5,
        total_slippage: 1.5,
        total_tax: 0.5,
        manual_unattributed_pnl: 12,
        cash_flow_pnl: 3,
        unattributed_account_pnl: 4,
        required_actions: [],
        blocking_reasons: [],
        limitations: [],
      },
    },
  } as DecisionResponse;
}

test('renders read-only daily trading plan order intent preview', async () => {
  renderDecisionCockpit({ locale: 'en' });

  const plan = await findDailyTradingPlanWith('Manual confirmation ready');

  expect(
    screen.queryByTestId('decision-daily-trading-plan-disclosure'),
  ).toBeNull();
  expect(plan.textContent).toContain('Daily trading plan');
  expect(plan.textContent).toContain('Manual confirmation ready');
  expect(plan.textContent).toContain('Order intent previews');
  expect(plan.textContent).toContain('600519');
  expect(plan.textContent).toContain('600');
  expect(plan.textContent).toContain('Position after');
  expect(plan.textContent).toContain('800');
  expect(plan.textContent).toContain('Cost basis');
  expect(plan.textContent).toContain('Constraint checks');
  expect(plan.textContent).toContain('Trading unit');
  expect(plan.textContent).toContain('Cash buffer');
  expect(plan.textContent).toContain('-¥74,082.30');
  expect(plan.textContent).toContain('Does not submit broker orders');
  expect(plan.textContent).toContain('Paper/shadow simulation review');
  expect(plan.textContent).toContain('Review required');
  expect(plan.textContent).toContain('Review paper/shadow divergence evidence');
  expect(plan.textContent).toContain('Sim orders');
  expect(plan.textContent).toContain('Sim fills');
  expect(plan.textContent).toContain('Divergence reviews');
  expect(plan.textContent).toContain('Sim fee/tax');
  expect(plan.textContent).toContain('¥12.35');
  expect(plan.textContent).toContain('Sim slippage');
  expect(plan.textContent).toContain('¥4.50');
  expect(plan.textContent).toContain('Sim total cost');
  expect(plan.textContent).toContain('¥16.85');
  expect(plan.textContent).toContain('stock_a_commission_v1');
  expect(plan.textContent).toContain('Expected strategy behavior');
  expect(plan.textContent).toContain('Expected orders: 1');
  expect(plan.textContent).toContain('Decision: Buy');
  expect(plan.textContent).toContain('Symbols: 600519');
  expect(plan.textContent).toContain('Sides: Buy: 1');
  expect(plan.textContent).toContain('Strategy signal · dual_ma');
  expect(plan.textContent).toContain('Execution comparison');
  expect(plan.textContent).toContain('Matched orders: 1');
  expect(plan.textContent).toContain(
    'Diverged orders: Simulation review order · SHADOW-2026-06-12-9',
  );
  expect(plan.textContent).toContain('Sim statuses: partially filled: 1');
  expect(plan.textContent).toContain('Filled qty: SHADOW-2026-06-12-9: 40');
  expect(plan.textContent).toContain('Remaining qty: SHADOW-2026-06-12-9: 60');
  expect(plan.textContent).toContain('Realized market context');
  expect(plan.textContent).toContain('Price basis: latest quote: 1');
  expect(plan.textContent).toContain(
    '600519 · expected ¥10.00 · fills ¥10.05 · slippage ¥2.00',
  );
  expect(plan.textContent).toContain(
    'Simulation evidence only; no broker submission',
  );
  expect(plan.textContent).toContain('Does not mutate production ledger');
});

test('collapses an idle persisted trading plan without hiding its evidence', async () => {
  renderDecisionCockpit({
    locale: 'en',
    tradingPlanResponse: {
      schema_version: 'karkinos.daily_trading_plan.v1',
      plan_date: '2026-06-12',
      generated_at: '2026-06-12T09:31:00+08:00',
      source_decision: 'hold',
      conclusion_status: 'no_manual_action',
      primary_target: 'decision',
      candidate_pool_count: 0,
      manual_ready_count: 0,
      order_intent_count: 0,
      blocked_count: 0,
      available_cash: 100000,
      total_equity: 40000,
      default_execution_mode: 'manual_confirmation',
      broker_bridge_status: 'disabled',
      order_intents: [],
      blockers: [],
      limitations: [
        'Order intents are manual-confirmation previews, not broker submissions.',
      ],
    },
  });

  const disclosure = await screen.findByTestId(
    'decision-daily-trading-plan-disclosure',
  );
  expect(disclosure.tagName).toBe('DETAILS');
  expect(disclosure.hasAttribute('open')).toBe(false);
  expect(disclosure.textContent).toContain('Manual-confirmation plan');
  expect(disclosure.textContent).toContain('No manual action required');
  expect(disclosure.textContent).toContain(
    '0 candidates · 0 order intent previews · 0 blockers',
  );

  fireEvent.click(disclosure.querySelector('summary')!);
  expect(disclosure.hasAttribute('open')).toBe(true);
  const plan = within(disclosure).getByTestId('decision-daily-trading-plan');
  expect(plan.textContent).toContain('No manual action required');
  expect(plan.textContent).toContain('No manual-confirmation order intents.');
});

test('shows a gated candidate signal when no executable order intent exists', async () => {
  const candidate = {
    ...dailyDecision.candidates[0],
    action: 'sell' as const,
    symbol: '600066',
    display_name: '宇通客车',
    title: 'Exit 600066',
    detail: '趋势策略产生卖出候选，但尚未完成今日风控。',
    target_weight: 0,
    risk_gate_status: 'not_checked',
    manual_confirmation_status: 'awaiting_risk_gate',
    evidence: {
      ...dailyDecision.candidates[0].evidence,
      signal: {
        ...dailyDecision.candidates[0].evidence.signal,
        symbol: '600066',
        display_name: '宇通客车',
        target_weight: 0,
      },
      risk_gate: {
        status: 'not_checked',
        decision_id: null,
        passed: null,
        severity: null,
        reasons: [],
      },
      manual_confirmation: {
        required: true,
        status: 'awaiting_risk_gate',
        reason: 'Risk gate has not run.',
      },
    },
  };
  renderDecisionCockpit({
    locale: 'zh',
    todayResponse: {
      ...dailyDecision,
      decision: 'review_required',
      summary: {
        ...dailyDecision.summary,
        candidate_count: 1,
        risk_blocked_count: 0,
        ready_for_manual_confirmation_count: 0,
      },
      candidates: [candidate],
    },
    tradingPlanResponse: {
      schema_version: 'karkinos.daily_trading_plan.v1',
      plan_date: '2026-08-12',
      generated_at: '2026-08-12T11:26:08+08:00',
      source_decision: 'review_required',
      conclusion_status: 'no_manual_action',
      primary_target: 'trading',
      candidate_pool_count: 1,
      manual_ready_count: 0,
      order_intent_count: 0,
      blocked_count: 1,
      available_cash: 100000,
      total_equity: 100000,
      default_execution_mode: 'manual_confirmation',
      broker_bridge_status: 'disabled',
      order_intents: [],
      blockers: [
        {
          action_id: 9,
          symbol: '600066',
          reason: 'awaiting_risk_gate',
          target: 'risk',
          risk_gate_status: 'not_checked',
          manual_confirmation_status: 'awaiting_risk_gate',
        },
      ],
      limitations: [
        'Candidate signals are research evidence, not executable orders.',
      ],
    },
  });

  expect(
    screen.queryByTestId('decision-daily-trading-plan-disclosure'),
  ).toBeNull();
  const plan = await findDailyTradingPlanWith('有候选信号，暂无可执行订单');
  const signal = within(plan).getByTestId(
    'decision-daily-candidate-signal-600066',
  );
  expect(plan.textContent).toContain('今日候选信号（仅研究，不是订单）');
  expect(signal.textContent).toContain('宇通客车 600066');
  expect(signal.textContent).toContain('卖出');
  expect(signal.textContent).toContain('当前阻断');
  expect(signal.textContent).toContain('等待风控门禁');
  expect(plan.textContent).toContain('暂无可人工确认的订单意图。');
});

test('renders cash shortfall in daily trading plan without manual readiness', async () => {
  renderDecisionCockpit({
    locale: 'en',
    tradingPlanResponse: {
      schema_version: 'karkinos.daily_trading_plan.v1',
      plan_date: '2026-06-12',
      generated_at: '2026-06-12T09:31:00+08:00',
      source_decision: 'buy',
      conclusion_status: 'cash_shortfall',
      primary_target: 'portfolio',
      candidate_pool_count: 1,
      manual_ready_count: 0,
      order_intent_count: 1,
      blocked_count: 1,
      available_cash: 1000,
      total_equity: 50000,
      default_execution_mode: 'manual_confirmation',
      broker_bridge_status: 'disabled',
      order_intents: [
        {
          action_id: 9,
          symbol: '600519',
          asset_class: 'stock',
          side: 'buy',
          target_weight: 0.2,
          estimated_price: 10,
          estimated_quantity: 1000,
          quantity_basis: 'target_weight_total_equity_lot_rounded',
          estimated_gross_amount: 10000,
          estimated_total_fee: 5.1,
          estimated_net_cash_impact: -10005.1,
          available_cash_before: 1000,
          available_cash_after: -9005.1,
          cash_status: 'insufficient_cash',
          cash_shortfall: 9005.1,
          constraint_checks: [
            {
              id: 'cash_buffer',
              status: 'blocked',
              target: 'portfolio',
              cash_buffer_shortfall: 9005.1,
            },
          ],
          fee_breakdown: {
            commission: '5.00',
            transfer_fee: '0.100000',
            total_fee: '5.10',
          },
          risk_gate_status: 'passed',
          manual_confirmation_status: 'ready_for_manual_confirmation',
          submission_status: 'blocked_by_cash_shortfall',
          does_not_submit_broker_order: true,
          evidence_refs: ['decision_action:9', 'strategy:dual_ma'],
        },
      ],
      blockers: [
        {
          action_id: 9,
          symbol: '600519',
          reason: 'insufficient_cash',
          target: 'portfolio',
          risk_gate_status: 'passed',
          manual_confirmation_status: 'ready_for_manual_confirmation',
        },
      ],
      limitations: [
        'Order intents are manual-confirmation previews, not broker submissions.',
      ],
    },
  });

  const plan = await findDailyTradingPlanWith('Cash shortfall');

  expect(plan.textContent).toContain('Cash shortfall');
  expect(plan.textContent).toContain(
    '1 candidates · 1 order intent previews · 1 blockers',
  );
  expect(plan.textContent).toContain('¥9,005.10');
  expect(plan.textContent).toContain('Does not submit broker orders');
});

test('renders daily and intraday decision cockpit evidence without execution', async () => {
  renderDecisionCockpit();

  await expandDecisionSummary();
  await expandDecisionCandidates();

  expect(await screen.findByText('Decision platform')).toBeTruthy();
  const supportingDetails = await screen.findByTestId(
    'decision-supporting-details',
  );
  expect(supportingDetails.querySelector('summary')?.textContent).toContain(
    'candidates',
  );
  expect(screen.queryByLabelText('Today operating posture')).toBeNull();
  expect(
    await screen.findByRole('table', {
      name: 'Evidence-first review order',
    }),
  ).toBeTruthy();
  expect((await screen.findAllByText('Daily lane')).length).toBeGreaterThan(0);
  expect((await screen.findAllByText('Intraday lane')).length).toBeGreaterThan(
    0,
  );
  expect((await screen.findAllByText('Decision: Buy')).length).toBeGreaterThan(
    0,
  );
  expect(
    (await screen.findAllByText('贵州茅台 600519')).length,
  ).toBeGreaterThan(0);
  expect(await screen.findByText('Risk gate: Passed')).toBeTruthy();
  expect(
    await screen.findByText('Manual: Ready for manual confirmation'),
  ).toBeTruthy();
  expect(await screen.findByText('After-cost/OOS: Attached')).toBeTruthy();
  expect(await screen.findByText('Data freshness: Live')).toBeTruthy();
  expect(await screen.findByText('Account truth: Pass')).toBeTruthy();
  expect(await screen.findByText('Account truth score: 98')).toBeTruthy();
  expect(await screen.findByText('Journal: Risk signal recorded')).toBeTruthy();
  expect(await screen.findByText('Signal action queue')).toBeTruthy();
  expect(await screen.findByText('Prepare manual order')).toBeTruthy();
  expect(await screen.findByText('Signal journal')).toBeTruthy();
  expect(await screen.findByText('Market health: Partial')).toBeTruthy();
  expect(await screen.findByText('Portfolio equity: ¥40,000.00')).toBeTruthy();
  expect(
    await screen.findByText('No intraday stock or ETF action candidates'),
  ).toBeTruthy();
  expect(
    screen.queryByText('no_intraday_stock_or_etf_action_tasks'),
  ).toBeNull();
  const candidateCard = await screen.findByTestId(
    'decision-candidate-card-600519',
  );
  expect(
    within(candidateCard)
      .getByRole('link', { name: 'Open trading review: 贵州茅台 600519' })
      .getAttribute('href'),
  ).toBe('/trading');
  const backtestEvidenceHref = within(candidateCard)
    .getByRole('link', { name: 'Open Backtest evidence: 贵州茅台 600519' })
    .getAttribute('href');
  const backtestEvidenceUrl = new URL(
    String(backtestEvidenceHref),
    'http://localhost',
  );
  expect(backtestEvidenceUrl.pathname).toBe('/backtest');
  expect(backtestEvidenceUrl.searchParams.get('symbol')).toBe('600519');
  expect(backtestEvidenceUrl.searchParams.get('assetClass')).toBe('stock');
  expect(backtestEvidenceUrl.searchParams.get('strategy')).toBe('dual_ma');
  expect(
    within(candidateCard)
      .getByRole('link', { name: 'Open holding detail: 贵州茅台 600519' })
      .getAttribute('href'),
  ).toBe('/portfolio/600519');
  expect(screen.queryByText(/automatic execution/i)).toBeNull();
});

test('labels supporting decision detail as a candidate pool in Chinese', async () => {
  renderDecisionCockpit({ locale: 'zh' });

  const details = await screen.findByTestId('decision-supporting-details');
  expect(details.querySelector('summary')?.textContent).toContain('候选池 1');
  expect(document.body.textContent).not.toContain('候选动作 1');
});

test('collapses dense signal action queues until the user asks for details', async () => {
  renderDecisionCockpit({
    locale: 'zh',
    signalActionsResponse: Array.from({ length: 8 }, (_, index) => ({
      id: index + 1,
      source_signal_id: index + 1,
      symbol: `6005${index}`,
      display_name: `测试标的 ${index + 1}`,
      title: `Increase 6005${index}`,
      detail: 'Risk gate passed; prepare a manual order only if approved.',
      direction: 'buy',
      urgency: 'high',
      target_weight: 0.2,
      price: 123.45,
      strategy_id: 'dual_ma',
      timestamp: '2026-06-12T09:31:00+08:00',
      asset_class: 'stock',
      status: 'pending',
      risk_decision_id: `RISK-${index + 1}`,
      risk_gate_passed: true,
      risk_gate_status: 'passed',
      risk_gate_severity: 'info',
      risk_gate_reasons: [],
      manual_confirmation_required: true,
      manual_confirmation_status: 'ready_for_manual_confirmation',
      manual_confirmation_reason: 'Risk gate passed.',
    })),
  });

  const collapsed = await screen.findByTestId('signal-queue-collapsed');
  expect(collapsed.textContent).toContain('8 个信号动作已汇总');
  expect(screen.queryByTestId('signal-action-card-1')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '展开信号动作' }));
  expect(await screen.findByTestId('signal-action-card-1')).toBeTruthy();
});

test('keeps prior-day signals in the journal but out of the current action queue', async () => {
  renderDecisionCockpit({
    signalActionsResponse: [
      {
        id: 99,
        symbol: '600869',
        timestamp: '2026-06-11T09:35:00+08:00',
      },
    ],
  });

  const queue = await screen.findByTestId('decision-signal-queue-register');
  expect(await within(queue).findByTestId('signal-journal-panel')).toBeTruthy();
  expect(within(queue).queryByTestId('signal-action-card-99')).toBeNull();
});

test.each(['en', 'zh'] as const)(
  'keeps blocked account gates ahead of an empty signal queue without inventing approval in %s',
  async (locale) => {
    const blockedToday: DecisionResponse = {
      ...dailyDecision,
      decision: 'no_action',
      requires_manual_confirmation: false,
      candidates: [],
      summary: {
        ...dailyDecision.summary,
        candidate_count: 0,
        ready_for_manual_confirmation_count: 0,
        workflow_tasks: [
          {
            id: 'account_truth',
            priority: 20,
            status: 'blocked',
            title: 'Account truth',
            description: 'Broker evidence is required before decision review.',
            required_actions: ['import_and_reconcile_broker_evidence'],
            blocking_reasons: ['account_truth_score_unavailable'],
            evidence: { gate_status: 'blocked', score: null },
          },
        ],
      },
    };
    renderDecisionCockpit({
      todayResponse: blockedToday,
      signalActionsResponse: [],
      locale,
    });

    const queue = await screen.findByTestId('decision-signal-queue-register');
    expect(
      await within(queue).findByText(
        locale === 'zh'
          ? '当前没有待处理的信号动作。'
          : 'No pending signal actions are available.',
      ),
    ).toBeTruthy();
    const gates = screen.getByTestId('decision-gate-matrix');
    const gateToggle = within(
      screen.getByTestId('decision-gate-disclosure'),
    ).getByRole('button');
    expect(gateToggle.getAttribute('aria-expanded')).toBe('false');
    expect(
      within(gates).getByTestId('decision-gate-track').textContent,
    ).toContain(locale === 'zh' ? '阻断' : 'Blocked');
    fireEvent.click(gateToggle);
    const accountGate = within(gates).getByRole('row', {
      name: locale === 'zh' ? /账户事实/ : /Account truth/,
    });
    expect(accountGate.textContent).toContain(
      locale === 'zh' ? '阻断' : 'Blocked',
    );
    const guide = screen.getByTestId('decision-next-action-guide');
    expect(within(guide).getByRole('link').getAttribute('href')).toBe(
      '/account-truth',
    );
    expect(
      guide.compareDocumentPosition(gates) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    for (const prioritySurface of [gates, guide]) {
      expect(
        prioritySurface.compareDocumentPosition(queue) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    }
    for (const inventedState of [
      '风控通过 · 无待办',
      'Risk Passed · Clear',
      '0 项阻断',
      '0 blocked',
      '人工确认 · 券商离线',
      'Manual only · Offline',
    ]) {
      expect(queue.textContent).not.toContain(inventedState);
    }
  },
);

test('localizes signal journal audit events without exposing dotted event keys', async () => {
  renderDecisionCockpit();

  await expandDecisionCandidates();

  expect(await screen.findByText('Signal journal')).toBeTruthy();
  expect(await screen.findByText('Journal: Risk signal recorded')).toBeTruthy();
  expect(await screen.findByText('Risk signal recorded')).toBeTruthy();
  expect(document.body.textContent).not.toContain('risk.signal.recorded');
});

test('links signal journal entries to single-instrument evidence surfaces with public source refs', async () => {
  renderDecisionCockpit({
    journalSourceRef:
      'paper_shadow_order:paper-shadow-preview:dual_ma:600519:buy:100:29.17',
  });

  await screen.findByText('Signal journal');
  const signalJournal = await screen.findByTestId('signal-journal-panel');

  expect(
    within(signalJournal).getByText('Simulation review order · 29.17'),
  ).toBeTruthy();
  expect(signalJournal.textContent).not.toContain('paper_shadow_order');
  expect(signalJournal.textContent).not.toContain('paper-shadow-preview');

  const backtestEvidenceHref = within(signalJournal)
    .getByRole('link', { name: 'Open Backtest evidence: 贵州茅台 600519' })
    .getAttribute('href');
  const backtestEvidenceUrl = new URL(
    String(backtestEvidenceHref),
    'http://localhost',
  );
  expect(backtestEvidenceUrl.pathname).toBe('/backtest');
  expect(backtestEvidenceUrl.searchParams.get('symbol')).toBe('600519');
  expect(backtestEvidenceUrl.searchParams.get('assetClass')).toBe('stock');
  expect(backtestEvidenceUrl.searchParams.get('strategy')).toBe('dual_ma');

  expect(
    within(signalJournal)
      .getByRole('link', { name: 'Open attribution review: 贵州茅台 600519' })
      .getAttribute('href'),
  ).toBe('/portfolio/600519#holding-strategy-attribution-boundary');
});

test('previews and records an evidence-bound decision outcome without authority controls', async () => {
  const { fetchMock } = renderDecisionCockpit({ locale: 'zh' });

  await screen.findByText('信号审计日志');
  fireEvent.click(screen.getByRole('button', { name: '复盘决策结果' }));

  const panel = await screen.findByTestId('decision-outcome-review-1');
  expect(within(panel).getByText('执行证据')).toBeTruthy();
  expect(
    (within(panel).getByLabelText('结果结论') as HTMLSelectElement).value,
  ).toBe('not_executed');
  expect(panel.textContent).toContain('只追加审计证据');
  expect(panel.textContent).not.toContain('提交券商订单');
  expect(panel.textContent).not.toContain('撤单');

  fireEvent.change(within(panel).getByLabelText('复核说明'), {
    target: { value: '没有创建订单，保留该信号供后续证据复盘。' },
  });
  fireEvent.click(within(panel).getByRole('button', { name: '确认记录复盘' }));

  expect(await within(panel).findByText(/复盘已记录/)).toBeTruthy();
  const previewCall = fetchMock.mock.calls.find(([input]) =>
    String(input).includes('/api/signals/journal/1/review/preview'),
  );
  expect(previewCall?.[1]).toEqual(expect.objectContaining({ method: 'POST' }));
  const reviewCall = fetchMock.mock.calls.find(([input]) =>
    String(input).endsWith('/api/signals/journal/1/review'),
  );
  expect(reviewCall).toBeTruthy();
  const payload = JSON.parse(String(reviewCall?.[1]?.body));
  expect(payload.expected_target_fingerprint).toBe('b'.repeat(64));
  expect(payload.outcome).toBe('not_executed');
  expect(payload.confirmation).toBe(
    'record_evidence_bound_decision_review_without_trade_or_capital_authority',
  );
});

test('captures the evidence-bound Decision Quality Score without authority controls', async () => {
  const { fetchMock } = renderDecisionCockpit({ locale: 'zh' });

  fireEvent.click(
    (await screen.findByTestId('decision-quality-disclosure')).querySelector(
      'summary',
    )!,
  );
  const panel = await screen.findByTestId('decision-quality-panel');
  expect(await within(panel).findByText('数据与账户事实完整')).toBeTruthy();
  expect(within(panel).getByText('决策质量证据')).toBeTruthy();
  expect(within(panel).getByText('确定性风控已检查')).toBeTruthy();
  expect(within(panel).getByText('具备基准对照证据')).toBeTruthy();
  expect(within(panel).getByText('决策已入日志')).toBeTruthy();
  expect(within(panel).getByText('后续可复盘')).toBeTruthy();
  expect(panel.textContent).toContain('100%');
  expect(panel.textContent).toContain('不会联系外部服务');

  fireEvent.click(
    within(panel).getByRole('button', { name: '固化今日质量证据' }),
  );

  await waitFor(() => {
    expect(
      (
        within(panel).getByRole('button', {
          name: '当前证据已固化',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
  });
  const captureCall = fetchMock.mock.calls.find(([input]) =>
    String(input).includes('/api/decision/quality/capture'),
  );
  expect(captureCall?.[1]).toEqual(expect.objectContaining({ method: 'POST' }));
  const payload = JSON.parse(String(captureCall?.[1]?.body ?? '{}'));
  expect(payload.captured_by).toBe('local-operator');
  expect(payload.expected_target_fingerprint).toBe('b'.repeat(64));
  expect(payload.confirmation).toBe(
    'capture_decision_quality_evidence_without_financial_or_trading_authority',
  );
  expect(
    within(panel).queryByRole('button', { name: /提交|撤单|恢复|扩容/ }),
  ).toBeNull();
});

test('prepares manual orders with public notes instead of internal action ids', async () => {
  const { fetchMock } = renderDecisionCockpit();

  fireEvent.click(
    await screen.findByRole('button', { name: 'Prepare manual order' }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/trading/actions/9/manual-order',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  const manualOrderCall = fetchMock.mock.calls.find(([input]) =>
    String(input).includes('/api/trading/actions/9/manual-order'),
  );
  expect(manualOrderCall).toBeTruthy();
  const request = manualOrderCall?.[1];
  const body = JSON.parse(String(request?.body ?? '{}')) as {
    note?: string;
  };
  expect(body.note).toBe('Prepared from Decision action queue.');
  expect(body.note).not.toContain('signal action');
  expect(body.note).not.toContain('9');
});

test('runs paper shadow simulation from the daily trading plan panel', async () => {
  const { fetchMock } = renderDecisionCockpit();

  const plan = await findDailyTradingPlanWith('Manual confirmation ready');
  fireEvent.click(
    within(plan).getByRole('button', { name: 'Run paper/shadow simulation' }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/operations/paper-shadow/run',
      expect.objectContaining({ method: 'POST' }),
    );
  });
});

test('renders failed paper shadow runs with a public recovery action', async () => {
  renderDecisionCockpit({
    operationsTodayResponse: {
      schema_version: 'karkinos.operations_today.v1',
      operations_date: '2026-06-12',
      generated_at: '2026-06-12T09:32:00+08:00',
      conclusion_status: 'blocked',
      primary_target: 'paper-shadow',
      health: {
        total: 8,
        pass: 5,
        degraded: 0,
        blocked: 1,
        manual_action_required: 1,
        skipped: 1,
      },
      subsystems: [],
      daily_plan: {
        candidate_pool_count: 1,
        manual_ready_count: 1,
        blocked_count: 0,
        order_intent_count: 1,
        conclusion_status: 'manual_confirmation_ready',
      },
      paper_shadow: {
        status: 'failed',
        run_id: 'shadow:2026-06-12:failed',
        input_fingerprint: 'failed',
        order_intent_count: 1,
        simulated_order_count: 1,
        simulated_fill_count: 0,
        divergence_reviewed_count: 1,
        divergence_status: 'failed',
        next_manual_review_step: 'inspect_failed_run',
        last_run_at: '2026-06-12T09:32:00+08:00',
        limitations: ['Paper/shadow simulation failed: fixture error'],
        orders: [
          {
            order_id: 'SHADOW-FAILED',
            symbol: '600519',
            status: 'failed',
            divergence_status: 'failed',
          },
        ],
      },
      limitations: [],
    },
  });

  const plan = await findDailyTradingPlanWith('Failed');

  expect(plan.textContent).toContain('Failed');
  expect(plan.textContent).toContain(
    'Inspect failed paper/shadow run before approval',
  );
  expect(plan.textContent).not.toContain('inspect_failed_run');
});

test('renders paper shadow review queue as public operator review items', async () => {
  renderDecisionCockpit({
    operationsTodayResponse: {
      schema_version: 'karkinos.operations_today.v1',
      operations_date: '2026-06-12',
      generated_at: '2026-06-12T09:32:00+08:00',
      conclusion_status: 'manual_action_required',
      primary_target: 'paper-shadow',
      health: {
        total: 8,
        pass: 5,
        degraded: 0,
        blocked: 0,
        manual_action_required: 2,
        skipped: 1,
      },
      subsystems: [
        {
          id: 'paper_shadow',
          status: 'manual_action_required',
          tone: 'warning',
          target: 'paper-shadow',
          last_run_at: '2026-06-12T09:32:00+08:00',
          next_action: 'resolve_shadow_divergence',
          limitations: [],
          detail_status: 'diverged',
        },
      ],
      daily_plan: {
        candidate_pool_count: 1,
        manual_ready_count: 1,
        blocked_count: 0,
        order_intent_count: 1,
        conclusion_status: 'manual_confirmation_ready',
      },
      paper_shadow: {
        status: 'diverged',
        run_id: 'shadow:2026-06-12:partial',
        input_fingerprint: 'partial',
        input_snapshot: {
          schema_version: 'karkinos.paper_shadow_run.input_snapshot.v1',
          plan_date: '2026-06-12',
          input_fingerprint: 'partial',
          source_decision: 'buy',
          order_intent_count: 1,
          does_not_submit_broker_order: true,
          does_not_mutate_production_ledger: true,
        },
        order_intent_count: 1,
        simulated_order_count: 1,
        simulated_fill_count: 1,
        divergence_reviewed_count: 0,
        divergence_status: 'diverged',
        next_manual_review_step: 'resolve_shadow_divergence',
        last_run_at: '2026-06-12T09:32:00+08:00',
        review_queue: [
          {
            review_id: 'shadow:2026-06-12:partial:ACTION-1',
            order_intent_ref: 'action:ACTION-1',
            order_id: 'SHADOW-PARTIAL',
            symbol: '600519',
            status: 'partially_filled',
            divergence_status: 'diverged',
            severity: 'warning',
            required_action: 'resolve_shadow_divergence',
            reason:
              'Paper/shadow order partially_filled; compare simulated execution with the original order intent before manual confirmation.',
            strategy_refs: ['strategy:dual_ma'],
            risk_refs: ['risk:risk-001'],
            signal_refs: ['signal:signal-001'],
            evidence_refs: [
              'action:ACTION-1',
              'strategy:dual_ma',
              'risk:risk-001',
              'signal:signal-001',
              'paper_order:SHADOW-PARTIAL',
              'paper_fill:SHADOW-PARTIAL-FILL-1',
            ],
            account_truth: {
              gate_status: 'pass',
              has_evidence: true,
              blocking_reasons: [],
            },
            risk_gate_status: 'passed',
            manual_confirmation_status: 'ready_for_manual_confirmation',
            submission_status: 'manual_confirmation_required',
            cash_status: 'sufficient',
            constraint_status_counts: { pass: 2 },
            cost_evidence: {
              estimated_gross_amount: '74070',
              estimated_total_fee: '12.30',
              simulated_fee_tax_cost: '12.45',
              simulated_slippage_cost: '30.00',
              fee_rule_id: 'stock_a_commission_v1',
            },
            market_context: {
              price_basis: 'estimated_price',
              expected_price: '123.45',
              simulated_fill_prices: ['123.50'],
            },
            oms_status_path: [
              'staged',
              'submitted',
              'accepted',
              'partially_filled',
            ],
            oms_transition_refs: [
              'oms_transition:SHADOW-PARTIAL:1:staged',
              'oms_transition:SHADOW-PARTIAL:2:submitted',
              'oms_transition:SHADOW-PARTIAL:3:accepted',
              'oms_transition:SHADOW-PARTIAL:4:partially_filled',
            ],
            oms_transitions: [
              {
                sequence: 1,
                from_status: null,
                to_status: 'staged',
                source: 'paper_shadow_daily',
                reason: '',
                filled_quantity: '0',
                does_not_submit_broker_order: true,
                does_not_mutate_production_ledger: true,
              },
              {
                sequence: 2,
                from_status: 'staged',
                to_status: 'submitted',
                source: 'paper_shadow_daily',
                reason: '',
                filled_quantity: '0',
                does_not_submit_broker_order: true,
                does_not_mutate_production_ledger: true,
              },
              {
                sequence: 3,
                from_status: 'submitted',
                to_status: 'accepted',
                source: 'paper_shadow_daily',
                reason: '',
                filled_quantity: '0',
                does_not_submit_broker_order: true,
                does_not_mutate_production_ledger: true,
              },
              {
                sequence: 4,
                from_status: 'accepted',
                to_status: 'partially_filled',
                source: 'paper_shadow_daily',
                reason: '',
                filled_quantity: '40',
                does_not_submit_broker_order: true,
                does_not_mutate_production_ledger: true,
              },
            ],
            does_not_submit_broker_order: true,
            does_not_mutate_production_ledger: true,
          },
        ],
        orders: [
          {
            order_id: 'SHADOW-PARTIAL',
            symbol: '600519',
            status: 'partially_filled',
            divergence_status: 'diverged',
          },
        ],
      },
      limitations: [],
    },
  });

  const plan = await findDailyTradingPlanWith('Review queue');

  expect(plan.textContent).toContain('Review queue');
  expect(plan.textContent).toContain(
    '600519 · Resolve simulation divergence before approval',
  );
  expect(plan.textContent).toContain('Risk Passed · Manual Ready');
  expect(plan.textContent).toContain('Account truth Pass · Cash Sufficient');
  expect(plan.textContent).toContain('Constraints Pass: 2');
  expect(plan.textContent).toContain('Projected fee ¥12.30');
  expect(plan.textContent).toContain('Sim fee/tax ¥12.45');
  expect(plan.textContent).toContain('Sim slippage ¥30.00');
  expect(plan.textContent).toContain('Expected ¥123.45 · Fill ¥123.50');
  expect(plan.textContent).toContain(
    'OMS path: Staged > Submitted > Accepted > Partially Filled',
  );
  expect(plan.textContent).toContain(
    'OMS transition: SHADOW-PARTIAL #4 Partially Filled',
  );
  expect(plan.textContent).toContain('Strategy · dual_ma');
  expect(plan.textContent).toContain('Risk check · risk-001');
  expect(plan.textContent).toContain('Signal evidence · signal-001');
  expect(plan.textContent).toContain(
    'Simulation review order · SHADOW-PARTIAL',
  );
  expect(plan.textContent).toContain(
    'Simulation review fill · SHADOW-PARTIAL-FILL-1',
  );
  expect(plan.textContent).toContain('No broker submission');
  expect(plan.textContent).toContain('No production ledger mutation');
  expect(plan.textContent).toContain(
    'Input snapshot: 1 order intent · Source Buy · Fingerprint partial',
  );
  expect(plan.textContent).toContain(
    'Snapshot safety: No broker submission · No production ledger mutation',
  );
  expect(plan.textContent).not.toContain('resolve_shadow_divergence');
  expect(plan.textContent).not.toContain('partially_filled');
  expect(plan.textContent).not.toContain('oms_transition:');
  expect(plan.textContent).not.toContain(
    'karkinos.paper_shadow_run.input_snapshot.v1',
  );
  expect(plan.textContent).not.toContain('Submit broker order');
});

test('renders terminal paper shadow review reasons without raw reason codes', async () => {
  renderDecisionCockpit({
    operationsTodayResponse: {
      schema_version: 'karkinos.operations_today.v1',
      operations_date: '2026-06-12',
      generated_at: '2026-06-12T09:32:00+08:00',
      conclusion_status: 'manual_action_required',
      primary_target: 'paper-shadow',
      health: {
        total: 8,
        pass: 5,
        degraded: 0,
        blocked: 0,
        manual_action_required: 2,
        skipped: 1,
      },
      subsystems: [
        {
          id: 'paper_shadow',
          status: 'manual_action_required',
          tone: 'warning',
          target: 'paper-shadow',
          last_run_at: '2026-06-12T09:32:00+08:00',
          next_action: 'resolve_shadow_divergence',
          limitations: [],
          detail_status: 'review_required',
        },
      ],
      daily_plan: {
        candidate_pool_count: 1,
        manual_ready_count: 1,
        blocked_count: 0,
        order_intent_count: 1,
        conclusion_status: 'manual_confirmation_ready',
      },
      paper_shadow: {
        status: 'review_required',
        run_id: 'shadow:2026-06-12:cancelled',
        input_fingerprint: 'cancelled',
        order_intent_count: 1,
        simulated_order_count: 1,
        simulated_fill_count: 0,
        divergence_reviewed_count: 0,
        divergence_status: 'review_required',
        next_manual_review_step: 'resolve_shadow_divergence',
        last_run_at: '2026-06-12T09:32:00+08:00',
        review_queue: [
          {
            review_id: 'shadow:2026-06-12:cancelled:ACTION-1',
            order_intent_ref: 'action:ACTION-1',
            order_id: 'SHADOW-CANCELLED',
            symbol: '600519',
            status: 'cancelled',
            divergence_status: 'review_required',
            severity: 'warning',
            required_action: 'resolve_shadow_divergence',
            reason:
              'Paper/shadow order cancelled; review terminal simulation reason before manual confirmation.',
            terminal_status: 'cancelled',
            terminal_reason: 'operator_cancelled',
            terminal_oms_transition_ref:
              'oms_transition:SHADOW-CANCELLED:4:cancelled',
            oms_status_path: ['staged', 'submitted', 'accepted', 'cancelled'],
            oms_transition_refs: [
              'oms_transition:SHADOW-CANCELLED:1:staged',
              'oms_transition:SHADOW-CANCELLED:2:submitted',
              'oms_transition:SHADOW-CANCELLED:3:accepted',
              'oms_transition:SHADOW-CANCELLED:4:cancelled',
            ],
            oms_transitions: [
              {
                sequence: 4,
                from_status: 'accepted',
                to_status: 'cancelled',
                source: 'paper_shadow_daily',
                reason: 'operator_cancelled',
                filled_quantity: '0',
                does_not_submit_broker_order: true,
                does_not_mutate_production_ledger: true,
              },
            ],
            does_not_submit_broker_order: true,
            does_not_mutate_production_ledger: true,
          },
        ],
        orders: [
          {
            order_id: 'SHADOW-CANCELLED',
            symbol: '600519',
            status: 'cancelled',
            divergence_status: 'review_required',
          },
        ],
      },
      limitations: [],
    },
  });

  const plan = await findDailyTradingPlanWith('Terminal outcome: Cancelled');

  expect(plan.textContent).toContain(
    'Terminal outcome: Cancelled · Operator cancelled simulation before fill · OMS transition · SHADOW-CANCELLED #4 Cancelled',
  );
  expect(plan.textContent).not.toContain('operator_cancelled');
  expect(plan.textContent).not.toContain('terminal_reason');
  expect(plan.textContent).not.toContain('Submit broker order');
});

test('renders paper shadow manual handoff gate as public operator evidence', async () => {
  renderDecisionCockpit({
    operationsTodayResponse: {
      schema_version: 'karkinos.operations_today.v1',
      operations_date: '2026-06-12',
      generated_at: '2026-06-12T09:32:00+08:00',
      conclusion_status: 'manual_action_required',
      primary_target: 'paper-shadow',
      health: {
        total: 8,
        pass: 5,
        degraded: 0,
        blocked: 0,
        manual_action_required: 2,
        skipped: 1,
      },
      subsystems: [
        {
          id: 'paper_shadow',
          status: 'manual_action_required',
          tone: 'warning',
          target: 'paper-shadow',
          last_run_at: '2026-06-12T09:32:00+08:00',
          next_action: 'resolve_shadow_divergence',
          limitations: [],
          detail_status: 'diverged',
        },
      ],
      daily_plan: {
        candidate_pool_count: 1,
        manual_ready_count: 1,
        blocked_count: 0,
        order_intent_count: 1,
        conclusion_status: 'manual_confirmation_ready',
      },
      paper_shadow: {
        status: 'diverged',
        run_id: 'shadow:2026-06-12:partial',
        input_fingerprint: 'partial',
        order_intent_count: 1,
        simulated_order_count: 1,
        simulated_fill_count: 1,
        divergence_reviewed_count: 0,
        divergence_status: 'diverged',
        next_manual_review_step: 'resolve_shadow_divergence',
        last_run_at: '2026-06-12T09:32:00+08:00',
        manual_handoff: {
          ready: false,
          status: 'blocked_by_unresolved_divergence',
          blockers: ['unresolved_paper_shadow_divergence'],
          required_actions: ['resolve_shadow_divergence'],
          review_queue_count: 1,
          highest_severity: 'warning',
          review_status: null,
          reviewed_at: null,
          reviewer: null,
          does_not_submit_broker_order: true,
          does_not_mutate_production_ledger: true,
        },
        review_queue: [],
        orders: [
          {
            order_id: 'SHADOW-PARTIAL',
            symbol: '600519',
            status: 'partially_filled',
            divergence_status: 'diverged',
          },
        ],
      },
      limitations: [],
    },
  });

  const plan = await findDailyTradingPlanWith(
    'Manual handoff: Blocked by unresolved simulation divergence',
  );

  expect(plan.textContent).toContain(
    'Manual handoff: Blocked by unresolved simulation divergence',
  );
  expect(plan.textContent).toContain(
    'Next: Resolve simulation divergence before approval',
  );
  expect(plan.textContent).toContain('Review queue: 1 item');
  expect(plan.textContent).toContain('No broker submission');
  expect(plan.textContent).toContain('No production ledger mutation');
  expect(plan.textContent).not.toContain('blocked_by_unresolved_divergence');
  expect(plan.textContent).not.toContain('unresolved_paper_shadow_divergence');
  expect(plan.textContent).not.toContain('resolve_shadow_divergence');
  expect(plan.textContent).not.toContain('Submit broker order');
});

test('renders running paper shadow runs as a wait state', async () => {
  renderDecisionCockpit({
    operationsTodayResponse: {
      schema_version: 'karkinos.operations_today.v1',
      operations_date: '2026-06-12',
      generated_at: '2026-06-12T09:32:00+08:00',
      conclusion_status: 'degraded',
      primary_target: 'paper-shadow',
      health: {
        total: 8,
        pass: 5,
        degraded: 1,
        blocked: 0,
        manual_action_required: 1,
        skipped: 1,
      },
      subsystems: [
        {
          id: 'paper_shadow',
          status: 'degraded',
          tone: 'warning',
          target: 'paper-shadow',
          last_run_at: '2026-06-12T09:32:00+08:00',
          next_action: 'wait_for_paper_shadow_run',
          limitations: [],
          detail_status: 'running',
        },
      ],
      daily_plan: {
        candidate_pool_count: 1,
        manual_ready_count: 1,
        blocked_count: 0,
        order_intent_count: 1,
        conclusion_status: 'manual_confirmation_ready',
      },
      paper_shadow: {
        status: 'running',
        run_id: 'shadow:2026-06-12:running',
        input_fingerprint: 'running',
        order_intent_count: 1,
        simulated_order_count: 1,
        simulated_fill_count: 0,
        divergence_reviewed_count: 0,
        divergence_status: 'running',
        next_manual_review_step: 'wait_for_paper_shadow_run',
        last_run_at: '2026-06-12T09:32:00+08:00',
        orders: [
          {
            order_id: 'SHADOW-RUNNING',
            symbol: '600519',
            status: 'submitted',
            divergence_status: 'running',
          },
        ],
      },
      limitations: [],
    },
  });

  const plan = await findDailyTradingPlanWith('Running');

  expect(plan.textContent).toContain('Running');
  expect(plan.textContent).toContain(
    'Paper/shadow simulation is running; wait for completion',
  );
  expect(plan.textContent).not.toContain('wait_for_paper_shadow_run');
  expect(plan.textContent).not.toContain(
    'Review paper/shadow divergence evidence',
  );
});

test('renders accepted paper shadow divergence review as manual confirmation handoff', async () => {
  renderDecisionCockpit({
    operationsTodayResponse: {
      schema_version: 'karkinos.operations_today.v1',
      operations_date: '2026-06-12',
      generated_at: '2026-06-12T09:32:00+08:00',
      conclusion_status: 'manual_action_required',
      primary_target: 'trading',
      health: {
        total: 8,
        pass: 6,
        degraded: 0,
        blocked: 0,
        manual_action_required: 1,
        skipped: 1,
      },
      subsystems: [
        {
          id: 'paper_shadow',
          status: 'pass',
          tone: 'success',
          target: 'paper-shadow',
          last_run_at: '2026-06-12T10:10:00+08:00',
          next_action: 'review_manual_confirmation',
          limitations: [],
          detail_status: 'accepted_for_manual_confirmation',
        },
      ],
      daily_plan: {
        candidate_pool_count: 1,
        manual_ready_count: 1,
        blocked_count: 0,
        order_intent_count: 1,
        conclusion_status: 'manual_confirmation_ready',
      },
      paper_shadow: {
        status: 'diverged',
        effective_status: 'accepted_for_manual_confirmation',
        run_id: 'shadow:2026-06-12:accepted',
        input_fingerprint: 'accepted',
        order_intent_count: 1,
        simulated_order_count: 1,
        simulated_fill_count: 0,
        divergence_reviewed_count: 1,
        divergence_status: 'diverged',
        review_status: 'accepted_for_manual_confirmation',
        reviewed_at: '2026-06-12T10:10:00+08:00',
        reviewer: 'local-operator',
        next_manual_review_step: 'review_manual_confirmation',
        orders: [
          {
            order_id: 'SHADOW-ACCEPTED',
            symbol: '600519',
            status: 'partially_filled',
            divergence_status: 'diverged',
          },
        ],
      },
      limitations: [],
    },
  });

  const plan = await findDailyTradingPlanWith(
    'Accepted for manual confirmation',
  );

  expect(plan.textContent).toContain('Accepted for manual confirmation');
  expect(plan.textContent).toContain(
    'Simulation reviewed; continue with manual confirmation',
  );
  expect(plan.textContent).not.toContain('resolve_shadow_divergence');
  expect(plan.textContent).not.toContain('Submit broker order');
});

test('summarizes controlled automation cockpit status in the decision page', async () => {
  renderDecisionCockpit();
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Automation to-do');
  expect(automation.textContent).toContain(
    'Manual confirmation remains default',
  );
  expect(automation.textContent).toContain('Broker submission off');
  expect(automation.textContent).toContain('1 open alert');
  expect(automation.textContent).toContain('2 reconciliation reviews');
  expect(automation.textContent).toContain('0 per-order reviews');
  expect(automation.textContent).toContain(
    'No current candidate · default off',
  );
  expect(automation.textContent).toContain('Next: import broker evidence');
  expect(automation.textContent).toContain('paper/shadow only');
  expect(automation.textContent).toContain('Production operating trial');
  expect(automation.textContent).toContain('7/20');
  expect(automation.textContent).toContain('18/50');
  expect(automation.textContent).toContain(
    'Current real execution closure (plan–paper–actual)',
  );
  expect(automation.textContent).toContain(
    'Closure coverage 3/3 · reconciled actual 2 · terminal no-fill 1 · pass',
  );
  expect(automation.textContent).toContain(
    'Real fills and terminal no-fills are closure evidence only; they do not count toward the 50 simulated orders and are not attributed to this trial strategy.',
  );
  expect(automation.textContent).toContain(
    'Background schedule: due · 09:35–09:45 Asia/Shanghai',
  );
  expect(automation.textContent).toContain(
    'Current verified window: 2026-06-13 · 09:35–09:45 Asia/Shanghai · preparation only; no retry or backfill',
  );
  expect(automation.textContent).toContain(
    'Background monitor: enabled and running · task liveness only; financial readiness is not claimed',
  );
  expect(automation.textContent).toContain(
    'Daily candidate financial preflight',
  );
  expect(automation.textContent).toContain('Simulation attempt ready');
  expect(automation.textContent).toContain('Account Truth');
  expect(automation.textContent).toContain('Reviewed fees');
  expect(automation.textContent).toContain('no manual ticket created');
  expect(automation.textContent).toContain('2026-06-03 · superseded 0');
  expect(automation.textContent).toContain(
    'Latest production outcome: manual order ticket candidate (2)',
  );
  expect(automation.textContent).toContain(
    'It does not establish future profit',
  );
  expect(automation.textContent).not.toContain('execution_reconciliation_gap');
});

test('shows the deterministic financial preflight preparation step without authority', async () => {
  renderDecisionCockpit();
  await openAutomationDisclosure();

  const checklist = await screen.findByTestId(
    'daily-candidate-operator-checklist',
  );

  expect(checklist.textContent).toContain('Preparation order');
  expect(checklist.textContent).toContain(
    'Await one claimed, fail-closed background attempt',
  );
  expect(checklist.textContent).toContain('canonical workflow only');
  expect(checklist.textContent).toContain('Required evidence');
  expect(checklist.textContent).toContain(
    'Persisted current facts for every preflight gate',
  );
  expect(checklist.textContent).toContain('Done when');
  expect(checklist.textContent).toContain(
    'Start only one canonical risk and paper/shadow attempt',
  );
  expect(checklist.textContent).toContain(
    'raw XLS rows and private account identifiers are not required',
  );
  expect(
    within(checklist)
      .getByRole('link', { name: 'Open review surface' })
      .getAttribute('href'),
  ).toBe('/decision');
  expect(checklist.textContent).not.toContain('Submit broker order');
  expect(checklist.textContent).not.toContain('capital authority');
});

test('records a daily candidate trial conclusion without authority', async () => {
  const { fetchMock } = renderDecisionCockpit();
  await openAutomationDisclosure();
  const trial = await screen.findByTestId('daily-candidate-trial');
  const decision = within(trial).getByLabelText('Review decision');
  const goOption = within(decision).getByRole('option', {
    name: 'GO: bounded manual trial',
  });
  expect(goOption.hasAttribute('disabled')).toBe(true);

  fireEvent.change(within(trial).getByLabelText('Reviewer'), {
    target: { value: 'owner' },
  });
  fireEvent.change(within(trial).getByLabelText('Review note'), {
    target: { value: 'Continue collecting evidence.' },
  });
  fireEvent.click(
    within(trial).getByRole('button', { name: 'Record human conclusion' }),
  );

  await waitFor(() => {
    expect(
      fetchMock.mock.calls.some(([input, init]) => {
        const url =
          typeof input === 'string'
            ? input
            : input instanceof Request
              ? input.url
              : input.toString();
        return (
          url.includes('/api/automation/daily-candidate/trial/reviews') &&
          init?.method === 'POST'
        );
      }),
    ).toBe(true);
  });
  const reviewCall = fetchMock.mock.calls.find(([input, init]) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof Request
          ? input.url
          : input.toString();
    return (
      url.includes('/api/automation/daily-candidate/trial/reviews') &&
      init?.method === 'POST'
    );
  });
  const payload = JSON.parse(String(reviewCall?.[1]?.body ?? '{}'));
  expect(payload).toMatchObject({
    expected_trial_fingerprint: 'a'.repeat(64),
    decision: 'continue_paper_shadow',
    reviewed_by: 'owner',
    note: 'Continue collecting evidence.',
    confirmation:
      'record_daily_candidate_trial_review_without_trade_or_capital_authority',
  });
});

test('runs the canonical daily candidate without caller trade facts', async () => {
  const { fetchMock } = renderDecisionCockpit();
  await openAutomationDisclosure();
  const trial = await screen.findByTestId('daily-candidate-trial');

  fireEvent.click(
    within(trial).getByRole('button', {
      name: 'Run current daily candidate',
    }),
  );

  const result = await screen.findByTestId('daily-candidate-run-result');
  expect(result.textContent).toContain('NO-ACTION · market_data_not_trusted');
  expect(result.textContent).toContain('no broker order submitted');
  expect(result.textContent).toContain('prior execution closure: blocked');
  const runCall = fetchMock.mock.calls.find(([input]) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof Request
          ? input.url
          : input.toString();
    return url.includes('/api/automation/run/daily-candidate');
  });
  expect(JSON.parse(String(runCall?.[1]?.body ?? '{}'))).toEqual({});
  expect(screen.queryByTestId('manual-order-ticket-candidates')).toBeNull();
});

test('renders a read-only manual ticket candidate without execution authority', async () => {
  renderDecisionCockpit({
    dailyCandidateRunResponse: {
      schema_version: 'karkinos.daily_decision_evidence_automation.v3',
      input_identity_schema_version:
        'karkinos.daily_candidate_input_identity.v2',
      status: 'paper_shadow_completed',
      run_id: 'daily-candidate:2026-06-12:ticket',
      plan_date: '2026-06-12',
      input_fingerprint: 'b'.repeat(64),
      production_record_fingerprint: 'c'.repeat(64),
      decision_outcome: 'manual_order_ticket_candidate',
      manual_ticket_candidate_count: 1,
      manual_order_ticket_candidates: [
        {
          schema_version: 'karkinos.manual_order_ticket_candidate.v2',
          plan_date: '2026-06-12',
          intent_id: 'ACTION-9-BATCH-RISK',
          action_id: 9,
          symbol: '600519',
          side: 'buy',
          asset_class: 'stock',
          order_type: 'limit',
          quantity: 100,
          limit_price: 123.45,
          estimated_gross_amount: 12345,
          estimated_total_fee: 5,
          estimated_net_cash_impact: -12350,
          fee_rule_id: 'reviewed-account-fees:v1',
          market_quote: {
            price: 123.45,
            timestamp: '2026-06-12T09:34:00+08:00',
            source: 'fixture',
            age_seconds_at_decision: 60,
            max_age_seconds: 300,
          },
          paper_shadow: {
            run_id: 'shadow:2026-06-12',
            input_fingerprint: 'e'.repeat(64),
            status: 'within_expectations',
            divergence_status: 'within_expectations',
          },
          strategy_gate_binding: {
            schema_version: 'karkinos.daily_candidate_strategy_gate_binding.v2',
            action_id: 9,
            strategy_ref: 'strategy:ai_formula_shadow:fixture',
            strategy_advancement_ref: `strategy_advancement:${'a'.repeat(64)}`,
            reviewed_fee_schedule_ref: `reviewed_fee_schedule:${'b'.repeat(64)}`,
            comparison_fingerprint: 'c'.repeat(64),
            human_approval_id: 'approval-fixture',
            dataset_replay_fingerprint: 'd'.repeat(64),
            baseline_snapshot_id: 'dataset-fixture',
            candidate_snapshot_id: 'dataset-fixture',
            daily_strategy_artifact_binding: {
              schema_version: 'karkinos.ai.daily_strategy_promotion_binding.v2',
              run_id: 'research-run-fixture',
              market_date: '2026-06-11',
              winner_candidate_id: 'fixture',
              selection_id: 'selection-fixture',
              selection_fingerprint: '1'.repeat(64),
              backup_id: 'backup-fixture',
              backup_artifact_fingerprint: '2'.repeat(64),
              operating_constraints: strategyOperatingConstraintsFixture,
              contains_private_account_identifiers: false,
              contains_broker_export_rows: false,
              does_not_change_capital_authority: true,
              authority_effect: 'research_only',
            },
            strategy_operating_constraints: strategyOperatingConstraintsFixture,
            persisted_facts_only: true,
            provider_contact_performed: false,
            paper_shadow_evaluation_only: true,
            authorizes_execution: false,
            changes_capital_authority: false,
          },
          strategy_operating_constraints: strategyOperatingConstraintsFixture,
          account_truth_binding: {
            schema_version: 'karkinos.daily_candidate_account_truth_binding.v2',
            account_truth_ref: 'account_truth:AT-001',
            source_fingerprint: 'c'.repeat(64),
            captured_at: '2026-06-12T09:30:00+08:00',
            age_seconds_at_decision: 300,
            max_age_seconds: 86400,
            valuation_snapshot_id: 'valuation-001',
            ledger_cutoff_id: 7,
            reconciliation_status: 'pass',
            ledger_coverage_status: 'covered',
            replay_evidence: {
              schema_version: 'karkinos.account_truth.replay_evidence.v1',
              status: 'pass',
              account_truth_ref: 'account_truth:AT-001',
              source_fingerprint: 'c'.repeat(64),
              import_file_fingerprint: 'd'.repeat(64),
              import_events_fingerprint: 'e'.repeat(64),
              manual_reviews_fingerprint: 'f'.repeat(64),
              import_event_count: 2,
              import_validation_status: 'pass',
              valuation_snapshot_id: 'valuation-001',
              valuation_policy: 'fixture-policy',
              valuation_status: 'complete',
              valuation_quotes_fingerprint: '1'.repeat(64),
              valuation_metadata_fingerprint: '2'.repeat(64),
              ledger_cutoff_id: 7,
              ledger_fingerprint: '3'.repeat(64),
              blockers: [],
              evidence_fingerprint: '4'.repeat(64),
              contains_broker_export_rows: false,
              contains_private_account_identifiers: false,
              persisted_facts_only: true,
              provider_contact_performed: false,
              authorizes_execution: false,
              changes_capital_authority: false,
            },
            persisted_facts_only: true,
            provider_contact_performed: false,
            authorizes_execution: false,
            changes_capital_authority: false,
          },
          prior_execution_closure_fingerprint: 'd'.repeat(64),
          evidence_refs: [],
          invalidation_conditions: [
            'risk_strategy_fee_or_paper_shadow_binding_changes',
          ],
          ticket_candidate_fingerprint: 'f'.repeat(64),
          manual_confirmation_required: true,
          creates_oms_order: false,
          authorizes_execution: false,
          broker_submission_enabled: false,
          does_not_change_capital_authority: true,
        },
      ],
      no_action_reasons: [],
      production_gate: {
        schema_version: 'karkinos.daily_candidate_production_gate.v1',
        status: 'pass',
        blockers: [],
        broker_submission_enabled: false,
        authorizes_execution: false,
        changes_capital_authority: false,
      },
      execution_closure: {
        schema_version: 'karkinos.daily_candidate_execution_closure.v1',
        status: 'not_required',
        production_order_count: 0,
        clear_order_count: 0,
        blockers: [],
        evidence_fingerprint: 'd'.repeat(64),
        authorizes_execution: false,
        does_not_submit_broker_order: true,
        does_not_mutate_production_ledger: true,
        does_not_change_capital_authority: true,
      },
      profitability_claim: 'not_established_by_daily_run',
      manual_confirmation_required: true,
      broker_submission_enabled: false,
      does_not_submit_broker_order: true,
      does_not_mutate_production_ledger: true,
    },
  });
  await openAutomationDisclosure();
  const trial = await screen.findByTestId('daily-candidate-trial');

  fireEvent.click(
    within(trial).getByRole('button', {
      name: 'Run current daily candidate',
    }),
  );

  const tickets = await screen.findByTestId('manual-order-ticket-candidates');
  expect(tickets.textContent).toContain(
    'Read-only manual ticket · 600519 · BUY · 100 @ ¥123.45',
  );
  expect(tickets.textContent).toContain('Estimated fees ¥5');
  expect(tickets.textContent).toContain(
    'Account Truth · Age at decision 300/86400s · Ledger cutoff 7',
  );
  expect(tickets.textContent).toContain(
    'Frozen strategy thesis and failure conditions',
  );
  expect(tickets.textContent).toContain(
    'Failure conditions: OOS excess return turns non-positive.',
  );
  expect(tickets.textContent).toContain(
    'Anti-lookahead assumptions: Signals use closed persisted bars only.',
  );
  expect(tickets.textContent).toContain(
    'no OMS order, broker submission, or capital expansion is authorized',
  );
});

test('reloads a persisted manual ticket candidate from the latest daily run', async () => {
  renderDecisionCockpit({
    persistedManualTicketCandidates: [
      {
        ticket_candidate_fingerprint: 'f'.repeat(64),
        symbol: '600519',
        side: 'buy',
        quantity: 100,
        limit_price: 123.45,
        estimated_total_fee: 5,
        market_quote: {
          timestamp: '2026-06-12T09:34:00+08:00',
          age_seconds_at_decision: 60,
          max_age_seconds: 300,
        },
        strategy_gate_binding: {
          candidate_snapshot_id: 'dataset-fixture',
          strategy_advancement_ref: `strategy_advancement:${'a'.repeat(64)}`,
        },
        strategy_operating_constraints: strategyOperatingConstraintsFixture,
        account_truth_binding: {
          age_seconds_at_decision: 300,
          max_age_seconds: 86400,
          ledger_cutoff_id: 7,
          valuation_snapshot_id: 'valuation-001',
        },
      },
    ],
  });
  await openAutomationDisclosure();

  const tickets = await screen.findByTestId(
    'persisted-manual-order-ticket-candidates',
  );
  expect(tickets.textContent).toContain(
    'Read-only manual ticket · 600519 · BUY · 100 @ ¥123.45',
  );
  expect(tickets.textContent).toContain('Account Truth');
  expect(tickets.textContent).toContain(
    'no OMS order, broker submission, or capital expansion is authorized',
  );
});

test('fails closed when a legacy ticket lacks strategy failure conditions', async () => {
  renderDecisionCockpit({
    dailyCandidateRunResponse: {
      decision_outcome: 'manual_order_ticket_candidate',
      manual_ticket_candidate_count: 1,
      manual_order_ticket_candidates: [
        {
          ticket_candidate_fingerprint: 'legacy-ticket',
          symbol: '600519',
          side: 'buy',
          quantity: 100,
          limit_price: 123.45,
          estimated_total_fee: 5,
          market_quote: {
            timestamp: '2026-06-12T09:34:00+08:00',
            age_seconds_at_decision: 60,
            max_age_seconds: 300,
          },
          strategy_gate_binding: {
            candidate_snapshot_id: 'legacy-dataset',
            strategy_advancement_ref: `strategy_advancement:${'a'.repeat(64)}`,
          },
          account_truth_binding: {
            age_seconds_at_decision: 300,
            max_age_seconds: 86400,
            ledger_cutoff_id: 7,
            valuation_snapshot_id: 'valuation-001',
          },
        },
      ],
      no_action_reasons: [],
      execution_closure: { status: 'not_required' },
    },
  });
  await openAutomationDisclosure();
  const trial = await screen.findByTestId('daily-candidate-trial');

  fireEvent.click(
    within(trial).getByRole('button', {
      name: 'Run current daily candidate',
    }),
  );

  const missing = await screen.findByTestId(
    'strategy-operating-constraints-missing',
  );
  expect(missing.textContent).toContain(
    'NO-ACTION: this legacy or incomplete ticket lacks reviewed strategy failure conditions and is not eligible for manual execution.',
  );
});

test('hands off exact current per-order evidence to Trading without broker actions', async () => {
  const currentPerOrderReviews = {
    schema_version: 'karkinos.automation_current_per_order_reviews.v1',
    source_schema_version:
      'karkinos.current_per_order_confirmation_candidates.v1',
    status: 'review_ready',
    candidate_count: 2,
    review_ready_count: 1,
    blocked_review_count: 1,
    source_truncated: false,
    next_operator_action: 'open_trading_current_per_order_review',
    primary_candidate: {
      order_id: 'OMS-CURRENT-READY-1',
      symbol: '510300.SH',
      side: 'buy',
      quantity: '100',
      review_status: 'review_ready_non_submitting',
      review_ready: true,
      review_blockers: [],
      evidence_resolution_status: 'resolved',
      confirmation_status: 'missing',
      authorizes_execution: false,
    },
    candidates: [
      {
        order_id: 'OMS-CURRENT-READY-1',
        symbol: '510300.SH',
        side: 'buy',
        quantity: '100',
        review_status: 'review_ready_non_submitting',
        review_ready: true,
        review_blockers: [],
        evidence_resolution_status: 'resolved',
        confirmation_status: 'missing',
        authorizes_execution: false,
      },
      {
        order_id: 'OMS-CURRENT-BLOCKED-1',
        symbol: '600519.SH',
        side: 'sell',
        quantity: '10',
        review_status: 'blocked_review',
        review_ready: false,
        review_blockers: ['current_capital_evaluation_not_found'],
        evidence_resolution_status: 'missing',
        confirmation_status: 'missing',
        authorizes_execution: false,
      },
    ],
    source_blockers: [],
    reads_persisted_facts_only: true,
    provider_contact_performed: false,
    runtime_connector_query_performed: false,
    does_not_mutate_oms: true,
    does_not_mutate_production_ledger: true,
    does_not_mutate_risk: true,
    does_not_mutate_kill_switch: true,
    does_not_change_capital_authority: true,
    broker_submission_enabled: false,
    broker_cancel_enabled: false,
    authorizes_execution: false,
  };
  renderDecisionCockpit({
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
      },
      gateways: [],
      open_alert_count: 1,
      open_alerts: [
        {
          id: 41,
          alert_type: 'per_order_evidence_review',
          severity: 'warning',
          status: 'open',
          title: 'Current per-order evidence requires review',
          detail: 'OMS-CURRENT-BLOCKED-1 is blocked.',
          created_at: '2026-07-17T16:30:00+08:00',
          payload: {
            suggested_action: 'resolve_current_per_order_evidence_blockers',
            requires_manual_review: true,
            does_not_submit_broker_order: true,
            does_not_mutate_production_ledger: true,
          },
        },
      ],
      recent_runs: [],
      promotion_states: [],
      execution_reconciliation_open_items: [],
      current_per_order_reviews: currentPerOrderReviews,
      limitations: [],
    },
  });
  await openAutomationDisclosure();

  const handoff = await screen.findByTestId('current-per-order-review-handoff');
  expect(handoff.textContent).toContain('Exact review ready');
  expect(handoff.textContent).toContain('510300.SH · Buy 100');
  expect(handoff.textContent).toContain('OMS-CURRENT-READY-1');
  expect(handoff.textContent).toContain('2');
  expect(handoff.textContent).toContain(
    'Persisted facts · no provider contact',
  );
  expect(
    within(handoff)
      .getByRole('link', {
        name: 'Open non-submitting per-order review',
      })
      .getAttribute('href'),
  ).toBe('/trading');
  expect(handoff.textContent).not.toContain('Submit broker order');
  expect(handoff.textContent).not.toContain('Cancel broker order');
  expect(within(handoff).queryByRole('button')).toBeNull();
  expect(
    screen.getByTestId('decision-automation-cockpit').textContent,
  ).toContain('Next: resolve current per-order evidence blockers');
});

test('blocks the Trading handoff when the current per-order source drifts', async () => {
  renderDecisionCockpit({
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
      },
      gateways: [],
      open_alert_count: 1,
      open_alerts: [
        {
          id: 42,
          alert_type: 'per_order_evidence_review',
          severity: 'warning',
          status: 'open',
          title: 'Current per-order review source is blocked',
          detail: 'The persisted source contract cannot be trusted.',
          created_at: '2026-07-17T16:31:00+08:00',
          payload: {
            suggested_action: 'review_current_per_order_source_blockers',
            requires_manual_review: true,
            does_not_submit_broker_order: true,
            does_not_mutate_production_ledger: true,
          },
        },
      ],
      recent_runs: [],
      promotion_states: [],
      execution_reconciliation_open_items: [],
      current_per_order_reviews: {
        schema_version: 'karkinos.automation_current_per_order_reviews.v1',
        source_schema_version:
          'karkinos.current_per_order_confirmation_candidates.v0',
        status: 'blocked_source',
        candidate_count: 1,
        review_ready_count: 1,
        blocked_review_count: 0,
        source_truncated: false,
        next_operator_action: 'review_current_per_order_source_blockers',
        primary_candidate: null,
        candidates: [
          {
            order_id: 'OMS-UNTRUSTED-1',
            symbol: '510300.SH',
            side: 'buy',
            quantity: '100',
            review_status: 'review_ready_non_submitting',
            review_ready: true,
            review_blockers: [],
            authorizes_execution: false,
          },
        ],
        source_blockers: ['current_per_order_source_schema_invalid'],
        reads_persisted_facts_only: true,
        provider_contact_performed: false,
        runtime_connector_query_performed: false,
        does_not_mutate_oms: true,
        does_not_mutate_production_ledger: true,
        does_not_mutate_risk: true,
        does_not_mutate_kill_switch: true,
        does_not_change_capital_authority: true,
        broker_submission_enabled: false,
        broker_cancel_enabled: false,
        authorizes_execution: false,
      },
      limitations: [],
    },
  });
  await openAutomationDisclosure();

  const handoff = await screen.findByTestId('current-per-order-review-handoff');
  expect(handoff.textContent).toContain('Review source blocked');
  expect(handoff.textContent).toContain('Source blockers: Review item');
  expect(
    within(handoff).queryByRole('link', {
      name: 'Open non-submitting per-order review',
    }),
  ).toBeNull();
  expect(within(handoff).queryByRole('button')).toBeNull();
  expect(
    screen.getByTestId('decision-automation-cockpit').textContent,
  ).toContain('Next: review current per-order evidence source');
});

test('surfaces broker gateway status without execution controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    brokerGatewayStatusResponse: {
      schema_version: 'karkinos.broker_gateway_status.v1',
      broker_submission_enabled: false,
      kill_switch_enabled: true,
      kill_switch_reason: 'Operator pause for reconciliation review.',
      gateways: [
        {
          gateway_id: 'manual_ticket',
          display_name: 'Manual ticket',
          status: 'blocked_by_kill_switch',
          can_preview_orders: false,
          can_export_tickets: false,
          can_dry_run_orders: false,
          can_submit_orders: false,
          can_cancel_orders: false,
          blockers: ['kill_switch'],
          blocked_reason: 'Kill switch is active.',
          limitations: ['Manual ticket creation is blocked by kill switch.'],
        },
        {
          gateway_id: 'live_disabled',
          display_name: 'Live broker execution',
          status: 'disabled',
          can_preview_orders: false,
          can_export_tickets: false,
          can_dry_run_orders: false,
          can_submit_orders: false,
          can_cancel_orders: false,
          blockers: ['live_broker_disabled'],
          blocked_reason: 'Live broker submission is disabled by default.',
          limitations: ['Live broker submission remains disabled.'],
        },
      ],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Broker gateway status');
  expect(automation.textContent).toContain('Kill switch active');
  expect(automation.textContent).toContain(
    'Operator pause for reconciliation review.',
  );
  expect(automation.textContent).toContain('Manual ticket');
  expect(automation.textContent).toContain('Blocked by kill switch');
  expect(automation.textContent).toContain('Preview blocked');
  expect(automation.textContent).toContain('Export blocked');
  expect(automation.textContent).toContain('Dry run blocked');
  expect(automation.textContent).toContain('Live broker execution');
  expect(automation.textContent).toContain('Disabled');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('fails closed when the broker gateway cannot verify trading controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    brokerGatewayStatusResponse: {
      schema_version: 'karkinos.broker_gateway_status.v1',
      broker_submission_enabled: false,
      kill_switch_status: 'unavailable',
      kill_switch_enabled: null,
      kill_switch_evidence_available: false,
      kill_switch_blockers: ['kill_switch_status_unavailable'],
      gateways: [
        {
          gateway_id: 'manual_ticket',
          display_name: 'Manual ticket',
          status: 'blocked_by_trading_controls_unavailable',
          can_preview_orders: false,
          can_export_tickets: false,
          can_dry_run_orders: false,
          can_query_orders: true,
          can_query_fills: true,
          can_submit_orders: false,
          can_cancel_orders: false,
          blockers: ['kill_switch_status_unavailable'],
          blocked_reason: 'internal fallback copy must not be shown',
        },
      ],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');
  expect(automation.textContent).toContain('Trading controls unavailable');
  expect(automation.textContent).toContain(
    'No verifiable Kill Switch snapshot is available.',
  );
  expect(automation.textContent).toContain(
    'Blocked: trading controls unavailable',
  );
  expect(automation.textContent).toContain('Preview blocked');
  expect(automation.textContent).toContain('Query orders available');
  expect(automation.textContent).toContain(
    'Restore control state and review again before generating a manual ticket.',
  );
  expect(automation.textContent).not.toContain('internal fallback copy');
  expect(automation.querySelector('button')).toBeNull();
});

test('surfaces manual ticket export capability as read-only gateway status', async () => {
  renderDecisionCockpit({
    locale: 'en',
    brokerGatewayStatusResponse: {
      schema_version: 'karkinos.broker_gateway_status.v1',
      broker_submission_enabled: false,
      kill_switch_enabled: false,
      gateways: [
        {
          gateway_id: 'manual_ticket',
          display_name: 'Manual ticket',
          status: 'available',
          can_preview_orders: true,
          can_export_tickets: true,
          can_dry_run_orders: true,
          can_submit_orders: false,
          can_cancel_orders: false,
          can_query_orders: true,
          can_query_fills: true,
          can_query_positions: false,
          can_query_cash: false,
          blockers: [],
          limitations: ['Creates manual tickets only.'],
        },
        {
          gateway_id: 'live_disabled',
          display_name: 'Live broker execution',
          status: 'disabled',
          can_preview_orders: false,
          can_export_tickets: false,
          can_dry_run_orders: false,
          can_submit_orders: false,
          can_cancel_orders: false,
          can_query_orders: false,
          can_query_fills: false,
          can_query_positions: false,
          can_query_cash: false,
          blockers: ['live_broker_disabled'],
          limitations: ['Live broker submission remains disabled.'],
        },
      ],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Manual ticket');
  expect(automation.textContent).toContain('Export available');
  expect(automation.textContent).toContain('Query orders available');
  expect(automation.textContent).toContain('Query fills available');
  expect(automation.textContent).toContain('Read positions blocked');
  expect(automation.textContent).toContain('Read cash blocked');
  expect(automation.textContent).toContain('Submit blocked');
  expect(automation.textContent).toContain('Live broker execution');
  expect(automation.textContent).toContain('Export blocked');
  expect(automation.textContent).toContain('Query orders blocked');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces controlled bridge policy whitelist as non-submitting evidence', async () => {
  renderDecisionCockpit({
    locale: 'en',
    brokerGatewayStatusResponse: {
      schema_version: 'karkinos.broker_gateway_status.v1',
      broker_submission_enabled: false,
      kill_switch_enabled: false,
      controlled_bridge_policy: {
        schema_version: 'karkinos.controlled_broker_bridge_policy.v1',
        policy_id: 'local-controlled-bridge-review',
        status: 'configured_non_submitting',
        enabled: true,
        broker_submission_enabled: false,
        live_submission_available: false,
        automation_allowed: false,
        per_order_confirmation_required: true,
        allowed_connector_ids: ['fixture-readonly-edge'],
        allowed_account_aliases: ['local-review'],
        allowed_strategy_ids: ['dual_ma'],
        allowed_symbols: ['600519'],
        required_gates: [
          'account_truth',
          'research_evidence',
          'risk',
          'paper_shadow',
          'manual_confirmation',
          'kill_switch_clear',
          'connector_health',
          'execution_reconciliation',
        ],
        blockers: ['live_gateway_not_implemented'],
      },
      gateways: [
        {
          gateway_id: 'manual_ticket',
          display_name: 'Manual ticket',
          status: 'available',
          can_preview_orders: true,
          can_export_tickets: true,
          can_dry_run_orders: true,
          can_submit_orders: false,
          can_cancel_orders: false,
          blockers: [],
          limitations: ['Creates manual tickets only.'],
        },
        {
          gateway_id: 'live_disabled',
          display_name: 'Live broker execution',
          status: 'disabled',
          can_preview_orders: false,
          can_export_tickets: false,
          can_dry_run_orders: false,
          can_submit_orders: false,
          can_cancel_orders: false,
          can_query_orders: false,
          can_query_fills: false,
          can_query_positions: false,
          can_query_cash: false,
          controlled_bridge_policy_status: 'configured_non_submitting',
          blockers: ['live_broker_disabled'],
          limitations: ['Live broker submission remains disabled.'],
        },
      ],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Controlled bridge policy');
  expect(automation.textContent).toContain('Configured, no submission');
  expect(automation.textContent).toContain('local-controlled-bridge-review');
  expect(automation.textContent).toContain('Connector: fixture-readonly-edge');
  expect(automation.textContent).toContain('Account: local-review');
  expect(automation.textContent).toContain('Strategy: dual_ma');
  expect(automation.textContent).toContain('Symbol: 600519');
  expect(automation.textContent).toContain('Required gates');
  expect(automation.textContent).toContain('account truth');
  expect(automation.textContent).toContain('execution reconciliation');
  expect(automation.textContent).toContain('live gateway not implemented');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces persisted lifecycle health and staged account facts without live actions', async () => {
  renderDecisionCockpit({
    locale: 'en',
    brokerConnectorHealthResponse: {
      schema_version: 'karkinos.broker_connector_health_list.v2',
      broker_submission_enabled: false,
      provider_contact_performed: false,
      reads_persisted_facts_only: true,
      connectors: [
        {
          schema_version: 'karkinos.broker_lifecycle_evidence_health.v1',
          connector_id: 'fixture-readonly-edge',
          connector_type: 'deterministic_fixture',
          gateway_id: 'fixture-readonly-edge',
          provider: 'deterministic_fixture',
          providers: ['deterministic_fixture'],
          registered: true,
          registration_status: 'registered_enabled',
          enabled: true,
          status: 'collector_evidence_clear',
          message:
            'Latest persisted broker lifecycle collector evidence is clear.',
          blockers: [],
          account_aliases: ['fixture-review'],
          capability_scope: 'persisted_broker_order_lifecycle_evidence',
          capabilities: {
            can_read_health: true,
            can_query_lifecycle_evidence: true,
            can_read_account: false,
            can_read_cash: false,
            can_read_positions: false,
            can_read_orders: false,
            can_read_fills: false,
            can_preview_orders: false,
            can_export_tickets: false,
            can_dry_run_orders: false,
            can_submit_orders: false,
            can_cancel_orders: false,
          },
          evidence_source: 'persisted_broker_order_lifecycle_collector_runs',
          evidence_store_status: 'available',
          latest_collector_runs: [{ run_id: 'collector-fixture-1' }],
          provider_contact_performed: false,
          reads_persisted_facts_only: true,
          explicit_ingestion_required: true,
          third_party_adapter_review_required: true,
          default_registered: false,
          can_submit_orders: false,
          can_cancel_orders: false,
          requires_credentials: false,
          stores_credentials: false,
          submitted_to_broker: false,
          limitations: [
            'Health is derived only from persisted collector-run evidence.',
          ],
        },
      ],
    },
    brokerAccountFactsResponse: {
      schema_version: 'karkinos.broker_gateway_status.v1',
      gateway_id: 'staged_broker_evidence',
      status: 'available',
      query_scope: 'staged_broker_evidence',
      submitted_to_broker: false,
      can_submit_orders: false,
      source_import_run_ids: ['import-run-1'],
      broker_event_count: 3,
      cash_balances: [{ currency: 'CNY', cash_balance: '100000.00' }],
      positions: [{ symbol: '600519', quantity: '100' }],
      fills: [{ event_id: 'broker-buy-600519', symbol: '600519' }],
      limitations: ['This query reads staged broker evidence only.'],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain(
    'Persisted broker lifecycle evidence',
  );
  expect(automation.textContent).toContain('fixture-readonly-edge');
  expect(automation.textContent).toContain('Persisted evidence clear');
  expect(automation.textContent).toContain('Read account blocked');
  expect(automation.textContent).toContain('Read cash blocked');
  expect(automation.textContent).toContain('Read positions blocked');
  expect(automation.textContent).toContain('Read orders blocked');
  expect(automation.textContent).toContain('Read fills blocked');
  expect(automation.textContent).toContain('Preview orders blocked');
  expect(automation.textContent).toContain('Export tickets blocked');
  expect(automation.textContent).toContain('Dry-run orders blocked');
  expect(automation.textContent).toContain('Submit blocked');
  expect(automation.textContent).toContain('Cancel blocked');
  expect(automation.textContent).toContain(
    'Persisted facts only · no provider contact · no submit/cancel authority',
  );
  expect(automation.textContent).toContain('Staged account facts');
  expect(automation.textContent).toContain('3 broker evidence events');
  expect(automation.textContent).toContain('1 cash');
  expect(automation.textContent).toContain('1 position');
  expect(automation.textContent).toContain('1 fill');
  expect(automation.textContent).not.toContain('client_path');
  expect(automation.textContent).not.toContain('QMT');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces bounded controlled execution evidence without live actions', async () => {
  renderDecisionCockpit({
    locale: 'en',
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
      },
      gateways: [],
      open_alert_count: 0,
      open_alerts: [],
      recent_runs: [],
      promotion_states: [],
      execution_reconciliation_open_items: [],
      controlled_execution: {
        schema_version: 'karkinos.controlled_execution_operator_view.v3',
        as_of: '2026-07-13T08:00:00+00:00',
        status: 'blocked',
        next_operator_action: 'review_controlled_execution_blockers',
        session_count: 1,
        visible_session_count: 1,
        current_window_session_count: 1,
        blocked_current_session_count: 1,
        paused_session_count: 1,
        sessions: [
          {
            session_id: 'session-fixture-1',
            reservation_id: 'reservation-fixture-1',
            authorization_id: 'authorization-fixture-1',
            account_alias: 'fixture-account',
            strategy_id: 'dual_ma',
            status: 'paused',
            persisted_status: 'enabled',
            is_current_window: true,
            effective_at: '2026-07-13T07:30:00+00:00',
            expires_at: '2026-07-13T09:00:00+00:00',
            authorized_capital: '120000',
            effective_capital_at_risk: '30000',
            remaining_budget: {
              capital_headroom: '90000',
              cash_headroom: '70000',
              turnover_headroom: '150000',
              remaining_order_slots: 3,
              reserved_order_count: 5,
              admitted_order_count: 2,
            },
            allowed_symbols: ['600519', '510300'],
            last_order: {
              order_id: 'OMS-FIXTURE-1',
              admitted_at: '2026-07-13T07:45:00+00:00',
              admission_id: 'admission-fixture-1',
              submission_status: 'accepted',
              submit_intent_id: 'submit-fixture-1',
            },
            last_reconciliation: {
              run_id: 'recon-fixture-1',
              run_status: 'clear',
              item_status: 'matched',
              suggested_action: 'no_action',
              updated_at: '2026-07-13T07:50:00+00:00',
            },
            latest_gate_snapshot: {
              snapshot_id: 'gate-fixture-1',
              status: 'blocked',
              observed_at: '2026-07-13T07:59:50+00:00',
              blockers: ['kill_switch_enabled'],
            },
            pause: {
              status: 'paused',
              pause_event_id: 'pause-fixture-1',
              paused_at: '2026-07-13T07:59:51+00:00',
              reasons: ['kill switch enabled'],
              resume_available: false,
              replacement_review_required: true,
            },
            blockers: ['runtime_session_paused'],
            runtime_authentication_evaluated: false,
            runtime_authority_granted: false,
            broker_submission_enabled: false,
          },
        ],
        latest_submission: { order_id: 'OMS-FIXTURE-1', status: 'accepted' },
        latest_reconciliation: { run_id: 'recon-fixture-1', status: 'clear' },
        order_journey_count: 1,
        visible_order_journey_count: 1,
        latest_order_journey: rejectedOrderJourneyFixture,
        recent_order_journeys: [
          rejectedOrderJourneyFixture,
          controlledOrderJourneyFixture,
        ],
        attention_order_journey_count: 2,
        visible_attention_order_journey_count: 2,
        attention_queue_truncated: false,
        primary_attention_order_journey: controlledOrderJourneyFixture,
        attention_order_journeys: [
          controlledOrderJourneyFixture,
          rejectedOrderJourneyFixture,
        ],
        source_blockers: [],
        reads_persisted_facts_only: true,
        provider_contact_performed: false,
        runtime_connector_query_performed: false,
        broker_submission_enabled: false,
        broker_cancel_enabled: false,
        authority_issue_enabled: false,
        authority_renew_enabled: false,
        authority_resume_enabled: false,
        automatic_scale_up_enabled: false,
        does_not_mutate_account_truth: true,
        does_not_mutate_oms: true,
        does_not_mutate_production_ledger: true,
        limitations: [],
      },
      limitations: [],
    },
  });
  await openAutomationDisclosure();

  const operatorView = await screen.findByTestId(
    'controlled-execution-operator-view',
  );

  expect(operatorView.textContent).toContain(
    'Controlled execution operator view',
  );
  expect(operatorView.textContent).toContain('fixture-account / dual_ma');
  expect(operatorView.textContent).toContain('¥120,000.00');
  expect(operatorView.textContent).toContain('¥30,000.00');
  expect(operatorView.textContent).toContain('¥90,000.00');
  expect(operatorView.textContent).toContain('3');
  expect(operatorView.textContent).toContain('OMS-FIXTURE-1 · accepted');
  expect(operatorView.textContent).toContain('recon-fixture-1 · no_action');
  expect(operatorView.textContent).toContain(
    'Pause reason: kill switch enabled',
  );
  expect(operatorView.textContent).toContain('Persisted facts only');
  expect(operatorView.textContent).toContain('No provider contact');
  expect(operatorView.textContent).toContain('Submission off');
  expect(operatorView.textContent).toContain('Cancellation off');
  expect(operatorView.textContent).toContain('No automatic authority resume');
  expect(operatorView.textContent).toContain('No automatic scale-up');
  expect(
    within(operatorView).getByRole('button', {
      name: 'Review and revoke this session authority',
    }),
  ).toBeTruthy();
  expect(within(operatorView).queryAllByRole('button')).toHaveLength(2);

  const orderJourney = within(operatorView).getByTestId(
    'controlled-order-journey',
  );
  expect(orderJourney.textContent).toContain(
    'Priority controlled order evidence journey',
  );
  expect(orderJourney.textContent).toContain(
    'review Account Truth after ledger posting',
  );
  expect(orderJourney.textContent).toContain('Controlled submission');
  expect(orderJourney.textContent).toContain('Execution reconciliation');
  expect(orderJourney.textContent).toContain('Terminal clearance');
  expect(orderJourney.textContent).toContain('Reconciled ledger posting');
  expect(orderJourney.textContent).toContain('Append-only correction');
  expect(orderJourney.textContent).toContain('Post-ledger Account Truth');
  expect(orderJourney.textContent).toContain(
    'Account Truth: Degraded · Ledger coverage: Covered',
  );
  expect(orderJourney.textContent).toContain(
    'Review reason: Account Truth gate did not pass',
  );
  expect(orderJourney.textContent).toContain('Terminal: Filled · Fills 1');
  expect(orderJourney.textContent).toContain('ledger cutoff #42');
  expect(orderJourney.textContent).toContain(
    'This read contacted no broker, submitted or cancelled no order, mutated no ledger, and changed no capital or execution authority.',
  );
  expect(
    within(orderJourney).getByRole('button', {
      name: 'Posting error? Review append-only correction',
    }),
  ).toBeTruthy();
  const attentionQueue = within(operatorView).getByTestId(
    'controlled-order-attention-queue',
  );
  expect(attentionQueue.textContent).toContain(
    'Full operator attention queue · 2',
  );
  expect(attentionQueue.textContent).toContain('OMS-FIXTURE-1');
  expect(attentionQueue.textContent).toContain('OMS-RECENT-REJECTED');
  expect(attentionQueue.textContent).toContain('Current priority');
});

test('surfaces strategy promotion state as paper shadow only without live promotion controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        mode: 'paper_shadow',
        default_execution_mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
        next_action: 'paper_shadow_available',
        limitations: ['Live submission remains disabled.'],
      },
      gateways: [],
      open_alert_count: 0,
      open_alerts: [],
      recent_runs: [],
      promotion_states: [
        {
          strategy_id: 'dual_ma',
          stage: 'paper_shadow',
          gate_status: 'paper_shadow_enabled',
          live_like_enabled: false,
          missing_requirements: [],
          backtest_result_id: 7,
          status: 'active',
          updated_at: '2026-06-12T09:30:00+08:00',
        },
      ],
      execution_reconciliation_open_items: [],
      limitations: [
        'Cockpit summary is read-only and does not submit broker orders.',
      ],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Strategy promotion state');
  expect(automation.textContent).toContain('dual_ma');
  expect(automation.textContent).toContain('Paper/shadow');
  expect(automation.textContent).toContain('Paper/shadow enabled');
  expect(automation.textContent).toContain('Live-like disabled');
  expect(automation.textContent).toContain('No missing requirements');
  expect(automation.textContent).not.toContain('Promote live');
  expect(automation.textContent).not.toContain('Enable live trading');
  expect(automation.textContent).not.toContain('Submit broker order');
});

test('surfaces strategy promotion lifecycle audit boundary without bridge controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        mode: 'paper_shadow',
        default_execution_mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
        next_action: 'paper_shadow_available',
        limitations: ['Live submission remains disabled.'],
      },
      gateways: [],
      open_alert_count: 0,
      open_alerts: [],
      recent_runs: [],
      promotion_states: [
        {
          strategy_id: 'dual_ma',
          stage: 'paused',
          gate_status: 'paused',
          live_like_enabled: false,
          missing_requirements: [],
          backtest_result_id: 7,
          updated_at: '2026-07-07T10:30:00+08:00',
          lifecycle: {
            audit_only: true,
            does_not_authorize_execution: true,
            disabled_stages: ['controlled_bridge_pilot', 'live_like'],
            allowed_operator_actions: ['review_readiness', 'retire'],
            terminal: false,
          },
        },
      ],
      execution_reconciliation_open_items: [],
      limitations: [
        'Cockpit summary is read-only and does not submit broker orders.',
      ],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Strategy promotion state');
  expect(automation.textContent).toContain('Paused');
  expect(automation.textContent).toContain('Lifecycle audit only');
  expect(automation.textContent).toContain('Does not authorize execution');
  expect(automation.textContent).toContain('Controlled bridge pilot disabled');
  expect(automation.textContent).toContain('Live-like disabled');
  expect(automation.textContent).not.toContain('Enable bridge pilot');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces staged fill polling evidence without live broker actions', async () => {
  const fetchMock = renderDecisionCockpit({
    locale: 'en',
    brokerFillsQueryResponse: {
      schema_version: 'karkinos.broker_gateway.v1',
      gateway_id: 'staged_broker_evidence',
      status: 'available',
      query_scope: 'staged_broker_fills',
      submitted_to_broker: false,
      can_submit_orders: false,
      symbol: null,
      source_import_run_ids: ['import-run-1'],
      broker_event_count: 4,
      fill_count: 2,
      fills: [
        {
          event_id: 'broker-buy-600519',
          symbol: '600519',
          side: 'buy',
        },
        {
          event_id: 'broker-sell-000001',
          symbol: '000001',
          side: 'sell',
        },
      ],
      limitations: ['This query reads staged broker fill evidence only.'],
    },
  }).fetchMock;

  await openAutomationDisclosure();
  const automation = await screen.findByTestId('decision-automation-cockpit');

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/broker-gateway/fills/query',
      expect.anything(),
    );
  });
  expect(automation.textContent).toContain('Staged fill polling');
  expect(automation.textContent).toContain('2 staged fills');
  expect(automation.textContent).toContain('4 broker evidence events');
  expect(automation.textContent).toContain('600519');
  expect(automation.textContent).toContain('000001');
  expect(automation.textContent).toContain('No broker submission');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('links staged fill evidence to execution reconciliation review without ledger controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    brokerFillsQueryResponse: {
      schema_version: 'karkinos.broker_gateway.v1',
      gateway_id: 'staged_broker_evidence',
      status: 'available',
      query_scope: 'staged_broker_fills',
      submitted_to_broker: false,
      can_submit_orders: false,
      symbol: null,
      source_import_run_ids: ['import-run-1'],
      broker_event_count: 4,
      fill_count: 2,
      fills: [
        {
          event_id: 'broker-buy-600519',
          symbol: '600519',
          side: 'buy',
        },
        {
          event_id: 'broker-sell-000001',
          symbol: '000001',
          side: 'sell',
        },
      ],
      limitations: ['This query reads staged broker fill evidence only.'],
    },
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 3,
        open_item_count: 2,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        items: [
          {
            item_id: 1,
            order_id: 'OMS-1',
            item_status: 'awaiting_broker_evidence',
            suggested_action: 'import_broker_statement_or_update_order',
            gateway_event_count: 1,
            broker_event_count: 0,
            detail:
              'Manual broker ticket exists; broker evidence is still required.',
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain(
    'Staged fills ready for reconciliation review',
  );
  expect(automation.textContent).toContain(
    '2 staged fills can be compared with execution reconciliation before any ledger update.',
  );
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('ledger-sync');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces read-only broker order query evidence for reconciliation items', async () => {
  const { fetchMock } = renderDecisionCockpit({
    locale: 'en',
    brokerOrderQueryResponse: {
      schema_version: 'karkinos.broker_gateway.v1',
      gateway_id: 'manual_ticket',
      status: 'query_ready',
      query_scope: 'local_audit_and_staged_broker_evidence',
      submitted_to_broker: false,
      can_submit_orders: false,
      oms_order: {
        order_id: 'OMS-1',
        symbol: '600519',
        status: 'manual_ticket_created',
        payload: {
          execution_mode: 'manual_confirmation',
          does_not_submit_broker_order: true,
        },
      },
      gateway_event_count: 2,
      gateway_events: [{ event_type: 'manual_ticket_created' }],
      staged_broker_fill_count: 1,
      staged_broker_fills: [
        {
          event_id: 'broker-buy-600519',
          symbol: '600519',
          quantity: '100',
        },
      ],
      limitations: [
        'This query reads local Karkinos facts and staged broker evidence only.',
      ],
    },
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 3,
        open_item_count: 2,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        items: [
          {
            item_id: 1,
            order_id: 'OMS-1',
            item_status: 'awaiting_broker_evidence',
            suggested_action: 'import_broker_statement_or_update_order',
            gateway_event_count: 1,
            broker_event_count: 0,
            detail:
              'Manual broker ticket exists; broker evidence is still required.',
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/broker-gateway/orders/OMS-1/query',
      expect.anything(),
    );
  });
  expect(automation.textContent).toContain('Read-only order query');
  expect(automation.textContent).toContain('OMS-1');
  expect(automation.textContent).toContain('Manual ticket created');
  expect(automation.textContent).toContain('2 gateway events');
  expect(automation.textContent).toContain('1 staged broker fill');
  expect(automation.textContent).toContain('No broker submission');
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces broker trade cost evidence before ledger updates without controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 1,
        open_item_count: 1,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        items: [
          {
            item_id: 1,
            order_id: 'OMS-COST-1',
            item_status: 'broker_evidence_available',
            suggested_action: 'review_broker_evidence_match',
            gateway_event_count: 1,
            broker_event_count: 1,
            detail:
              'Broker evidence matches the manual ticket and needs review.',
            payload: {
              broker_trade_cost_summary: {
                source: 'staged_broker_evidence',
                event_count: 1,
                event_ids: ['broker-buy-600519'],
                currency: 'CNY',
                gross_amount: '168800.00',
                fee: '5.00',
                tax: '0',
                transfer_fee: '0',
                net_amount: '-168805.00',
                review_required_before_ledger_update: true,
                does_not_mutate_production_ledger: true,
              },
            },
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Broker cost evidence');
  expect(automation.textContent).toContain('1 broker event');
  expect(automation.textContent).toContain('Gross amount');
  expect(automation.textContent).toContain('¥168,800.00');
  expect(automation.textContent).toContain('Fee / tax');
  expect(automation.textContent).toContain('¥5.00 / ¥0.00');
  expect(automation.textContent).toContain('Transfer fee');
  expect(automation.textContent).toContain('Net amount');
  expect(automation.textContent).toContain('-¥168,805.00');
  expect(automation.textContent).toContain('Review before ledger update');
  expect(automation.textContent).toContain('No ledger mutation');
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('ledger-sync');
  expect(automation.textContent).not.toContain('Apply fill');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces manual execution evidence before ledger updates without controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 1,
        open_item_count: 1,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        items: [
          {
            item_id: 1,
            order_id: 'OMS-MANUAL-1',
            item_status: 'manual_execution_recorded',
            suggested_action:
              'review_manual_execution_and_import_broker_statement',
            gateway_event_count: 2,
            broker_event_count: 0,
            detail:
              'Manual execution evidence is recorded; import broker statement or explicitly review before any ledger update.',
            payload: {
              manual_execution_evidence_summary: {
                source: 'broker_gateway_event',
                event_count: 1,
                event_ids: [42],
                preview_fingerprint:
                  'sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                fill_price: '1688.00',
                quantity: '100',
                gross_amount: '168800.00',
                fee: '5.00',
                tax: '0.00',
                transfer_fee: '0.00',
                net_cash_impact: '-168805.00',
                ledger_entry_amount: '-168805.00',
                review_required_before_ledger_update: true,
                requires_operator_ledger_save: true,
                submitted_to_broker: false,
                does_not_mutate_oms: true,
                does_not_mutate_production_ledger: true,
              },
            },
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Manual execution evidence');
  expect(automation.textContent).toContain('1 gateway event');
  expect(automation.textContent).toContain('Manual execution recorded');
  expect(automation.textContent).toContain(
    'Review manual execution and import broker statement',
  );
  expect(automation.textContent).toContain('Preview fingerprint');
  expect(automation.textContent).toContain(
    'sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
  );
  expect(automation.textContent).toContain('Fill price');
  expect(automation.textContent).toContain('¥1,688.00');
  expect(automation.textContent).toContain('Quantity');
  expect(automation.textContent).toContain('100');
  expect(automation.textContent).toContain('Gross amount');
  expect(automation.textContent).toContain('¥168,800.00');
  expect(automation.textContent).toContain('Fee / tax');
  expect(automation.textContent).toContain('¥5.00 / ¥0.00');
  expect(automation.textContent).toContain('Net cash impact');
  expect(automation.textContent).toContain('-¥168,805.00');
  expect(automation.textContent).toContain('Ledger draft');
  expect(automation.textContent).toContain('Review before ledger update');
  expect(automation.textContent).toContain('Operator ledger save required');
  expect(automation.textContent).toContain('No broker submission');
  expect(automation.textContent).toContain('No OMS mutation');
  expect(automation.textContent).toContain('No ledger mutation');
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('ledger-sync');
  expect(automation.textContent).not.toContain('Apply fill');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces manual versus broker reconciliation differences without controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 1,
        open_item_count: 1,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        items: [
          {
            item_id: 1,
            order_id: 'OMS-MISMATCH-1',
            item_status: 'broker_evidence_mismatch',
            suggested_action: 'review_broker_evidence_mismatch',
            gateway_event_count: 2,
            broker_event_count: 1,
            detail:
              'Manual execution evidence differs from staged broker trade evidence.',
            payload: {
              manual_broker_comparison: {
                schema_version: 'karkinos.manual_broker_comparison.v1',
                status: 'mismatch',
                mismatch_reasons: [
                  'manual_execution_fill_price_mismatch',
                  'manual_execution_fee_mismatch',
                  'manual_execution_net_amount_mismatch',
                ],
                compared_values: {
                  quantity: { manual: '100', broker: '100' },
                  fill_price: { manual: '1688.00', broker: '1689.00' },
                  fee: { manual: '5.00', broker: '6.00' },
                  net_amount: {
                    manual: '-168805.20',
                    broker: '-168906.20',
                  },
                },
                review_required_before_ledger_update: true,
                does_not_recommend_automatic_ledger_update: true,
                does_not_mutate_oms: true,
                does_not_mutate_production_ledger: true,
              },
            },
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const comparison = await screen.findByTestId(
    'manual-broker-comparison-evidence',
  );

  expect(comparison.textContent).toContain(
    'Manual / broker evidence comparison',
  );
  expect(comparison.textContent).toContain('Manual and broker evidence differ');
  expect(comparison.textContent).toContain('Fill price');
  expect(comparison.textContent).toContain('Manual record: ¥1,688.00');
  expect(comparison.textContent).toContain('Broker evidence: ¥1,689.00');
  expect(comparison.textContent).toContain('Fee');
  expect(comparison.textContent).toContain('Manual record: ¥5.00');
  expect(comparison.textContent).toContain('Broker evidence: ¥6.00');
  expect(comparison.textContent).toContain('Review before ledger update');
  expect(comparison.textContent).toContain(
    'No automatic ledger recommendation',
  );
  expect(comparison.textContent).toContain('No OMS mutation');
  expect(comparison.textContent).toContain('No ledger mutation');
  expect(comparison.textContent).not.toContain('Sync ledger');
  expect(comparison.textContent).not.toContain('Apply fill');
  expect(comparison.textContent).not.toContain('Submit broker order');
  expect(comparison.textContent).not.toContain('Cancel broker order');
});

test('surfaces manual execution alert evidence in automation cockpit without controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        default_execution_mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
        latest_runs: [],
        limitations: ['Live broker submission is disabled by default.'],
      },
      gateways: [],
      open_alert_count: 1,
      open_alerts: [
        {
          id: 9,
          alert_type: 'execution_reconciliation',
          severity: 'warning',
          status: 'open',
          title: 'Manual execution evidence requires reconciliation review',
          detail:
            'Manual execution evidence is recorded; import broker statement or explicitly review before any ledger update. no broker order was submitted; OMS and production ledger remain unchanged.',
          created_at: '2026-07-06T09:45:00+08:00',
          payload: {
            item_status: 'manual_execution_recorded',
            suggested_action:
              'review_manual_execution_and_import_broker_statement',
            requires_manual_review: true,
            does_not_submit_broker_order: true,
            does_not_mutate_oms: true,
            does_not_mutate_production_ledger: true,
            manual_execution_evidence_summary: {
              source: 'broker_gateway_event',
              event_count: 1,
              event_ids: [42],
              preview_fingerprint:
                'sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
              fill_price: '1688.00',
              quantity: '100',
              gross_amount: '168800.00',
              fee: '5.00',
              tax: '0.00',
              transfer_fee: '0.00',
              net_cash_impact: '-168805.00',
              ledger_entry_amount: '-168805.00',
              review_required_before_ledger_update: true,
              requires_operator_ledger_save: true,
              submitted_to_broker: false,
              does_not_mutate_oms: true,
              does_not_mutate_production_ledger: true,
            },
          },
        },
      ],
      recent_runs: [],
      promotion_states: [],
      execution_reconciliation_open_items: [],
      limitations: ['Cockpit summary is read-only.'],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain(
    'Manual execution evidence requires reconciliation review',
  );
  expect(automation.textContent).toContain(
    'Manual execution evidence is recorded',
  );
  expect(automation.textContent).toContain('Preview fingerprint');
  expect(automation.textContent).toContain(
    'sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
  );
  expect(automation.textContent).toContain('Gross amount');
  expect(automation.textContent).toContain('¥168,800.00');
  expect(automation.textContent).toContain('Net cash impact');
  expect(automation.textContent).toContain('-¥168,805.00');
  expect(automation.textContent).toContain('Review before ledger update');
  expect(automation.textContent).toContain('No broker submission');
  expect(automation.textContent).toContain('No OMS mutation');
  expect(automation.textContent).toContain('No ledger mutation');
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('ledger-sync');
  expect(automation.textContent).not.toContain('Apply fill');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
});

test('surfaces failed paper shadow automation recovery action without execution controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        default_execution_mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
        latest_runs: [],
        limitations: ['Live broker submission is disabled by default.'],
      },
      gateways: [],
      open_alert_count: 1,
      open_alerts: [
        {
          id: 11,
          alert_type: 'automation_run',
          severity: 'warning',
          status: 'open',
          title: 'Paper/shadow automation run failed',
          detail:
            'Automation run market_session:2026-07-02:abc ended with paper_shadow_failed. Paper/shadow run failed; no broker order was submitted.',
          created_at: '2026-07-02T10:05:00+08:00',
          payload: {
            run_status: 'paper_shadow_failed',
            run_type: 'market_session',
            execution_mode: 'paper_shadow',
            input_fingerprint: 'abc123def456',
            idempotency_key: 'market_session:2026-07-02:abc123def456',
            input_snapshot: {
              schema_version: 'karkinos.daily_trading_plan.v1',
              order_intent_count: 1,
              source_decision: 'buy',
              input_fingerprint: 'abc123def456',
            },
            retry_state: {
              attempt: 2,
              max_attempts: 2,
              retryable: true,
              previous_attempts: 1,
            },
            suggested_action: 'inspect_failed_paper_shadow_run',
            requires_manual_review: true,
            retry_recommended: true,
            does_not_submit_broker_order: true,
            does_not_mutate_production_ledger: true,
          },
        },
      ],
      recent_runs: [],
      promotion_states: [],
      execution_reconciliation_open_items: [],
      limitations: ['Cockpit summary is read-only.'],
    },
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain(
    'Next: inspect failed paper/shadow run',
  );
  expect(automation.textContent).toContain(
    'Paper/shadow automation run failed',
  );
  expect(automation.textContent).toContain('inspect failed paper/shadow run');
  expect(automation.textContent).toContain(
    'Input snapshot: 1 order intent · Source Buy · Fingerprint abc123def456',
  );
  expect(automation.textContent).toContain(
    'Rerun key: market_session:2026-07-02:abc123def456',
  );
  expect(automation.textContent).toContain('Retry 2/2; previous attempts 1');
  expect(automation.textContent).toContain('Manual review required');
  expect(automation.textContent).toContain('Retry recommended');
  expect(automation.textContent).toContain('No broker submission');
  expect(automation.textContent).toContain('No ledger mutation');
  expect(automation.textContent).not.toContain('input_snapshot');
  expect(automation.textContent).not.toContain('idempotency_key');
  expect(automation.textContent).not.toContain('Submit broker order');
  expect(automation.textContent).not.toContain('Cancel broker order');
  expect(automation.textContent).not.toContain('Sync ledger');
});

test('surfaces latest execution reconciliation run without ledger mutation controls', async () => {
  renderDecisionCockpit({
    locale: 'en',
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 3,
        open_item_count: 2,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        items: [
          {
            item_id: 1,
            order_id: 'OMS-1',
            item_status: 'awaiting_broker_evidence',
            suggested_action: 'import_broker_statement_or_update_order',
            gateway_event_count: 1,
            broker_event_count: 0,
            detail:
              'Manual broker ticket exists; broker evidence is still required.',
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const automation = await screen.findByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('Execution reconciliation');
  expect(automation.textContent).toContain('Open items');
  expect(automation.textContent).toContain('2 open of 3');
  expect(automation.textContent).toContain('OMS-1');
  expect(automation.textContent).toContain('Awaiting broker evidence');
  expect(automation.textContent).toContain(
    'Import broker statement or update order',
  );
  expect(automation.textContent).toContain(
    'Manual broker ticket exists; broker evidence is still required.',
  );
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('Apply fill');
  expect(automation.textContent).not.toContain('Submit broker order');
});

test('loads execution reconciliation item detail when the recent run list is summary-only', async () => {
  const { fetchMock } = renderDecisionCockpit({
    locale: 'en',
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 3,
        open_item_count: 2,
        created_at: '2026-07-06T09:45:00+08:00',
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
      },
    ],
    executionReconciliationRunDetailResponse: {
      run_id: 'execution-reconciliation:2026-07-06',
      run_date: '2026-07-06',
      status: 'open_items',
      item_count: 3,
      open_item_count: 2,
      created_at: '2026-07-06T09:45:00+08:00',
      payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
      items: [
        {
          item_id: 1,
          order_id: 'OMS-DETAIL-1',
          item_status: 'gateway_action_missing',
          suggested_action: 'create_manual_ticket_or_cancel',
          gateway_event_count: 0,
          broker_event_count: 0,
          detail: 'OMS order is confirmed but no gateway action is recorded.',
        },
      ],
    },
  });
  await openAutomationDisclosure();

  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([url]) =>
        String(url).includes(
          '/api/execution-reconciliation/runs/execution-reconciliation%3A2026-07-06',
        ),
      ),
    ).toBe(true),
  );
  await waitFor(() =>
    expect(
      screen.getByTestId('decision-automation-cockpit').textContent,
    ).toContain('OMS-DETAIL-1'),
  );
  const automation = screen.getByTestId('decision-automation-cockpit');

  expect(automation.textContent).toContain('OMS-DETAIL-1');
  expect(automation.textContent).toContain('Gateway action missing');
  expect(automation.textContent).toContain('Create manual ticket or cancel');
  expect(automation.textContent).toContain(
    'OMS order is confirmed but no gateway action is recorded.',
  );
  expect(automation.textContent).not.toContain('Sync ledger');
  expect(automation.textContent).not.toContain('Apply fill');
});

test('projects the persisted plan paper actual comparison into the execution review', async () => {
  renderDecisionCockpit({
    locale: 'en',
    executionReconciliationRunsResponse: [
      {
        run_id: 'execution-reconciliation:2026-07-06',
        run_date: '2026-07-06',
        status: 'open_items',
        item_count: 1,
        open_item_count: 1,
        payload: { schema_version: 'karkinos.execution_reconciliation.v1' },
        payload_status: 'valid',
        items: [
          {
            item_id: 1,
            order_id: 'OMS-AI-COMPARISON-1',
            item_status: 'broker_evidence_available',
            suggested_action: 'review_broker_evidence_match',
            payload_status: 'valid',
            payload: {
              plan_paper_actual_comparison: {
                schema_version: 'karkinos.plan_paper_actual_comparison.v1',
                status: 'review_required',
                planned: { quantity: '100', limit_price: '5.0000' },
                paper: {
                  filled_quantity: '100',
                  average_fill_price: '5.0000',
                  total_execution_cost: '5.00',
                },
                actual: {
                  quantity: '100',
                  average_fill_price: '5.0100',
                  total_execution_cost: '5.20',
                  import_run_ids: ['private-run-id'],
                },
                blockers: [],
                differences: ['paper_actual_fill_price_difference'],
                evidence_fingerprint: 'c'.repeat(64),
                persisted_evidence_only: true,
                human_review_required: true,
                authorizes_execution: false,
                does_not_mutate_oms: true,
                does_not_mutate_production_ledger: true,
                does_not_change_capital_authority: true,
              },
            },
          },
        ],
      },
    ],
  });
  await openAutomationDisclosure();

  const comparison = await screen.findByTestId('plan-paper-actual-comparison');
  expect(comparison.textContent).toContain('Review required');
  expect(comparison.textContent).toContain('5.0000');
  expect(comparison.textContent).toContain('5.0100');
  expect(comparison.textContent).toContain('¥5.20');
  expect(comparison.textContent).toContain(
    'Actual average price differs from the paper result.',
  );
  expect(comparison.textContent).not.toContain('private-run-id');
  expect(comparison.querySelector('button')).toBeNull();
});

test('links signal action queue cards back to single-instrument evidence surfaces', async () => {
  renderDecisionCockpit();

  await screen.findByText('Signal action queue');
  const signalQueue = await screen.findByTestId('signal-action-card-9');

  const backtestEvidenceHref = within(signalQueue)
    .getByRole('link', { name: 'Open Backtest evidence: 贵州茅台 600519' })
    .getAttribute('href');
  const backtestEvidenceUrl = new URL(
    String(backtestEvidenceHref),
    'http://localhost',
  );
  expect(backtestEvidenceUrl.pathname).toBe('/backtest');
  expect(backtestEvidenceUrl.searchParams.get('symbol')).toBe('600519');
  expect(backtestEvidenceUrl.searchParams.get('assetClass')).toBe('stock');
  expect(backtestEvidenceUrl.searchParams.get('strategy')).toBe('dual_ma');

  expect(
    within(signalQueue)
      .getByRole('link', { name: 'Open attribution review: 贵州茅台 600519' })
      .getAttribute('href'),
  ).toBe('/portfolio/600519#holding-strategy-attribution-boundary');
});

test('surfaces degraded and blocked account-truth gates in decision summaries', async () => {
  const degradedToday = {
    ...dailyDecision,
    summary: {
      ...dailyDecision.summary,
      account_truth: {
        ...dailyDecision.summary.account_truth,
        gate_status: 'degraded',
        score: 64,
        unresolved_mismatch_count: 2,
        required_actions: ['review_position_difference'],
        blocking_reasons: [],
        limitations: ['Broker evidence is stale.'],
        components: {
          ...(dailyDecision.summary.account_truth?.components ?? {}),
          position: { status: 'warning' },
        },
      },
    },
    candidates: [
      {
        ...dailyDecision.candidates[0],
        manual_confirmation_status: 'account_truth_review_required',
        evidence: {
          ...dailyDecision.candidates[0].evidence,
          account_truth: {
            ...dailyDecision.candidates[0].evidence.account_truth,
            gate_status: 'degraded',
            score: 64,
            unresolved_mismatch_count: 2,
            required_actions: ['review_position_difference'],
            limitations: ['Broker evidence is stale.'],
            components: {
              ...(dailyDecision.candidates[0].evidence.account_truth
                ?.components ?? {}),
              position: { status: 'warning' },
            },
          },
        },
      },
    ],
  };
  const blockedIntraday = {
    ...intradayDecision,
    summary: {
      ...intradayDecision.summary,
      account_truth: {
        ...dailyDecision.summary.account_truth,
        gate_status: 'blocked',
        score: 32,
        has_evidence: false,
        unresolved_mismatch_count: 4,
        required_actions: ['import_and_reconcile_broker_evidence'],
        blocking_reasons: ['account_truth_score_unavailable'],
        limitations: ['Account Truth evidence is missing.'],
        components: {
          cash: { status: 'missing' },
          position: { status: 'missing' },
          fee: { status: 'missing' },
          cost_basis: { status: 'missing' },
        },
      },
    },
  };

  renderDecisionCockpit({
    todayResponse: degradedToday,
    intradayResponse: blockedIntraday,
  });

  await expandDecisionSummary();
  await expandDecisionCandidates();

  const gateMatrix = await screen.findByTestId('decision-gate-matrix');
  const gateToggle = within(
    screen.getByTestId('decision-gate-disclosure'),
  ).getByRole('button');
  expect(gateToggle.getAttribute('aria-expanded')).toBe('false');
  fireEvent.click(gateToggle);
  expect(gateToggle.getAttribute('aria-expanded')).toBe('true');
  expect(gateMatrix.textContent).toContain('Account truth');
  expect(gateMatrix.textContent).toContain('Degraded');
  expect(gateMatrix.textContent).toContain('Review position difference');
  expect(
    (await screen.findAllByText('Account truth gate')).length,
  ).toBeGreaterThan(0);
  expect((await screen.findAllByText('Degraded · 64')).length).toBeGreaterThan(
    0,
  );
  expect((await screen.findAllByText('Blocked · 32')).length).toBeGreaterThan(
    0,
  );
  expect(await screen.findByText(/2 unresolved differences/)).toBeTruthy();
  expect(await screen.findByText(/4 unresolved differences/)).toBeTruthy();
  expect(
    (await screen.findAllByText(/Review position difference/)).length,
  ).toBeGreaterThan(0);
  expect(
    await screen.findByText(/Import broker evidence and run reconciliation/),
  ).toBeTruthy();
  expect(screen.queryByText(/review_position_difference/)).toBeNull();
  expect(screen.queryByText(/import_and_reconcile_broker_evidence/)).toBeNull();
  expect(
    await screen.findByText('Manual: Account truth review required'),
  ).toBeTruthy();
  expect(await screen.findByText('Account truth: Degraded')).toBeTruthy();
});

test('collapses an all-pass gate matrix across viewport breakpoints', async () => {
  const allPassToday = {
    ...dailyDecision,
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        'account_truth',
        'strategy_evidence',
        'risk_review',
        'paper_shadow_review',
        'manual_confirmation',
      ].map((id, index) => ({
        id,
        priority: (index + 1) * 10,
        status: 'pass',
        title: id,
        description: 'Persisted gate evidence passed.',
        required_actions: [],
        blocking_reasons: [],
        evidence: {},
      })),
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: allPassToday });

  const disclosure = await screen.findByTestId('decision-gate-disclosure');
  const toggle = within(disclosure).getByRole('button');
  const content = document.getElementById('decision-gate-matrix-content');
  expect(toggle.getAttribute('aria-expanded')).toBe('false');
  expect(within(disclosure).getByText('5/5 passed')).toBeTruthy();
  const track = within(disclosure).getByTestId('decision-gate-track');
  expect(track.tagName).toBe('OL');
  expect(track.children).toHaveLength(5);
  expect(
    Array.from(track.children).every(
      (step) => step.getAttribute('data-gate-state') === 'pass',
    ),
  ).toBe(true);
  expect(disclosure.textContent).toContain('Manual confirmation');
  expect(content?.className).toContain('hidden');
  expect(content?.className).not.toContain('sm:block');
  fireEvent.click(toggle);
  expect(toggle.getAttribute('aria-expanded')).toBe('true');
  expect(content?.className).toContain('block');
});

test('decision gate disclosure shows blocked review when daily generation is blocked', async () => {
  const blockedGenerationToday = {
    ...dailyDecision,
    decision: 'no_action',
    generation: {
      run_date: '2026-11-23',
      status: 'blocked',
      attempt_run_id: 'attempt-1',
      daily_evidence_run_id: null,
      scan_run_id: 'scan-1',
      failure_stage: 'final_scan',
      generation_verified: false,
      recommendation_authoritative: false,
      failure_code:
        'promoted_strategy_universe_scan:strategy_scan_outside_reviewed_decision_window',
    },
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        'account_truth',
        'strategy_evidence',
        'risk_review',
        'paper_shadow_review',
        'manual_confirmation',
      ].map((id) => ({
        id,
        priority: 10,
        status: id === 'strategy_evidence' ? 'blocked' : 'pass',
        title: id,
        description: 'Gate evidence.',
        required_actions:
          id === 'strategy_evidence'
            ? ['review_daily_generation_blockers']
            : [],
        blocking_reasons:
          id === 'strategy_evidence'
            ? [
                'promoted_strategy_universe_scan:strategy_scan_outside_reviewed_decision_window',
              ]
            : [],
        evidence: {},
      })),
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: blockedGenerationToday });

  const disclosure = await screen.findByTestId('decision-gate-disclosure');
  expect(within(disclosure).queryByText('5/5 passed')).toBeNull();
  expect(within(disclosure).getByText('1 need review')).toBeTruthy();
  const track = within(disclosure).getByTestId('decision-gate-track');
  const stratStep = Array.from(track.children).find((step) =>
    step.textContent?.includes('Strategy evidence'),
  );
  expect(stratStep?.getAttribute('data-gate-state')).toBe('block');
});

test('surfaces strategy-attribution gate status in decision summaries', async () => {
  const blockedToday = {
    ...dailyDecision,
    decision: 'review_required',
    summary: {
      ...dailyDecision.summary,
      ready_for_manual_confirmation_count: 0,
      strategy_attribution: {
        gate_status: 'blocked',
        strategy_id: 'dual_ma',
        assignment_status: 'active',
        attribution_status: 'not_started',
        contribution_status: 'no_linked_fills',
        has_evidence: false,
        required_actions: [
          'link_strategy_signals_orders_fills_and_contribution',
        ],
        blocking_reasons: ['strategy_attribution_not_ready'],
        limitations: [],
      },
    },
    candidates: [
      {
        ...dailyDecision.candidates[0],
        manual_confirmation_status: 'strategy_attribution_review_required',
        evidence: {
          ...dailyDecision.candidates[0].evidence,
          strategy_attribution: {
            gate_status: 'blocked',
            strategy_id: 'dual_ma',
            assignment_status: 'active',
            attribution_status: 'not_started',
            contribution_status: 'no_linked_fills',
            has_evidence: false,
            required_actions: [
              'link_strategy_signals_orders_fills_and_contribution',
            ],
            blocking_reasons: ['strategy_attribution_not_ready'],
            limitations: [],
          },
        },
      },
    ],
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: blockedToday });

  await expandDecisionSummary();
  await expandDecisionCandidates();

  expect(
    (await screen.findAllByText('Strategy attribution gate')).length,
  ).toBeGreaterThan(0);
  expect(
    (await screen.findAllByText('Blocked · Dual Moving Average')).length,
  ).toBeGreaterThan(0);
  expect(
    (await screen.findAllByText(/Audit id: dual_ma/)).length,
  ).toBeGreaterThan(0);
  expect(
    screen.queryByText('Blocked · Dual Moving Average · dual_ma'),
  ).toBeNull();
  expect(screen.queryByText('Blocked · dual_ma')).toBeNull();
  expect(
    (
      await screen.findAllByText(
        /Link strategy signals, reviews, orders, fills, and contribution evidence/,
      )
    ).length,
  ).toBeGreaterThan(0);
  expect(
    screen.queryByText(/link_strategy_signals_orders_fills_and_contribution/),
  ).toBeNull();
  expect(
    await screen.findByText('Manual: Strategy attribution review required'),
  ).toBeTruthy();
  expect(await screen.findByText('Strategy attribution: Blocked')).toBeTruthy();
});

test('surfaces strategy contribution components in decision summaries', async () => {
  renderDecisionCockpit({ todayResponse: contributionDecision() });

  await expandDecisionSummary();

  expect(
    await screen.findByText(/Contribution status: Estimated from linked fills/),
  ).toBeTruthy();
  expect(document.body.textContent).not.toContain(
    'Contribution status: Estimated From Linked Fills',
  );
  expect(document.body.textContent).not.toContain(
    'estimated_from_linked_fills',
  );
  expect(await screen.findByText(/Net contribution: ¥129.50/)).toBeTruthy();
  expect(await screen.findByText(/Gross realized P\/L: ¥8.00/)).toBeTruthy();
  expect(
    await screen.findByText(/Gross unrealized P\/L: ¥128.50/),
  ).toBeTruthy();
  expect(
    await screen.findByText(/Commission \/ slippage: ¥5.00 \/ ¥1.50/),
  ).toBeTruthy();
  expect(
    await screen.findByText(/Manual \/ cash-flow movement: ¥12.00 \/ ¥3.00/),
  ).toBeTruthy();
  expect(
    await screen.findByText(/Tax \/ excluded movement: ¥0.50 \/ ¥4.00/),
  ).toBeTruthy();
});

test('localizes strategy contribution status in decision summaries', async () => {
  renderDecisionCockpit({
    todayResponse: contributionDecision(),
    locale: 'zh',
  });

  await expandDecisionSummary('zh');

  expect(await screen.findByText(/贡献状态: 基于已归属成交估算/)).toBeTruthy();
  expect(document.body.textContent).not.toContain(
    'estimated_from_linked_fills',
  );
  expect(document.body.textContent).not.toContain(
    'Estimated From Linked Fills',
  );
});

test('renders localized candidate evidence chain for decision review', async () => {
  renderDecisionCockpit({ locale: 'zh' });

  await expandDecisionCandidates('zh');

  const card = await screen.findByTestId('decision-candidate-card-600519');

  expect(card.textContent).toContain('候选动作证据链');
  expect(card.textContent).toContain('策略来源');
  expect(card.textContent).toContain('dual_ma');
  expect(card.textContent).toContain('行情状态');
  expect(card.textContent).toContain('实时行情');
  expect(card.textContent).toContain('账户事实');
  expect(card.textContent).toContain('通过');
  expect(card.textContent).toContain('风控状态');
  expect(card.textContent).toContain('已通过');
  expect(card.textContent).toContain('研究证据');
  expect(card.textContent).toContain('已关联');
  expect(card.textContent).toContain('模拟证据');
  expect(card.textContent).toContain('需要复核');
  expect(card.textContent).toContain('成本影响');
  expect(card.textContent).toContain('¥12.30');
  expect(card.textContent).toContain('¥4.50');
  expect(card.textContent).toContain('不确定性');
  expect(card.textContent).toContain('研究证据不代表收益保证');
  expect(card.textContent).toContain('人工确认');
  expect(card.textContent).not.toContain('review_paper_shadow_evidence');
  expect(card.textContent).not.toContain('estimated_from_research_costs');
});

test('localizes decision action details before rendering the signal queue', async () => {
  renderDecisionCockpit({
    signalActionDetail:
      'Strategy assignment is research context; contribution is shown only when current signals, reviews, orders, and fills have traceable references.',
    locale: 'zh',
  });

  expect(
    await screen.findByText(
      '策略绑定只设置研究上下文；只有当前账户具备可追溯的信号、复核、订单与成交引用后，才展示策略收益。',
    ),
  ).toBeTruthy();
  expect(document.body.textContent).not.toContain(
    'Strategy assignment is research context; contribution is shown only when current signals, reviews, orders, and fills have traceable references.',
  );
});

test('localizes decision candidate details before rendering action cards', async () => {
  renderDecisionCockpit({
    todayResponse: {
      ...dailyDecision,
      candidates: [
        {
          ...dailyDecision.candidates[0],
          detail:
            'Strategy assignment is research context; contribution is shown only when current signals, reviews, orders, and fills have traceable references.',
        },
      ],
    },
    locale: 'zh',
  });

  await expandDecisionCandidates('zh');

  const card = await screen.findByTestId('decision-candidate-card-600519');

  expect(
    within(card).getByText(
      '策略绑定只设置研究上下文；只有当前账户具备可追溯的信号、复核、订单与成交引用后，才展示策略收益。',
    ),
  ).toBeTruthy();
  expect(card.textContent).not.toContain(
    'Strategy assignment is research context; contribution is shown only when current signals, reviews, orders, and fills have traceable references.',
  );
});

test('marks stale data candidates as review-only instead of certain actions', async () => {
  const staleToday = {
    ...dailyDecision,
    decision: 'review_required',
    requires_manual_confirmation: false,
    summary: {
      ...dailyDecision.summary,
      ready_for_manual_confirmation_count: 0,
      market_data: {
        ...dailyDecision.summary.market_data,
        source_health: 'stale',
        live_quote_count: 0,
        stale_quote_count: 1,
      },
    },
    candidates: [
      {
        ...dailyDecision.candidates[0],
        manual_confirmation_status: 'data_review_required',
        evidence: {
          ...dailyDecision.candidates[0].evidence,
          data_freshness: {
            ...dailyDecision.candidates[0].evidence.data_freshness,
            status: 'stale',
            stale_reason: 'quote_older_than_expected_session',
          },
          certainty: {
            status: 'degraded',
            posture: 'review_required',
            required_actions: ['refresh_or_confirm_market_data'],
            uncertain_reasons: ['quote_older_than_expected_session'],
          },
        },
      },
    ],
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: staleToday, locale: 'zh' });

  await expandDecisionCandidates('zh');

  const card = await screen.findByTestId('decision-candidate-card-600519');

  expect((await screen.findAllByText('决策: 需要复核')).length).toBeGreaterThan(
    0,
  );
  expect(card.textContent).toContain('操作确定性');
  expect(card.textContent).toContain('需要先复核数据或账户事实');
  expect(card.textContent).toContain('刷新或确认行情');
  expect(card.textContent).toContain('行情早于预期交易时段');
  expect(card.textContent).toContain('人工确认: 需要数据复核');
  expect(card.textContent).not.toContain('打开交易审批');
  expect(card.textContent).not.toContain('quote_older_than_expected_session');
});

test('shows localized risk gate reasons on blocked decision candidates', async () => {
  const blockedToday = {
    ...dailyDecision,
    summary: {
      ...dailyDecision.summary,
      risk_blocked_count: 1,
      ready_for_manual_confirmation_count: 0,
    },
    candidates: dailyDecision.candidates.map((candidate) => ({
      ...candidate,
      risk_gate_status: 'blocked',
      manual_confirmation_status: 'blocked',
      evidence: {
        ...candidate.evidence,
        risk_gate: {
          ...candidate.evidence.risk_gate,
          status: 'blocked',
          passed: false,
          severity: 'error',
          reasons: ['risk_gate_blocked', 'new_backend_risk_reason'],
        },
      },
    })),
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: blockedToday, locale: 'zh' });

  await expandDecisionCandidates('zh');

  const candidateCard = await screen.findByTestId(
    'decision-candidate-card-600519',
  );
  expect(candidateCard.textContent).toContain('风控阻断证据');
  expect(candidateCard.textContent).toContain('风控闸门正在阻断动作');
  expect(candidateCard.textContent).toContain('待人工复核说明');
  expect(candidateCard.textContent).not.toContain('risk_gate_blocked');
  expect(candidateCard.textContent).not.toContain('new_backend_risk_reason');
});

test('localizes no-action, degraded, blocked, and review-required decision states', async () => {
  const localizedToday = {
    ...dailyDecision,
    decision: 'review_required',
    requires_manual_confirmation: false,
    summary: {
      ...dailyDecision.summary,
      ready_for_manual_confirmation_count: 0,
      account_truth: {
        ...dailyDecision.summary.account_truth,
        gate_status: 'degraded',
        score: 72,
        unresolved_mismatch_count: 1,
        required_actions: ['review_position_difference'],
      },
    },
    candidates: [
      {
        ...dailyDecision.candidates[0],
        manual_confirmation_status: 'blocked_by_data_quality',
        evidence: {
          ...dailyDecision.candidates[0].evidence,
          data_freshness: {
            ...dailyDecision.candidates[0].evidence.data_freshness,
            status: 'missing',
            reason: 'missing_latest_quote',
          },
          account_truth: {
            ...dailyDecision.candidates[0].evidence.account_truth,
            gate_status: 'degraded',
            score: 72,
            unresolved_mismatch_count: 1,
            required_actions: ['review_position_difference'],
          },
          certainty: {
            status: 'blocked',
            posture: 'blocked',
            required_actions: ['refresh_market_data'],
            uncertain_reasons: [],
          },
        },
      },
    ],
  } as DecisionResponse;
  const localizedIntraday = {
    ...intradayDecision,
    decision: 'no_action',
    no_action_reasons: ['no_intraday_stock_or_etf_action_tasks'],
  } as DecisionResponse;

  renderDecisionCockpit({
    todayResponse: localizedToday,
    intradayResponse: localizedIntraday,
    locale: 'zh',
  });

  await expandDecisionCandidates('zh');

  const card = await screen.findByTestId('decision-candidate-card-600519');

  expect((await screen.findAllByText('决策: 需要复核')).length).toBeGreaterThan(
    0,
  );
  expect((await screen.findAllByText('决策: 不操作')).length).toBeGreaterThan(
    0,
  );
  expect(card.textContent).toContain('账户事实: 降级');
  expect(card.textContent).toContain('操作确定性');
  expect(card.textContent).toContain('证据修复前阻断');
  expect(card.textContent).toContain('刷新行情');
  expect(card.textContent).toContain('人工确认: 数据质量阻断');
  expect(await screen.findByText('暂无盘中股票或 ETF 候选动作')).toBeTruthy();
  expect(document.body.textContent).not.toContain('未映射状态');
  expect(document.body.textContent).not.toContain('no_action');
  expect(document.body.textContent).not.toContain('blocked_by_data_quality');
  expect(document.body.textContent).not.toContain(
    'no_intraday_stock_or_etf_action_tasks',
  );
});

test('renders localized decision workflow tasks before candidate actions', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        {
          id: 'data_refresh',
          priority: 10,
          status: 'degraded',
          title: 'Data refresh',
          description:
            'Some decision quotes are stale, cached, or only partially available.',
          required_actions: ['refresh_or_confirm_market_data'],
          blocking_reasons: ['market_data_not_fully_live'],
          evidence: { source_health: 'partial' },
        },
        {
          id: 'account_truth',
          priority: 20,
          status: 'blocked',
          title: 'Account truth',
          description:
            'Broker evidence and local account facts are checked before action review.',
          required_actions: ['preview_import_and_reconcile_broker_evidence'],
          blocking_reasons: ['account_truth_score_unavailable'],
          evidence: { gate_status: 'blocked', score: null },
        },
        {
          id: 'risk_review',
          priority: 30,
          status: 'blocked',
          title: 'Risk review',
          description:
            'At least one candidate is blocked by the pre-trade risk gate.',
          required_actions: ['review_risk_blockers'],
          blocking_reasons: ['risk_gate_blocked'],
          evidence: { risk_blocked_count: 1 },
        },
        {
          id: 'strategy_evidence',
          priority: 40,
          status: 'pass',
          title: 'Strategy evidence',
          description:
            'Strategy candidates are reviewed only after data and account facts.',
          required_actions: [],
          blocking_reasons: [],
          evidence: { candidate_count: 1 },
        },
        {
          id: 'paper_shadow_review',
          priority: 50,
          status: 'review_required',
          title: 'Paper/shadow review',
          description:
            'Candidate actions should be compared against paper/shadow evidence.',
          required_actions: ['review_paper_shadow_evidence'],
          blocking_reasons: [],
          evidence: { candidate_count: 1 },
        },
        {
          id: 'manual_confirmation',
          priority: 60,
          status: 'blocked',
          title: 'Manual confirmation',
          description:
            'Manual confirmation is blocked until upstream evidence is resolved.',
          required_actions: ['resolve_upstream_workflow_blockers'],
          blocking_reasons: ['upstream_workflow_blockers'],
          evidence: { candidate_count: 1 },
        },
      ],
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'zh' });

  await expandDecisionWorkflow('zh');

  const workflow = await screen.findByTestId('decision-workflow-tasks');
  expect(await screen.findByText('通道明细')).toBeTruthy();
  expect(await screen.findByText('日级与盘中闸门明细')).toBeTruthy();
  expect(workflow.textContent).toContain(
    '仅在核对日级与盘中任务证据差异时展开',
  );
  expect(workflow.textContent).toContain('数据刷新');
  expect(workflow.textContent).toContain('刷新或确认行情');
  expect(workflow.textContent).toContain('账户事实');
  expect(workflow.textContent).toContain('预览券商凭证导入并完成对账');
  expect(workflow.textContent).toContain('风险复核');
  expect(workflow.textContent).toContain('策略证据');
  expect(workflow.textContent).toContain('模拟复核');
  expect(workflow.textContent).toContain('人工确认');
  expect(
    screen
      .getByRole('link', { name: '打开行情中心：数据刷新' })
      .getAttribute('href'),
  ).toBe('/market');
  expect(
    screen
      .getByRole('link', { name: '打开风控中心：风险复核' })
      .getAttribute('href'),
  ).toBe('/risk');
  expect(
    screen
      .getByRole('link', { name: '打开策略回测：策略证据' })
      .getAttribute('href'),
  ).toBe('/backtest');
  expect(
    screen
      .getByRole('link', { name: '打开策略回测：模拟复核' })
      .getAttribute('href'),
  ).toBe('/backtest');
  expect(
    screen
      .getByRole('link', { name: '打开交易复核：人工确认' })
      .getAttribute('href'),
  ).toBe('/trading');
  expect(workflow.textContent).not.toContain(
    'preview_import_and_reconcile_broker_evidence',
  );
  expect(workflow.textContent).not.toContain('refresh_or_confirm_market_data');
  expect(workflow.textContent).not.toContain('paper_shadow_review');
  expect(workflow.textContent).not.toContain('paper/shadow evidence');
  expect(workflow.textContent).not.toContain('模拟复盘');
  expect(
    workflow.textContent?.indexOf('数据刷新') ?? Number.POSITIVE_INFINITY,
  ).toBeLessThan(workflow.textContent?.indexOf('策略证据') ?? -1);
  expect(
    workflow.textContent?.indexOf('账户事实') ?? Number.POSITIVE_INFINITY,
  ).toBeLessThan(workflow.textContent?.indexOf('策略证据') ?? -1);
});

test('surfaces the one next action before dense decision evidence', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    requires_manual_confirmation: false,
    summary: {
      ...dailyDecision.summary,
      candidate_count: 50,
      ready_for_manual_confirmation_count: 0,
      risk_blocked_count: 0,
      workflow_tasks: [
        {
          id: 'account_truth',
          priority: 20,
          status: 'degraded',
          title: 'Account truth',
          description: 'Account facts need better broker evidence.',
          required_actions: [
            'provide_cash_snapshot',
            'provide_position_snapshot',
          ],
          blocking_reasons: [],
          evidence: { gate_status: 'degraded', score: 85 },
        },
        {
          id: 'risk_review',
          priority: 30,
          status: 'review_required',
          title: 'Risk review',
          description: 'Candidates have not passed the pre-trade risk gate.',
          required_actions: ['run_pre_trade_risk_gate'],
          blocking_reasons: ['risk_gate_not_checked'],
          evidence: { risk_not_checked_count: 50 },
        },
        {
          id: 'manual_confirmation',
          priority: 60,
          status: 'blocked',
          title: 'Manual confirmation',
          description: 'Manual confirmation waits for upstream workflow gates.',
          required_actions: ['resolve_upstream_workflow_blockers'],
          blocking_reasons: ['upstream_workflow_blockers'],
          evidence: { candidate_count: 50 },
        },
      ],
    },
    candidates: dailyDecision.candidates.map((candidate) => ({
      ...candidate,
      risk_gate_status: 'not_checked',
      manual_confirmation_required: false,
      manual_confirmation_status: 'account_truth_review_required',
      evidence: {
        ...candidate.evidence,
        risk_gate: {
          ...candidate.evidence.risk_gate,
          status: 'not_checked',
          decision_id: null,
          passed: null,
          severity: 'warning',
          reasons: ['risk_gate_not_checked'],
        },
        account_truth: {
          gate_status: 'degraded',
          score: 85,
          has_evidence: false,
          unresolved_mismatch_count: 0,
          required_actions: ['provide_cash_snapshot'],
          blocking_reasons: [],
          limitations: [],
        },
      },
    })),
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'zh' });

  const guide = await screen.findByTestId('decision-next-action-guide');
  const workflow = await screen.findByTestId('decision-workflow-tasks');
  expect(guide.textContent).toContain('下一步');
  expect(guide.textContent).toContain('先运行下单前风控');
  expect(workflow.textContent).toContain('50 个候选：通道明细已收起');
  expect(workflow.textContent).toContain('展开通道明细');
  expect(guide.textContent).toContain(
    '50 个候选等待风控检查，当前 0 个可人工确认。',
  );
  expect(guide.textContent).toContain('候选池不是待下单清单');
  expect(
    within(guide)
      .getByRole('link', { name: '打开风控中心：先运行下单前风控' })
      .getAttribute('href'),
  ).toBe('/risk');
  expect(guide.textContent).not.toContain('要处理什么');
  expect(guide.textContent).not.toContain('怎么处理');
  expect(guide.textContent).not.toContain('处理后');
  const gateMatrix = await screen.findByTestId('decision-gate-matrix');
  expect(gateMatrix.textContent).toContain('06/12');
  expect(gateMatrix.textContent).not.toContain('2026-06-12T09:31:00+08:00');
  const collapsedSummary = await screen.findByTestId(
    'decision-summary-collapsed',
  );
  expect(collapsedSummary.textContent).toContain('50 个候选：状态明细已收起');
  expect(screen.queryByTestId('decision-summary-grid')).toBeNull();
  await expandDecisionSummary('zh');
  expect(await screen.findByTestId('decision-summary-grid')).toBeTruthy();
  expect(await screen.findByText('50 个候选已汇总')).toBeTruthy();
  expect(screen.queryByTestId('decision-candidate-card-600519')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '展开证据明细' }));
  expect(
    await screen.findByTestId('decision-candidate-card-600519'),
  ).toBeTruthy();
  expect(
    document.body.textContent?.indexOf('先运行下单前风控') ??
      Number.POSITIVE_INFINITY,
  ).toBeLessThan(document.body.textContent?.indexOf('候选池') ?? -1);
  expect(guide.compareDocumentPosition(workflow)).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING,
  );
});

test('puts blocked market evidence before an unchecked risk gate', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    requires_manual_confirmation: false,
    summary: {
      ...dailyDecision.summary,
      candidate_count: 3,
      ready_for_manual_confirmation_count: 0,
      workflow_tasks: [
        {
          id: 'data_refresh',
          priority: 10,
          status: 'blocked',
          title: 'Data refresh',
          description: 'Decision risk writes are blocked by market evidence.',
          required_actions: ['refresh_or_confirm_market_data'],
          blocking_reasons: ['market_data_not_fully_live'],
          evidence: { source_health: 'partial' },
        },
        {
          id: 'risk_review',
          priority: 30,
          status: 'review_required',
          title: 'Risk review',
          description: 'Candidates have not passed the pre-trade risk gate.',
          required_actions: ['run_pre_trade_risk_gate'],
          blocking_reasons: ['risk_gate_not_checked'],
          evidence: { risk_not_checked_count: 3 },
        },
      ],
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'zh' });

  const guide = await screen.findByTestId('decision-next-action-guide');
  expect(guide.textContent).toContain('先处理数据刷新');
  expect(guide.textContent).toContain('刷新或确认行情');
  expect(guide.textContent).not.toContain('先运行下单前风控');
  expect(
    within(guide)
      .getByRole('link', { name: '打开行情中心：先处理数据刷新' })
      .getAttribute('href'),
  ).toBe('/market');
});

test('uses generic review labels for unknown decision workflow action codes', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        {
          id: 'new_backend_workflow_step',
          priority: 10,
          status: 'new_backend_gate_state',
          title: 'New backend workflow step',
          description: 'A future backend code should not leak into the UI.',
          required_actions: ['new_backend_required_action'],
          blocking_reasons: ['new_backend_blocking_reason'],
          evidence: {},
        },
      ],
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'zh' });

  await expandDecisionWorkflow('zh');

  const workflow = await screen.findByTestId('decision-workflow-tasks');
  expect(workflow.textContent).toContain('待人工复核项');
  expect(workflow.textContent).toContain('待确认状态');
  expect(workflow.textContent).not.toContain('new_backend_required_action');
  expect(workflow.textContent).not.toContain('new_backend_workflow_step');
  expect(workflow.textContent).not.toContain('未映射原因');
  expect(workflow.textContent).not.toContain('未映射状态');
});

test('uses generic review-note labels for unknown decision workflow blocking reasons', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        {
          id: 'account_truth',
          priority: 10,
          status: 'blocked',
          title: 'New backend workflow step',
          description: 'A future backend reason should not leak into the UI.',
          required_actions: [],
          blocking_reasons: ['new_backend_blocking_reason'],
          evidence: {},
        },
      ],
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'zh' });

  await expandDecisionWorkflow('zh');

  const workflow = await screen.findByTestId('decision-workflow-tasks');
  expect(workflow.textContent).toContain('待人工复核说明');
  expect(workflow.textContent).not.toContain('待人工复核项');
  expect(workflow.textContent).not.toContain('new_backend_blocking_reason');
  expect(workflow.textContent).not.toContain('未映射原因');
});

test('uses generic English review labels for unknown decision workflow action codes', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        {
          id: 'new_backend_workflow_step',
          priority: 10,
          status: 'new_backend_gate_state',
          title: 'New backend workflow step',
          description: 'A future backend code should not leak into the UI.',
          required_actions: ['new_backend_required_action'],
          blocking_reasons: ['new_backend_blocking_reason'],
          evidence: {},
        },
      ],
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'en' });

  await expandDecisionWorkflow();

  const workflow = await screen.findByTestId('decision-workflow-tasks');
  expect(workflow.textContent).toContain('Review item');
  expect(workflow.textContent).toContain('Status needs review');
  expect(workflow.textContent).not.toContain('new_backend_required_action');
  expect(workflow.textContent).not.toContain('New Backend Required Action');
  expect(workflow.textContent).not.toContain('new_backend_workflow_step');
  expect(workflow.textContent).not.toContain('New Backend Workflow Step');
});

test('uses generic English review-note labels for unknown decision workflow blocking reasons', async () => {
  const workflowToday = {
    ...dailyDecision,
    decision: 'review_required',
    summary: {
      ...dailyDecision.summary,
      workflow_tasks: [
        {
          id: 'account_truth',
          priority: 10,
          status: 'blocked',
          title: 'New backend workflow step',
          description: 'A future backend reason should not leak into the UI.',
          required_actions: [],
          blocking_reasons: ['new_backend_blocking_reason'],
          evidence: {},
        },
      ],
    },
  } as DecisionResponse;

  renderDecisionCockpit({ todayResponse: workflowToday, locale: 'en' });

  await expandDecisionWorkflow();

  const workflow = await screen.findByTestId('decision-workflow-tasks');
  expect(workflow.textContent).toContain('Review note');
  expect(workflow.textContent).not.toContain('Review item');
  expect(workflow.textContent).not.toContain('new_backend_blocking_reason');
  expect(workflow.textContent).not.toContain('New Backend Blocking Reason');
});

test('shows strategy display names before internal ids in candidate evidence', async () => {
  renderDecisionCockpit();

  await expandDecisionCandidates();

  const candidateCard = await screen.findByTestId(
    'decision-candidate-card-600519',
  );
  expect(candidateCard.textContent).toContain('Dual Moving Average');
  expect(candidateCard.textContent).toContain('Audit id');
  expect(candidateCard.textContent).toContain('dual_ma');
  expect(candidateCard.textContent).not.toContain(
    'Dual Moving Average · dual_ma',
  );
  expect(candidateCard.textContent).not.toMatch(/Strategy\s*dual_ma/);
  expect(candidateCard.textContent).not.toMatch(/Strategy source\s*dual_ma/);
});

test('shows instrument names before symbols across decision candidates and signal audit', async () => {
  renderDecisionCockpit({ locale: 'zh' });

  await expandDecisionCandidates('zh');

  const candidateCard = await screen.findByTestId(
    'decision-candidate-card-600519',
  );

  expect(candidateCard.textContent).toContain('贵州茅台');
  expect(candidateCard.textContent).toContain('600519');
  expect(candidateCard.textContent).toContain('贵州茅台 600519');
  expect(candidateCard.textContent).not.toMatch(/^600519\s*买入/u);
  expect(
    (await screen.findAllByText('贵州茅台 600519')).length,
  ).toBeGreaterThan(1);
  expect(document.body.textContent).not.toContain(
    '贵州茅台 600519 · 双均线策略 · dual_ma',
  );
  expect(document.body.textContent).not.toContain('Increase 600519');
});

test('links decision candidates to holding attribution review', async () => {
  renderDecisionCockpit();

  await expandDecisionCandidates();

  const candidateCard = await screen.findByTestId(
    'decision-candidate-card-600519',
  );
  const attributionLink = within(candidateCard).getByRole('link', {
    name: 'Open attribution review: 贵州茅台 600519',
  });

  expect(attributionLink.getAttribute('href')).toBe(
    '/portfolio/600519#holding-strategy-attribution-boundary',
  );
});

test.each([0, 100, 600])(
  'matches the screened quantity of %i against the current reviewed intent',
  async (quantity) => {
    renderDecisionCockpit({
      todayResponse: {
        ...dailyDecision,
        review_stage: 'screening',
        requires_manual_confirmation: false,
        summary: {
          ...dailyDecision.summary,
          ready_for_manual_confirmation_count: 0,
        },
        candidates: [
          {
            ...dailyDecision.candidates[0]!,
            allocation_quantity: quantity,
            manual_confirmation_status:
              quantity > 0 ? 'awaiting_plan_review' : 'allocation_unavailable',
          },
        ],
      },
    });
    const panel = await findDailyTradingPlanWith(
      quantity === 600
        ? 'Manual confirmation ready'
        : 'Candidates and plan do not match',
    );
    expect(panel.querySelectorAll('a[href="/trading"]')).toHaveLength(
      quantity === 600 ? 1 : 0,
    );
    await expandDecisionCandidates();
    const card = await screen.findByTestId('decision-candidate-card-600519');
    const link = within(card).queryByRole('link', {
      name: /Open trading review/,
    });
    if (quantity === 600) expect(link?.getAttribute('href')).toBe('/trading');
    else expect(link).toBeNull();
    if (!quantity) expect(card.textContent).toContain('No eligible quantity');
  },
);

test('keeps decision cockpit candidates accessible on narrow responsive layouts', async () => {
  renderDecisionCockpit();

  expect(await screen.findByText('Decision platform')).toBeTruthy();

  await expandDecisionSummary();
  await expandDecisionCandidates();

  const candidateCard = await screen.findByTestId(
    'decision-candidate-card-600519',
  );
  const summaryGrid = screen.getByTestId('decision-summary-grid');
  const laneGrid = screen.getByTestId('decision-lane-grid');
  const tradingLink = screen.getByRole('link', {
    name: 'Open trading review: 贵州茅台 600519',
  });

  expect(summaryGrid.className).toContain('min-w-0');
  expect(laneGrid.className).toContain('min-w-0');
  expect(candidateCard.className).toContain('min-w-0');
  expect(candidateCard.className).toContain('break-words');
  expect(tradingLink.className).toContain('shrink-0');
  expect(tradingLink.className).toContain('whitespace-normal');

  for (const evidenceLine of screen.getAllByTestId('decision-evidence-line')) {
    expect(evidenceLine.className).toContain('min-w-0');
    expect(evidenceLine.textContent).toBeTruthy();
  }
});

test('directs to account-truth workspace when account-truth gate is blocked', async () => {
  const blockedAccountTruthToday = {
    ...dailyDecision,
    decision: 'review_required',
    requires_manual_confirmation: false,
    summary: {
      ...dailyDecision.summary,
      candidate_count: 0,
      ready_for_manual_confirmation_count: 0,
      workflow_tasks: [
        {
          id: 'account_truth',
          priority: 5,
          status: 'blocked',
          title: 'Account truth',
          description: 'Account truth gate blocked by degraded snapshot.',
          required_actions: [
            'manual_review_items',
            'account_truth_gate_not_pass: degraded',
          ],
          blocking_reasons: [
            'manual_review_notes',
            'account_truth_gate_not_pass: degraded',
          ],
          evidence: { gate_status: 'degraded' },
        },
      ],
    },
    candidates: [],
  } as DecisionResponse;

  renderDecisionCockpit({
    todayResponse: blockedAccountTruthToday,
    locale: 'zh',
  });

  const guide = await screen.findByTestId('decision-next-action-guide');
  expect(guide.textContent).toContain('下一步');
  expect(guide.textContent).toContain('先处理账户事实');
  expect(guide.textContent).not.toContain('人工确认已可复核');

  const accountTruthLink = within(guide).getByRole('link', {
    name: '打开账户事实：先处理账户事实',
  });
  expect(accountTruthLink.getAttribute('href')).toBe('/account-truth');

  const gateMatrix = await screen.findByTestId('decision-gate-matrix');
  expect(gateMatrix.textContent).toContain('账户事实');
  expect(gateMatrix.textContent).toContain('账户事实门禁未通过: 降级');
});

test('surfaces valuation recovery blocker and incident ref in cockpit preflight', async () => {
  const incidentRef = `sha256:${'e'.repeat(64)}`;
  renderDecisionCockpit({
    automationCockpitResponse: {
      schema_version: 'karkinos.automation_cockpit.v4',
      broker_submission_enabled: false,
      automation_status: {
        schema_version: 'karkinos.automation_status.v1',
        default_execution_mode: 'paper_shadow',
        broker_submission_enabled: false,
        manual_confirmation_required: true,
        kill_switch_enabled: false,
      },
      gateways: [],
      open_alert_count: 0,
      open_alerts: [],
      recent_runs: [],
      promotion_states: [],
      execution_reconciliation_open_items: [],
      limitations: [],
      daily_candidate_financial_preflight: {
        schema_version: 'karkinos.daily_candidate_financial_preflight.v1',
        status: 'no_action',
        run_date: '2026-11-27',
        financial_gate_status: 'blocked',
        operational_gate_status: 'pass',
        eligible_candidate_count: 0,
        eligible_to_start_manual_attempt: false,
        eligible_for_background_attempt: false,
        eligible_to_create_manual_ticket: false,
        gates: [
          { gate: 'account_truth', status: 'pass', blockers: [] },
          {
            gate: 'portfolio_valuation',
            status: 'blocked',
            blockers: ['valuation_publication_recovery_required'],
          },
          { gate: 'market_data', status: 'pass', blockers: [] },
          { gate: 'strategy', status: 'pass', blockers: [] },
          { gate: 'reviewed_fees', status: 'pass', blockers: [] },
          { gate: 'execution_closure', status: 'pass', blockers: [] },
        ],
        financial_blockers: ['valuation_publication_recovery_required'],
        operational_blockers: [],
        no_action_reasons: ['valuation_publication_recovery_required'],
        next_safe_action: 'restore_complete_portfolio_valuation_snapshot',
        operator_checklist: [],
        preflight_fingerprint: '9'.repeat(64),
        financial_readiness_scope: 'risk_and_paper_shadow_attempt_only',
        risk_evaluation_performed: false,
        paper_shadow_run_performed: false,
        manual_ticket_created: false,
        persisted_facts_only: true,
        provider_contact_performed: false,
        database_writes_performed: false,
        manual_confirmation_required: true,
        does_not_submit_broker_order: true,
        does_not_mutate_oms: true,
        does_not_mutate_production_ledger: true,
        broker_submission_enabled: false,
        authorizes_execution: false,
        changes_capital_authority: false,
        profitability_claim: 'not_established',
        limitations: [],
        valuation_recovery_incidents: [
          {
            incident_ref: incidentRef,
            quote_fetch_run_id: 'fund_nav_sync:2026-11-26T09:30:16',
            status: 'failed',
            reason: 'quote_batch_publication_failed',
            failed_at: '2026-11-26T09:30:17',
            scope: [['open_end_fund', '018125']],
          },
        ],
      },
    },
    locale: 'zh',
  });
  await openAutomationDisclosure();

  const preflight = await screen.findByTestId(
    'daily-candidate-financial-preflight',
  );
  expect(preflight.textContent).toContain('账户估值');
  expect(preflight.textContent).toContain('存在未处理的估值发布异常事故');
  const incidentNode = await screen.findByTestId(
    'daily-candidate-valuation-recovery-incidents',
  );
  expect(incidentNode.textContent).toContain(incidentRef);
});
