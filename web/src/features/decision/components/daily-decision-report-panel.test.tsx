import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import {
  DailyDecisionReportPanel,
  type DailyDecisionReport,
} from './daily-decision-report-panel';

const missing: DailyDecisionReport = {
  schema_version: 'karkinos.decision.daily_report.v1',
  report_date: '2026-09-23',
  status: 'missing_run',
  calendar_evidence_ref: 'market_calendar:SSE:2026:fixture',
  preparations: [],
  attempts: [],
  daily_evidence_runs: [],
  scans: [
    {
      run_id: 'scan:orphan',
      selection_change: {
        status: 'compared',
        portfolio_fields: ['available_cash'],
        changed_inputs: ['portfolio_binding'],
        equity_changed: true,
        selected: {
          count: 1,
          order_only: false,
          sample: [
            {
              symbol: '600011',
              direction: 'buy',
              change: 'removed',
              before: { allocation_quantity: 100 },
            },
          ],
        },
        raw: { count: 0, order_only: true, sample: [] },
        excluded: { count: 0, order_only: false, sample: [] },
      },
      status: 'completed',
      integrity_valid: true,
      market_date: '2026-09-22',
      selected_signal_count: 1,
      raw_signal_count: 1,
      normal_no_signal: false,
      account_blocked_buys: [],
      reason_codes: [],
    },
  ],
  candidates: [
    {
      kind: 'formal_signal',
      decision_date: '2026-09-23',
      frozen_market_date: '2026-09-22',
      symbol: '600869',
      direction: 'buy',
      scan_run_id: 'scan:orphan',
      signal_id: 41,
      action_id: 91,
      source_ref: 'scan:orphan:signal:41',
      frozen_price: 22.03,
      report_authoritative: false,
    },
  ],
  blocked_signals: [],
  blocked_signal_count: 0,
  research_previews: [
    {
      run_id: 'research:one',
      selection_id: 'selection:one',
      status: 'no_selection',
      operations: [
        {
          kind: 'research_preview',
          market_date: '2026-09-23',
          target_market_date: null,
          signal_date: '2026-09-23',
          symbol: '301251',
          operation: 'buy_candidate',
          source_ref: 'selection:one:operation:0',
          dataset_snapshot_id: 'dataset:one',
          formula_fingerprint: 'formula:one',
          frozen_price: null,
          research_only: true,
          report_authoritative: false,
        },
      ],
      research_only: true,
    },
  ],
  research_history_status: 'complete',
  authoritative_candidate_count: 0,
  reason_codes: ['promoted_scan_without_daily_attempt'],
  read_only: true,
  authorizes_execution: false,
};

const failed: DailyDecisionReport = {
  ...missing,
  report_date: '2026-09-24',
  status: 'failed',
  attempts: [
    {
      run_id: 'attempt:failed',
      status: 'failed_closed',
      failure_stage: 'portfolio_snapshot',
      failure_code: 'market_revision_conflict',
      error_type: 'PortfolioReadSnapshotRejected',
      evidence_refs: [],
    },
  ],
  scans: [],
  candidates: [],
  research_previews: [],
  reason_codes: ['market_revision_conflict'],
};

afterEach(() => vi.unstubAllGlobals());

