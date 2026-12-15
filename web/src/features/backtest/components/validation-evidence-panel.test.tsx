import { render, screen } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';

import { PreferencesProvider } from '../../../app/providers/preferences-provider';
import type { BacktestReport } from '../api';
import { ValidationEvidencePanel } from './validation-evidence-panel';

beforeEach(() => {
  window.localStorage.clear();
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

function reportWithOosStrategy(strategyId: string): BacktestReport {
  return {
    id: 1,
    created_at: '2026-06-23T09:30:00+08:00',
    config: {
      start_date: '2026-01-01',
      end_date: '2026-06-20',
      initial_cash: 10000,
      strategy: strategyId,
    },
    metrics: {
      initial_cash: 10000,
      final_equity: 10500,
      total_return: 0.05,
      annual_return: 0.1,
      sharpe: 1.2,
      sortino: 1.4,
      max_drawdown: 0.03,
      win_rate: 0.55,
      duration_days: 120,
    },
    metrics_json: {
      oos_validation: {
        strategy_id: strategyId,
        benchmark_role: 'trend_following',
        split_timestamp: '2026-03-01T00:00:00+08:00',
        validation_status: 'benchmark_passed',
        passed_benchmark: true,
        benchmark_return: 0.02,
        excess_return: 0.03,
        out_of_sample: {
          net_return: 0.05,
          fill_count: 3,
        },
        limitations: [
          'Validation evidence is not investment advice or a profitability guarantee.',
        ],
      },
    },
    equity_curve: [],
  };
}

test('shows localized strategy name before internal id in OOS evidence', () => {
  render(
    <PreferencesProvider>
      <ValidationEvidencePanel report={reportWithOosStrategy('dual_ma')} />
    </PreferencesProvider>,
  );

  expect(screen.getByText('Dual Moving Average')).toBeTruthy();
  expect(screen.getByText('Audit id')).toBeTruthy();
  expect(screen.getByText('dual_ma')).toBeTruthy();
  expect(screen.queryByText('Dual Moving Average · dual_ma')).toBeNull();
  expect(screen.getByText('Trend-following benchmark')).toBeTruthy();
  expect(screen.queryByText('trend_following')).toBeNull();
});

test('localizes OOS evidence notes for Chinese report review', () => {
  window.localStorage.setItem('karkinos.locale', 'zh');

  render(
    <PreferencesProvider>
      <ValidationEvidencePanel report={reportWithOosStrategy('dual_ma')} />
    </PreferencesProvider>,
  );

  expect(
    screen.getByText('验证证据不构成投资建议，也不保证收益。'),
  ).toBeTruthy();
  expect(
    screen.queryByText(
      'Validation evidence is not investment advice or a profitability guarantee.',
    ),
  ).toBeNull();
});

test.each(['v1', 'v2'])(
  'distinguishes recorded next-bar %s execution from historical PIT evidence',
  (version) => {
    const report = reportWithOosStrategy('dual_ma');
    report.metrics_json = {
      execution_timing: {
        policy_id: `karkinos.backtest.next_bar_close.${version}`,
        signal_basis: 'completed_bar',
        fill_basis: 'strictly_later_same_instrument_bar_close',
        availability_mode: 'historical_snapshot',
      },
    };
    const { rerender } = render(
      <PreferencesProvider>
        <ValidationEvidencePanel report={report} />
      </PreferencesProvider>,
    );
    expect(screen.getByText(/Signal after a completed bar/)).toBeTruthy();
    expect(
      screen.getByText(/not verified historical PIT performance/),
    ).toBeTruthy();

    report.metrics_json.execution_timing = null;
    rerender(
      <PreferencesProvider>
        <ValidationEvidencePanel report={report} />
      </PreferencesProvider>,
    );
    expect(screen.getByText(/Execution timing not evaluated/)).toBeTruthy();
    expect(screen.queryByText(/Signal after a completed bar/)).toBeNull();
  },
);

test('does not label an unsupported saved policy as next-bar execution', () => {
  const report = reportWithOosStrategy('dual_ma');
  report.metrics_json = {
    execution_timing: {
      policy_id: 'legacy.same_bar',
      signal_basis: 'completed_bar',
      fill_basis: 'strictly_later_same_instrument_bar_close',
      availability_mode: 'historical_snapshot',
    },
  };
  render(
    <PreferencesProvider>
      <ValidationEvidencePanel report={report} />
    </PreferencesProvider>,
  );
  expect(screen.getByText(/Execution timing not evaluated/)).toBeTruthy();
  expect(screen.queryByText(/Signal after a completed bar/)).toBeNull();
});

test('rolling windows separate mean and compounded returns without implying benchmark support', () => {
  const report = reportWithOosStrategy('dual_ma');
  report.rolling_oos = {
    fold_count: 2,
    mean_return: 0.005,
    worst_return: -0.1,
    compound_return: -0.00039,
    benchmark_return: null,
    pass_rate: null,
  };
  render(
    <PreferencesProvider>
      <ValidationEvidencePanel report={report} />
    </PreferencesProvider>,
  );
  expect(screen.getByText(/Mean window return|窗口平均收益/)).toBeTruthy();
  expect(screen.getByText(/Compounded return|连续区间复合收益/)).toBeTruthy();
  expect(screen.getByText(/Not supplied|未提供/)).toBeTruthy();
  expect(screen.getByText('-0.04%')).toBeTruthy();
});
