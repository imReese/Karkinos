import '@testing-library/jest-dom/vitest';
import { act, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { CopyContext } from '../../../shared/i18n/context';
import { PreferencesContext } from '../../../shared/preferences/context';
import { copy } from '../../../app/copy';
import { DailyTradingPlanPanel } from './daily-trading-plan-panel';
import type { DailyTradingPlanResponse } from '../api';

function TestWrapper({ children }: { children: React.ReactNode }) {
  return (
    <PreferencesContext.Provider
      value={{
        locale: 'en',
        setLocale: vi.fn(),
        theme: 'system',
        resolvedTheme: 'light',
        setTheme: vi.fn(),
      }}
    >
      <CopyContext.Provider value={copy.en}>{children}</CopyContext.Provider>
    </PreferencesContext.Provider>
  );
}

const samplePlan: DailyTradingPlanResponse = {
  account_action_recommendation: {
    schema_version: 'karkinos.decision.account_action_recommendation.v1',
    decision_date: '2026-06-12',
    status: 'manual_review_required',
    reason_codes: ['manual_confirmation_required'],
    source_action_task_ids: [],
    actions: [],
    promoted_scan: {
      run_id: 'scan',
      status: 'completed',
      input_fingerprint: null,
      output_fingerprint: null,
      selected_signal_count: 2,
    },
    account_evidence: {
      valuation_snapshot_id: 'snapshot',
      ledger_cutoff_id: 12,
      quote_set_fingerprint: 'quotes',
      valuation_status: 'complete',
      account_truth_status: 'passed',
      account_qualification_status: 'passed',
      account_positions_evaluated: true,
    },
  },
  schema_version: 'karkinos.daily_trading_plan.v1',
  plan_date: '2026-06-12',
  generated_at: '2026-06-12T09:31:00+08:00',
  source_decision: 'buy',
  conclusion_status: 'manual_confirmation_ready',
  primary_target: 'trading',
  candidate_pool_count: 2,
  manual_ready_count: 2,
  order_intent_count: 2,
  blocked_count: 0,
  available_cash: 100000,
  total_equity: 200000,
  default_execution_mode: 'manual_confirmation',
  broker_bridge_status: 'disabled',
  order_intents: [
    {
      action_id: 1,
      symbol: '600519',
      asset_class: 'stock',
      side: 'buy',
      target_weight: 0.25,
      estimated_price: 1500,
      estimated_quantity: 20,
      quantity_basis: 'target_weight_lot_rounded',
      estimated_gross_amount: 30000,
      estimated_total_fee: 15,
      estimated_net_cash_impact: -30015,
      available_cash_before: 100000,
      available_cash_after: 69985,
      cash_status: 'sufficient',
      cash_shortfall: 0,
      constraint_checks: [
        {
          id: 'trading_unit',
          status: 'pass',
          target: 'market',
        },
      ],
      position_effect: {
        current_quantity: 10,
        current_avg_cost: 1400,
        current_market_value: 15000,
        estimated_quantity_after: 30,
        estimated_avg_cost_after: 1466.67,
        cost_basis_method: 'weighted_average_preview',
      },
      fee_breakdown: {},
      risk_gate_status: 'passed',
      manual_confirmation_status: 'ready_for_manual_confirmation',
      submission_status: 'manual_confirmation_required',
      does_not_submit_broker_order: true,
      evidence_refs: [],
    },
    {
      action_id: 2,
      symbol: '000858',
      asset_class: 'stock',
      side: 'sell',
      target_weight: 0.05,
      estimated_price: 150,
      estimated_quantity: 100,
      quantity_basis: 'target_weight_lot_rounded',
      estimated_gross_amount: 15000,
      estimated_total_fee: 18,
      estimated_net_cash_impact: 14982,
      available_cash_before: 69985,
      available_cash_after: 84967,
      cash_status: 'sufficient',
      cash_shortfall: 0,
      constraint_checks: [],
      position_effect: {
        current_quantity: 200,
        current_avg_cost: 140,
        current_market_value: 30000,
        estimated_quantity_after: 100,
        estimated_avg_cost_after: 140,
        cost_basis_method: 'weighted_average_preview',
      },
      fee_breakdown: {},
      risk_gate_status: 'passed',
      manual_confirmation_status: 'ready_for_manual_confirmation',
      submission_status: 'manual_confirmation_required',
      does_not_submit_broker_order: true,
      evidence_refs: [],
    },
  ],
  blockers: [],
  limitations: [],
};

describe('DailyTradingPlanPanel', () => {
  it('renders allocation delta view with current vs target quantities, weights, and market values', () => {
    render(
      <TestWrapper>
        <DailyTradingPlanPanel
          plan={samplePlan}
          candidates={[]}
          operationsToday={undefined}
          loading={false}
          error={false}
          onRunPaperShadow={vi.fn()}
          paperShadowRunPending={false}
          paperShadowRunError={false}
        />
      </TestWrapper>,
    );

    const panel = screen.getByTestId('decision-daily-trading-plan');
    expect(panel).toBeTruthy();

    // Verify both symbols are rendered
    expect(within(panel).getAllByText(/600519/).length).toBeGreaterThan(0);
    expect(within(panel).getAllByText(/000858/).length).toBeGreaterThan(0);
    expect(within(panel).getByTestId('decision-what-if-sandbox')).toBeTruthy();

    // Verify Allocation Delta section header
    expect(
      within(panel).getAllByText(
        /Current vs target allocation|当前持仓 vs 目标调仓对比/i,
      ).length,
    ).toBeGreaterThan(0);

    // Verify quantity delta indicators
    expect(within(panel).getByText(/10 → 30/)).toBeTruthy();
    expect(within(panel).getByText(/\+20/)).toBeTruthy();
    expect(within(panel).getByText(/200 → 100/)).toBeTruthy();
    expect(within(panel).getByText(/-100/)).toBeTruthy();
  });

  it('ignores preliminary manual counts when the account quote expired', () => {
    const plan: DailyTradingPlanResponse = {
      ...samplePlan,
      account_action_recommendation: {
        ...samplePlan.account_action_recommendation!,
        status: 'blocked',
        reason_codes: ['market_quote_too_old_for_decision'],
      },
    };
    render(
      <TestWrapper>
        <DailyTradingPlanPanel
          plan={plan}
          candidates={[]}
          operationsToday={undefined}
          loading={false}
          error={false}
          onRunPaperShadow={vi.fn()}
          paperShadowRunPending={false}
          paperShadowRunError={false}
        />
      </TestWrapper>,
    );
    expect(screen.getByText(/Quotes are over five minutes old/)).toBeVisible();
    expect(screen.queryByRole('link', { name: /execution queue/i })).toBeNull();
  });

  it('removes the execution queue link at quote expiry without waiting for a refetch', () => {
    vi.useFakeTimers();
    try {
      const expiry = new Date(Date.now() + 30_000).toISOString();
      render(
        <TestWrapper>
          <DailyTradingPlanPanel
            plan={{ ...samplePlan, review_expires_at: expiry }}
            candidates={[]}
            operationsToday={undefined}
            loading={false}
            error={false}
            onRunPaperShadow={vi.fn()}
            paperShadowRunPending={false}
            paperShadowRunError={false}
          />
        </TestWrapper>,
      );

      const panel = screen.getByTestId('decision-daily-trading-plan');
      const tradingLinks = within(panel).getAllByRole('link', {
        name: /Go to execution queue|前往交易执行队列/i,
      });
      expect(tradingLinks).toHaveLength(1);
      for (const link of tradingLinks) {
        expect(link.getAttribute('href')).toBe('/trading');
      }
      act(() => {
        vi.advanceTimersByTime(30_000);
      });
      expect(
        screen.queryByRole('link', { name: /execution queue/i }),
      ).toBeNull();
      expect(
        screen.getByText(/Quotes are over five minutes old/),
      ).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });
});