test('shows failed and orphan days without promoting research previews', async () => {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL) =>
      new Response(
        JSON.stringify(
          String(input).split('?')[0].endsWith('/2026-09-23')
            ? {
                ...missing,
                reason_codes: [
                  'signal_selection_changed_after_quote_freeze',
                  'promoted_strategy_universe_scan:signal_selection_changed_after_quote_freeze',
                ],
                candidate_outcomes: {
                  schema_version: 'karkinos.decision.candidate_outcomes.v1',
                  ranking_review: {
                    market_date: '2026-09-22',
                    entry: '2026-09-24',
                    comparable: 18,
                    permitted: 19,
                    liquidity: {
                      entry_count: 2,
                      'T+5': { status: 'observed', net_pct: -1.18 },
                      'T+20': { status: 'pending' },
                    },
                    risk_adjusted_momentum: {
                      entry_count: 1,
                      'T+5': { status: 'observed', net_pct: 0.28 },
                      'T+20': { status: 'pending' },
                    },
                  },
                  items: [
                    {
                      source_ref: 'scan:orphan:signal:41',
                      anchor_status: 'verified',
                      observation_group: 'diagnostic',
                      decision_quote: {
                        price: '22.15',
                        timestamp: '2026-09-23T09:36:10+08:00',
                        provider: 'fixture',
                        run_id: 'test',
                        close_move_pct: 0.32,
                      },
                      anchor: {
                        receipt_fingerprint: `sha256:${'a'.repeat(64)}`,
                      },
                      horizons: {
                        'T+1': {
                          status: 'observed',
                          price_move_pct: -4.57,
                          matched_market: {
                            matched_count: 8,
                            entry_count: 10,
                            mean_move_pct: 1.25,
                          },
                          excess_pct_points: -5.82,
                          quote_cost_scenario: {
                            quantity: 100,
                            quantity_basis: 'one_lot',
                            net_move_pct: -4.99,
                            slippage_bps_per_side: 5,
                          },
                        },
                        'T+5': { status: 'pending' },
                        'T+20': { status: 'pending' },
                      },
                    },
                    {
                      source_ref: 'selection:one:operation:0',
                      anchor_status: 'unavailable',
                      anchor: null,
                      reason_code: 'research_snapshot_source_unbound',
                      horizons: {
                        'T+1': {
                          status: 'unavailable',
                          reason_code: 'research_snapshot_source_unbound',
                        },
                        'T+5': {
                          status: 'unavailable',
                          reason_code: 'research_snapshot_source_unbound',
                        },
                        'T+20': {
                          status: 'unavailable',
                          reason_code: 'research_snapshot_source_unbound',
                        },
                      },
                    },
                  ],
                  formal_authoritative_directional_hits: {
                    'T+1': {
                      observed_count: 0,
                      directional_hit_count: 0,
                      directional_hit_rate: null,
                    },
                  },
                },
              }
            : String(input).split('?')[0].endsWith('/2026-09-24')
              ? failed
              : {
                  schema_version: 'karkinos.decision.daily_report_index.v1',
                  status: 'complete',
                  reports: [failed, missing],
                  has_more: false,
                  blockers: [],
                },
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <DailyDecisionReportPanel locale="zh" />
    </QueryClientProvider>,
  );

  const panel = await screen.findByTestId('daily-decision-report-panel');
  expect(await within(panel).findByText('生成失败')).toBeTruthy();
  expect(within(panel).getByText('未形成当日报告')).toBeTruthy();
  fireEvent.click(within(panel).getByText('2026-09-24'));
  fireEvent.click(await within(panel).findByText('运行记录与核验依据'));
  expect(await within(panel).findByText(/portfolio_snapshot/)).toBeTruthy();
  fireEvent.click(within(panel).getByText('2026-09-23'));
  expect(await within(panel).findByText(/600869 · 买入/)).toBeTruthy();
  expect(within(panel).getByText(/信号未绑定当日最终报告/)).toBeTruthy();
  expect(within(panel).getByText(/301251 · buy_candidate/)).toBeTruthy();
  expect(within(panel).getByText(/研究预览 · 不构成账户买入建议/)).toBeTruthy();
  expect(await within(panel).findByText(/-4.57%/)).toBeTruthy();
  expect(within(panel).getByText(/收据已核验/)).toBeTruthy();
  expect(within(panel).getByText(/冻结报价 09:36:10/)).toBeTruthy();
  expect(within(panel).getByText(/超额 -5.82 个百分点/)).toBeTruthy();
  expect(within(panel).getByText(/报价起算扣费后 -4.99%/)).toBeTruthy();
  expect(within(panel).queryByText(/正式信号方向命中/)).toBeNull();
  expect(
    within(panel).getAllByText(/冻结报价前后扫描结果未通过一致性校验/),
  ).toHaveLength(1);
  expect(
    within(panel).getByText(/600011 · 买入 · 移出 · 100 股/),
  ).toBeVisible();
  expect(within(panel).getByText('可用现金')).toBeVisible();
  expect(within(panel).getByText(/原始信号 · 仅顺序变化/)).toBeVisible();
  expect(within(panel).queryByText('风险调整动量')).toBeNull();
  fireEvent.click(within(panel).getByRole('button', { name: /比较选股排序/ }));
  expect(await within(panel).findByText('风险调整动量')).toBeTruthy();
  expect(within(panel).getByText('+0.28%')).toBeTruthy();
  expect(within(panel).getByText('-1.18%')).toBeTruthy();
  expect(
    within(
      within(panel).getByText(/301251 · buy_candidate/).parentElement!,
    ).getAllByText(/历史研究快照未绑定行情来源/).length,
  ).toBeGreaterThan(0);
  expect(fetchMock).toHaveBeenCalledWith(
    '/api/decision/daily-reports?limit=20&offset=0&summary_only=true',
    expect.anything(),
  );
  expect(fetchMock).toHaveBeenCalledWith(
    '/api/decision/daily-reports/2026-09-23?blocked_limit=25&blocked_offset=0',
    expect.anything(),
  );
});

test('shows observed denominator beside all formal candidates and explains legacy receipts', async () => {
  const formal: DailyDecisionReport = {
    ...missing,
    report_date: '2026-09-22',
    status: 'formal_candidate',
    intraday_delivery: 'no_attempt',
    close_review: {
      as_of: '2026-09-22T16:12:00+08:00',
      limit_close_difference: '12.13',
      execution_counts: { no_linked_record: 2 },
    },
    candidates: [
      {
        ...missing.candidates[0],
        source_ref: 'scan:one:signal:41',
        report_authoritative: true,
        last_observation: {
          timestamp: '2026-09-22T10:05:00+08:00',
          price: '22.22',
          change_from_limit_pct: 1,
          provider: 'fixture',
        },
        timing: {
          status: 'paired',
          reference_kind: 'decision_freeze',
          published_at: '2026-09-22T09:37:00+08:00',
          first: {
            price: '22.10',
            timestamp: '2026-09-22T09:37:20+08:00',
            visible_at: '2026-09-22T09:37:22+08:00',
            within_limit: false,
            delay_seconds: 22,
          },
          five_minutes: {
            price: '22.02',
            timestamp: '2026-09-22T09:41:15+08:00',
            visible_at: '2026-09-22T09:41:17+08:00',
            within_limit: false,
            delay_seconds: 257,
          },
          first_within: {
            price: '22.00',
            timestamp: '2026-09-22T09:43:21+08:00',
            visible_at: '2026-09-22T09:43:23+08:00',
            within_limit: true,
            delay_seconds: 383,
          },
          within_samples: 1,
          samples: 3,
          bracketed_seconds: 0,
        },
        attribution: { fill_vs_limit: '30.00', fill_improvement_bps: 45.45 },
        account_review: {
          plan: {
            quantity: 400,
            limit_price: '22.00',
            quote_timestamp: '2026-09-22T09:36:27+08:00',
            gross_amount: '8800',
            estimated_fee: '5.24',
          },
          actual: {
            status: 'fills_linked',
            quantity: '300',
            average_price: '21.9',
            commission: '5.00',
            fill_count: 2,
          },
        },
      },
      {
        ...missing.candidates[0],
        symbol: '600667',
        source_ref: 'scan:one:signal:42',
        report_authoritative: true,
        account_review: {
          plan: {
            quantity: 100,
            limit_price: '19.00',
            gross_amount: '1900',
            estimated_fee: '5.02',
          },
          actual: { status: 'no_linked_record' },
        },
      },
    ],
    research_previews: [],
    authoritative_candidate_count: 2,
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async (input: RequestInfo | URL) =>
        new Response(
          JSON.stringify(
            String(input).split('?')[0].endsWith('/2026-09-22')
              ? {
                  ...formal,
                  candidate_outcomes: {
                    schema_version: 'karkinos.decision.candidate_outcomes.v1',
                    items: [
                      {
                        source_ref: 'scan:one:signal:41',
                        anchor_status: 'verified',
                        anchor: {
                          receipt_fingerprint: `sha256:${'a'.repeat(64)}`,
                        },
                        horizons: {
                          'T+1': { status: 'observed', price_move_pct: 2 },
                          'T+5': { status: 'pending' },
                          'T+20': { status: 'pending' },
                        },
                      },
                      {
                        source_ref: 'scan:one:signal:42',
                        anchor_status: 'unavailable',
                        anchor: null,
                        reason_code: 'historical_price_basis_unverified',
                        horizons: {
                          'T+1': {
                            status: 'unavailable',
                            reason_code: 'historical_price_basis_unverified',
                          },
                          'T+5': {
                            status: 'unavailable',
                            reason_code: 'historical_price_basis_unverified',
                          },
                          'T+20': {
                            status: 'unavailable',
                            reason_code: 'historical_price_basis_unverified',
                          },
                        },
                      },
                    ],
                    formal_authoritative_directional_hits: {
                      'T+1': {
                        observed_count: 1,
                        directional_hit_count: 1,
                        directional_hit_rate: 1,
                      },
                      'T+5': {
                        observed_count: 0,
                        directional_hit_count: 0,
                        directional_hit_rate: null,
                      },
                      'T+20': {
                        observed_count: 0,
                        directional_hit_count: 0,
                        directional_hit_rate: null,
                      },
                    },
                  },
                }
              : {
                  schema_version: 'karkinos.decision.daily_report_index.v1',
                  status: 'complete',
                  reports: [formal],
                  has_more: false,
                  blockers: [],
                },
          ),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
    ),
  );
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <DailyDecisionReportPanel locale="zh" />
    </QueryClientProvider>,
  );

  fireEvent.click(await screen.findByText('2026-09-22'));

  expect(await screen.findByText(/正式候选 2 · 已评估 1/)).toBeTruthy();
  expect(screen.getByText(/早盘限价 09:36:27 · 400 股 .*22\.00/)).toBeVisible();
  expect(screen.getByText(/部分成交 300 股 · 均价 .*21\.90/)).toBeVisible();
  expect(screen.getByText(/盘中手机提醒 · 未记录外发尝试/)).toBeVisible();
  expect(screen.getByText(/关联成交较限价的价差贡献/)).toHaveTextContent(
    /30.00/,
  );
  fireEvent.click(screen.getByText(/早盘时机 · 首次限价内 09:43:23/));
  expect(screen.getByText(/首次等待 383 秒/)).toBeVisible();
  expect(screen.getByText('09:41:17')).toBeVisible();
  expect(screen.getByText(/记录佣金 .*5\.00/)).toBeVisible();
  expect(
    screen.getByText(/发布后观察价 .*10:05.*较原限价 \+1\.00%/),
  ).toBeVisible();
  expect(screen.getByText(/自动收盘复盘 .*暂无关联记录 2/)).toBeVisible();
  expect(screen.getByText(/账户 · 暂无关联记录/)).toBeVisible();
  expect(screen.queryByText(/人工确认未操作/)).not.toBeInTheDocument();
  expect(screen.queryByText(/假设全部按限价成交/)).not.toBeInTheDocument();
  expect(screen.getByText(/正式信号方向命中 T\+1: 1\/1/)).toBeTruthy();
  expect(
    screen.getAllByText(/旧版行情收据缺少价格基准证明/).length,
  ).toBeGreaterThan(0);
});

test('scorecard separates missing evidence from losses and shows paired ranking dates on demand', async () => {
  const pending = {
    observed_count: 0,
    directional_hit_rate: null,
    directional_hit_count: 0,
    pending: 2,
    unavailable: 0,
    buy_net_count: 0,
    buy_mean_net_pct: null,
    buy_excess_count: 0,
    buy_mean_excess_pp: null,
    buy_payoff_ratio: null,
    buy_drawdown_count: 0,
    worst_buy_drawdown_pct: null,
  };
  const result = {
    status: 'complete',
    start_date: '2026-08-01',
    as_of_date: '2026-09-24',
    session_count: 40,
    sessions: {
      formal_candidate: 1,
      completed_no_signal: 2,
      blocked: 4,
      failed: 3,
      missing_run: 30,
    },
    ticket_count: 2,
    ticket_results: {
      buy: {
        tickets: 1,
        paired: 1,
        pending: 0,
        unavailable: 0,
        first_within: 0,
        five_within: 1,
        returned_after_five: 0,
        freeze_pairs: 1,
        linked_count: 1,
        fill_vs_limit: '7.80',
        modeled_count: 1,
        modeled_net: '17.80',
        modeled_gross: '23.00',
        modeled_fee: '5.20',
      },
      sell: {
        tickets: 1,
        paired: 0,
        pending: 0,
        unavailable: 1,
        first_within: 0,
        five_within: 0,
        returned_after_five: 0,
        freeze_pairs: 0,
        linked_count: 0,
        fill_vs_limit: null,
        modeled_count: 0,
        modeled_net: null,
        modeled_gross: null,
        modeled_fee: null,
      },
    },
    execution_counts: { no_linked_record: 1, partial: 1 },
    strategies: [
      {
        strategy_id: 'example',
        tickets: 2,
        sequences: {
          symbols: 1,
          starts: 1,
          entries: [],
          research_topics: [],
          groups: {
            continuation: {
              tickets: 1,
              horizons: { 'T+1': pending, 'T+5': pending, 'T+20': pending },
            },
          },
          start_horizons: {
            'T+1': {
              ...pending,
              pending: 0,
              observed_count: 1,
              directional_hit_count: 1,
              directional_hit_rate: 1,
            },
            'T+5': pending,
            'T+20': pending,
          },
        },
        horizons: {
          'T+1': {
            ...pending,
            pending: 0,
            observed_count: 2,
            directional_hit_rate: 0.5,
            directional_hit_count: 1,
            buy_mean_net_pct: -0.38,
            buy_net_count: 1,
          },
          'T+5': pending,
          'T+20': { ...pending, pending: 0, unavailable: 2 },
        },
      },
    ],
    ranking: {
      'T+5': { paired_days: 1, mean_delta_pp: 0.42 },
      'T+20': {
        paired_days: 0,
        mean_delta_pp: null,
        over_budget_days: 2,
        unavailable_days: 1,
        pending_days: 1,
      },
    },
  };
  const scoreUrl = '/api/decision/recommendation-scorecard';
  const fetchMock = vi.fn(
    async (url: RequestInfo | URL) =>
      new Response(
        JSON.stringify(
          String(url) === scoreUrl
            ? result
            : { status: 'complete', reports: [missing] },
        ),
      ),
  );
  vi.stubGlobal('fetch', fetchMock);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <DailyDecisionReportPanel locale="zh" />
    </QueryClientProvider>,
  );
  await screen.findByText('2026-09-23');
  expect(fetchMock).not.toHaveBeenCalledWith(scoreUrl, expect.anything());
  fireEvent.click(screen.getByRole('button', { name: /策略成绩单/ }));
  expect(
    await screen.findByText(
      /正式候选日 1 · 无信号 2 · 阻断 4 · 失败 3 · 无记录 30/,
    ),
  ).toBeVisible();
  expect(screen.getByText('执行时机与价差归因')).toBeVisible();
  expect(screen.getByText(/首次限价内 0 \/ 1 · 第五分钟 1 \/ 1/)).toBeVisible();
  expect(screen.getByText(/成交价差贡献 — \(0\)/)).toBeVisible();
  expect(screen.getByText(/暂无关联记录 1 · 部分成交 1/)).toBeVisible();
  expect(screen.getByText('1 / 2 · 50.0%')).toBeVisible();
  expect(screen.getByText('-0.38% (1)')).toBeVisible();
  expect(screen.getByText(/T\+5 · 1 个配对日 · \+0.42 个百分点/)).toBeVisible();
  expect(screen.getByText(/T\+20 · 0 个配对日 · 暂无到期配对/)).toBeVisible();
  expect(screen.getByText(/超预算 2 · 缺证据 1/)).toBeVisible();
  expect(screen.queryByText('0.00%')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '每段首条 1' }));
  expect(screen.getByText('1 / 1 · 100.0%')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '延续 1' }));
  expect(screen.queryByText('1 / 1 · 100.0%')).not.toBeInTheDocument();
});
