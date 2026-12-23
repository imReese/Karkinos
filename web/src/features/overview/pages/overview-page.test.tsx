import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { researchSimulationFixture } from '../../../../test-fixtures/research-simulation-fixture';
import { PreferencesProvider } from '../../../app/providers/preferences-provider';
import type {
  AccountStateResponse,
  DailyTradingPlanResponse,
  DecisionResponse,
  PublishedTicketSummary,
} from '../overview-feature-boundary';
import { OverviewPage } from './overview-page';

function accountFixture(): AccountStateResponse {
  return {
    summary: {
      total_equity: 18585.11,
      available_cash: 6979.91,
      total_deposits: 20000,
      positions_count: 1,
      unrealized_pnl: -1400,
      realized_pnl: -14.89,
      cumulative_pnl: -1414.89,
      cumulative_return: null,
      today_pnl: -314.51,
      cash_ratio: 0.376,
      latest_session_date: '2026-09-11',
    },
    snapshot: {
      cash: 6979.91,
      total_equity: 18585.11,
      total_deposits: 20000,
      positions: [
        {
          symbol: 'fixture-fund',
          display_name: '合成基金',
          asset_class: 'fund',
          instrument_type: 'open_end_fund',
          quantity: 100,
          available_qty: 100,
          frozen_qty: 0,
          avg_cost: 10,
          market_value: 900,
          latest_price: 9,
          unrealized_pnl: -100,
          realized_pnl: 0,
          commission_paid: 0,
          quote_status: 'confirmed',
          pricing_kind: 'published_nav',
          pricing_as_of: '2026-09-11',
          pricing_authority: 'authoritative',
          nav_date: '2026-09-11',
          valuation_available: true,
        },
      ],
      allocation: [
        {
          symbol: 'fixture-fund',
          name: '合成基金',
          asset_class: 'fund',
          weight: 0.048,
          value: 900,
        },
      ],
      allocation_grouped: [],
      valuation_snapshot_id: 'synthetic-snapshot',
      valuation_status: 'complete',
      ledger_cutoff_id: 42,
      ledger_fingerprint: 'synthetic-ledger',
      quote_set_fingerprint: 'synthetic-quotes',
      valuation_policy: 'synthetic-policy',
    },
    risks: [],
    next_step: 'Continue observation',
    overview: {
      market_session: {
        status: 'pre_open',
        market_date: '2026-09-14',
        calendar_verified: true,
        latest_completed_trade_date: '2026-09-11',
        expected_quote_date: '2026-09-11',
        next_trading_date: '2026-09-14',
        blockers: [],
      },
      valuation_usability: 'usable',
      pricing_as_of: '2026-09-11',
      refresh_health: { status: 'healthy', latest_attempt: null, blockers: [] },
      decision_readiness: 'blocked',
      user_attention: [],
      attention_status: 'available',
    },
  };
}

function tradingPlanFixture(): DailyTradingPlanResponse {
  return {
    schema_version: 'karkinos.decision.daily_trading_plan.v1',
    plan_date: '2026-09-14',
    generated_at: '2026-09-14T08:00:00+08:00',
    source_decision: 'no_action',
    conclusion_status: 'completed_no_action',
    primary_target: 'manual_review',
    candidate_pool_count: 0,
    manual_ready_count: 0,
    order_intent_count: 0,
    blocked_count: 0,
    available_cash: 6979.91,
    total_equity: 18585.11,
    default_execution_mode: 'manual_confirmation',
    broker_bridge_status: 'disabled',
    order_intents: [],
    blockers: [],
    account_action_recommendation: {
      schema_version: 'karkinos.decision.account_action_recommendation.v1',
      decision_date: '2026-09-14',
      status: 'no_action',
      reason_codes: ['promoted_strategy_scan_completed_without_signal'],
      source_action_task_ids: [],
      actions: [],
      promoted_scan: {
        run_id: 'scan-1',
        status: 'completed_no_signal',
        input_fingerprint: 'a'.repeat(64),
        output_fingerprint: 'b'.repeat(64),
        selected_signal_count: 0,
      },
      account_evidence: {
        valuation_snapshot_id: 'synthetic-snapshot',
        ledger_cutoff_id: 42,
        quote_set_fingerprint: 'synthetic-quotes',
        valuation_status: 'complete',
        account_truth_status: 'passed',
        account_qualification_status: 'passed',
        account_positions_evaluated: true,
      },
      read_only: true,
      manual_confirmation_required: true,
      creates_oms_order: false,
      submits_broker_order: false,
      authorizes_execution: false,
      changes_capital_authority: false,
      authority_effect: 'none',
      evidence_fingerprint: 'c'.repeat(64),
    },
    limitations: [],
  };
}

function historicalResearchFixture(): NonNullable<
  DailyTradingPlanResponse['historical_research_comparison']
> {
  return {
    status: 'recorded_pair',
    source_result_id: 801,
    anchor_result_id: 803,
    dataset_id: `sha256:${'d'.repeat(64)}`,
    start_date: '2020-01-02',
    end_date: '2026-10-16',
    instrument_count: 2,
    bar_row_count: 3000,
    corporate_action_mode: 'price_only',
    point_in_time_verified: false,
    baseline: {
      result_id: 802,
      total_return: 0.2,
      annual_return: 0.03,
      sharpe: 0.7,
      max_drawdown: 0.25,
    },
    candidate: {
      result_id: 803,
      total_return: 0.1,
      annual_return: 0.015,
      sharpe: 0.5,
      max_drawdown: 0.3,
    },
    independent_final_evaluation: false,
    authority_effect: 'none',
    forward: {
      baseline: {
        source_backtest_result_id: 802,
        status: 'recorded',
        observation_count: 2,
        qualification_assessed: false,
      },
      candidate: {
        source_backtest_result_id: 803,
        status: 'not_started',
        observation_count: 0,
        qualification_assessed: false,
      },
    },
    read_only: true,
    authorizes_execution: false,
  };
}

function decisionFixture(): DecisionResponse {
  return {
    lane: 'daily',
    decision_date: '2026-09-14',
    generated_at: '2026-09-14T08:00:00+08:00',
    decision: 'no_action',
    requires_manual_confirmation: false,
    summary: {
      candidate_count: 0,
      risk_blocked_count: 0,
      ready_for_manual_confirmation_count: 0,
      workflow_tasks: [],
    },
    candidates: [],
    no_action_reasons: [],
    limitations: [],
  };
}

const curve = [
  {
    timestamp: '2026-09-10T15:00:00+08:00',
    total: 18899.62,
    stocks: 0,
    funds: 11919.71,
    others: 0,
    cash: 6979.91,
  },
  {
    timestamp: '2026-09-11T15:00:00+08:00',
    total: 18585.11,
    stocks: 0,
    funds: 11605.2,
    others: 0,
    cash: 6979.91,
  },
];

function installFetch(
  state = accountFixture(),
  curveFailure = false,
  tradingPlan = tradingPlanFixture(),
  decision = decisionFixture(),
) {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/portfolio/state')) return Response.json(state);
    if (url.includes('/api/portfolio/equity-curve/series'))
      return curveFailure
        ? new Response('unavailable', { status: 503 })
        : Response.json(curve);
    if (url.includes('/api/decision/ticket-review'))
      return Response.json({
        decision_date: decision.decision_date,
        generation: decision.generation,
        read_only: true,
        authorizes_execution: false,
      });
    if (url.includes('/api/decision/trading-plan'))
      return Response.json(tradingPlan);
    if (url.includes('/api/portfolio/explainability'))
      return Response.json({
        timeline: [
          {
            date: '2026-09-11',
            equity: 18585.11,
            delta: -314.51,
            external_flow: 0,
            market_pnl: -314.51,
          },
        ],
        positions: [],
      });
    if (url.includes('/api/market/calendar'))
      return Response.json({
        schema_version: 'karkinos.market_calendar.v1',
        exchange: 'SSE',
        year: 2026,
        provider: 'tushare',
        status: 'available',
        trading_day_count: 242,
        closed_day_count: 123,
        source_fingerprint: 'mock-fingerprint',
        official_verification_status: 'verified',
        official_source_url: null,
        official_verified_at: null,
        official_verified_by: null,
        limitations: [],
        days: [
          {
            schema_version: 'karkinos.market_calendar.v1',
            date: '2026-09-25',
            day_type: 'holiday',
            reason_code: 'market_holiday',
            reason: '中秋节休市',
            is_trading_day: false,
          },
          {
            schema_version: 'karkinos.market_calendar.v1',
            date: '2026-10-01',
            day_type: 'holiday',
            reason_code: 'market_holiday',
            reason: '国庆节休市',
            is_trading_day: false,
          },
        ],
        updated_at: '2026-09-15T00:00:00',
      });
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', mock);
  return mock;
}

function renderPage(locale: 'en' | 'zh' = 'en') {
  window.localStorage.setItem('karkinos.locale', locale);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const result = render(
    <PreferencesProvider>
      <QueryClientProvider client={client}>
        <OverviewPage />
      </QueryClientProvider>
    </PreferencesProvider>,
  );
  return { ...result, client };
}

beforeEach(() => {
  window.localStorage.clear();
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    value: vi.fn((query: string) => ({
      matches: false,
      media: query,
      addEventListener() {},
      removeEventListener() {},
    })),
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('uses a matching reviewed plan once and revalidates it independently', async () => {
  const review = tradingPlanFixture();
  const state = Object.assign(accountFixture(), { trading_plan: review });
  const fetch = installFetch(state);
  const { client } = renderPage('zh');
  const card = await screen.findByTestId('overview-strategy-recommendation');
  await waitFor(() => expect(card).toHaveTextContent('无操作'));
  const reads = () => fetch.mock.calls.map(([url]) => String(url));
  expect(reads()).not.toContain('/api/decision/trading-plan');
  expect(client.getQueryData(['account-state'])).not.toHaveProperty(
    'trading_plan',
  );
  await act(async () => {
    await client.invalidateQueries({ queryKey: ['decision', 'trading-plan'] });
    await client.invalidateQueries({ queryKey: ['account-state'] });
  });
  expect(
    reads().filter((url) => url === '/api/decision/trading-plan'),
  ).toHaveLength(1);
  expect(reads().filter((url) => url.includes('/api/portfolio/state'))).toEqual(
    ['/api/portfolio/state?include_plan=true', '/api/portfolio/state'],
  );
});

test.each(['date', 'valuation', 'ledger', 'quotes'])(
  'rejects a mismatched bundled review by %s',
  async (field) => {
    const review = manualReviewPlanFixture();
    const evidence = review.account_action_recommendation!.account_evidence;
    if (field === 'date') review.plan_date = '2026-09-13';
    if (field === 'ledger') evidence.ledger_cutoff_id = 43;
    if (field === 'quotes') evidence.quote_set_fingerprint = 'revised-quotes';
    if (field === 'valuation') evidence.valuation_snapshot_id = 'other';
    const fetch = installFetch(
      Object.assign(accountFixture(), { trading_plan: review }),
    );
    renderPage('zh');
    const card = await screen.findByTestId('overview-strategy-recommendation');
    await waitFor(() => expect(card).toHaveTextContent('无操作'));
    expect(fetch.mock.calls.map(([url]) => String(url))).toContain(
      '/api/decision/trading-plan',
    );
    expect(card.querySelector('a[href="/trading"]')).toBeNull();
  },
);

test('an in-flight account read cannot replace a newer review', async () => {
  const fetch = installFetch();
  const original = fetch.getMockImplementation()!;
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>((finish) => {
    resolve = finish;
  });
  fetch.mockImplementation((input) =>
    String(input).includes('/api/portfolio/state') ? promise : original(input),
  );
  const { client } = renderPage('zh');
  await screen.findByTestId('overview-loading-workspace');
  await act(async () => {
    client.setQueryData(['decision', 'trading-plan'], tradingPlanFixture());
    resolve(
      Response.json({
        ...accountFixture(),
        trading_plan: manualReviewPlanFixture(),
      }),
    );
  });
  const card = await screen.findByTestId('overview-strategy-recommendation');
  await waitFor(() => expect(card).toHaveTextContent('无操作'));
  expect(card.querySelector('a[href="/trading"]')).toBeNull();
});

test('reads one coherent account projection and a separate canonical history', async () => {
  const fetch = installFetch();
  renderPage();
  await screen.findByTestId('overview-summary');
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4));
  expect(fetch.mock.calls.map(([url]) => String(url)).sort()).toEqual(
    [
      '/api/portfolio/state?include_plan=true',
      '/api/portfolio/equity-curve/series?range=all',
      '/api/decision/ticket-review',
      '/api/decision/trading-plan',
    ].sort(),
  );
  expect(screen.getByTestId('overview-total-value')).toHaveTextContent(
    '18,585.11',
  );
  expect(screen.getByTestId('overview-cumulative-pnl')).toHaveTextContent(
    '-¥1,414.89',
  );
  expect(screen.getByTestId('overview-session-pnl')).toHaveTextContent(
    '-¥314.51',
  );
  expect(
    within(screen.getByTestId('overview-summary')).getByText('¥6,979.91'),
  ).toBeVisible();
  expect(
    within(screen.getByTestId('overview-summary')).getByText('¥20,000.00'),
  ).toBeVisible();
  expect(
    within(screen.getByTestId('overview-summary')).queryByText(
      'Current Drawdown',
    ),
  ).not.toBeInTheDocument();
});

test('shows the canonical daily strategy recommendation separately from operations attention', async () => {
  installFetch();
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  expect(within(recommendation).getByText('账户级推荐')).toBeVisible();
  expect(await within(recommendation).findByText('无操作')).toBeVisible();
  expect(
    within(recommendation).getByRole('link', { name: '查看全部' }),
  ).toHaveAttribute('href', '/decision');
});

test('keeps account value and performance curve with strategy recommendation ahead of holdings without calling value history an investment return', async () => {
  installFetch();
  renderPage('en');
  const summary = await screen.findByTestId('overview-summary');
  const performance = screen.getByTestId('overview-performance-card');
  const holdings = screen.getByTestId('overview-holdings-section');
  for (const [before, after] of [
    [summary, performance],
    [performance, holdings],
  ]) {
    expect(
      before.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  }
  expect(
    within(performance).getByTestId('overview-strategy-recommendation'),
  ).toBeVisible();
  expect(screen.getByTestId('overview-value-curve-basis')).toHaveTextContent(
    'not a cash-flow-adjusted investment return',
  );
});

test.each(['zh', 'en'] as const)(
  'reads the read-only plan during closure while suppressing formal trading recommendations (%s)',
  async (locale) => {
    const state = accountFixture();
    state.overview.market_session.status = 'non_trading_day';
    state.overview.market_session.market_date = '2026-10-03';
    state.overview.market_session.next_trading_date = '2026-10-09';
    const fetch = installFetch(state);
    renderPage(locale);

    const recommendation = await screen.findByTestId(
      'overview-strategy-recommendation',
    );
    expect(recommendation).toHaveTextContent(
      locale === 'zh'
        ? '今日休市，不生成交易操作推荐'
        : 'Market closed; no trading recommendations today',
    );
    expect(recommendation).toHaveTextContent(
      locale === 'zh' ? '2026/10/09' : '10/09/2026',
    );
    expect(
      within(recommendation).getByRole('link', {
        name: locale === 'zh' ? '查看策略研究' : 'View strategy research',
      }),
    ).toHaveAttribute('href', '/ai-research');
    expect(recommendation).not.toHaveTextContent('暂不可用');
    expect(recommendation).not.toHaveTextContent('生成中');
    expect(recommendation).not.toHaveTextContent('running');
    expect(
      within(recommendation).queryByTestId('overview-recommendation-evidence'),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4));
    expect(fetch.mock.calls.map(([url]) => String(url)).sort()).toEqual(
      [
        '/api/portfolio/state?include_plan=true',
        '/api/portfolio/equity-curve/series?range=all',
        '/api/decision/ticket-review',
        '/api/decision/trading-plan',
      ].sort(),
    );
  },
);

test('shows actual account evidence blockers without inventing a missing strategy or a recommendation', async () => {
  const state = accountFixture();
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'unavailable';
  plan.account_action_recommendation!.reason_codes = [
    'full_market_daily_symbol_coverage_unverified',
    'market_quote_too_old_for_decision',
    'future_account_evidence_code',
  ];
  installFetch(state, false, plan);
  renderPage('zh');
  const reason = await screen.findByTestId(
    'overview-account-recommendation-blockers',
  );
  expect(reason).toHaveTextContent('全市场历史行情覆盖尚未核验完整');
  expect(reason).toHaveAttribute(
    'title',
    expect.stringContaining('future_account_evidence_code'),
  );
  const recommendation = screen.getByTestId('overview-strategy-recommendation');
  expect(recommendation).toHaveTextContent('报价已超过 5 分钟');
  expect(recommendation).not.toHaveTextContent('尚未配置');
  expect(
    within(recommendation).queryByTestId('overview-recommendation-item'),
  ).not.toBeInTheDocument();
});

test('does not surface cached trading actions or stale quote warnings during a verified closure', async () => {
  const state = accountFixture();
  state.overview.market_session.status = 'non_trading_day';
  installFetch(state);
  const { client } = renderPage('zh');
  await screen.findByTestId('overview-recommendation-market-closed');
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'manual_review_required';
  plan.account_action_recommendation!.reason_codes = [
    'market_quote_too_old_for_decision',
  ];
  plan.account_action_recommendation!.actions = [
    {
      action_id: 'cached-action',
      symbol: 'cached-symbol',
      display_name: '缓存买入建议',
      asset_class: 'stock',
      side: 'buy',
      target_weight: 0.1,
      estimated_quantity: 100,
      submission_status: 'manual_confirmation_required',
    },
  ];
  await act(async () => {
    client.setQueryData(['decision', 'trading-plan'], plan);
    client.setQueryData(['decision', 'ticket-review'], decisionFixture());
  });

  const recommendation = screen.getByTestId('overview-strategy-recommendation');
  expect(recommendation).toHaveTextContent('今日休市，不生成交易操作推荐');
  expect(recommendation).not.toHaveTextContent('缓存买入建议');
  expect(recommendation).not.toHaveTextContent('5 分钟');
  expect(recommendation).not.toHaveTextContent('当日生成记录');
  expect(
    within(recommendation).queryByRole('link', { name: '复核交易队列' }),
  ).not.toBeInTheDocument();
});

test.each(['non_trading_day', 'unknown', 'after_close'] as const)(
  'preserves recommendation safety checks when closure is unverified or the session is %s',
  async (status) => {
    const state = accountFixture();
    state.overview.market_session.status = status;
    state.overview.market_session.calendar_verified = status === 'after_close';
    const plan = tradingPlanFixture();
    plan.account_action_recommendation!.status = 'unavailable';
    plan.account_action_recommendation!.reason_codes = [
      'market_quote_too_old_for_decision',
    ];
    const fetch = installFetch(state, false, plan);
    renderPage('zh');

    const recommendation = await screen.findByTestId(
      'overview-strategy-recommendation',
    );
    await waitFor(() =>
      expect(recommendation).toHaveTextContent('报价已超过 5 分钟'),
    );
    expect(recommendation).toHaveTextContent('账户级推荐暂不可用');
    expect(recommendation).not.toHaveTextContent('今日休市');
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4));
  },
);

test('resumes reading recommendations when the verified session changes to a trading day', async () => {
  const state = accountFixture();
  state.overview.market_session.status = 'non_trading_day';
  const fetch = installFetch(state);
  const { client } = renderPage('zh');
  await screen.findByTestId('overview-recommendation-market-closed');
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4));

  state.overview.market_session.status = 'pre_open';
  await act(async () => {
    await client.refetchQueries({ queryKey: ['account-state'] });
  });
  const recommendation = screen.getByTestId('overview-strategy-recommendation');
  expect(await within(recommendation).findByText('无操作')).toBeVisible();
  await waitFor(() =>
    expect(
      fetch.mock.calls.filter(([url]) =>
        String(url).endsWith('/api/decision/ticket-review'),
      ),
    ).toHaveLength(2),
  );
  expect(recommendation).not.toHaveTextContent('今日休市');
  expect(fetch.mock.calls.map(([url]) => String(url))).toEqual(
    expect.arrayContaining([
      '/api/decision/ticket-review',
      '/api/decision/trading-plan',
    ]),
  );
});

test('separates failed daily generation from a stale quote for current manual review', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'unavailable';
  plan.account_action_recommendation!.reason_codes = [
    'promoted_strategy_scan_missing',
    'market_quote_too_old_for_decision',
  ];
  const decision = decisionFixture();
  decision.generation = {
    run_date: '2026-09-14',
    status: 'failed_closed',
    attempt_run_id: 'attempt-1',
    daily_evidence_run_id: null,
    scan_run_id: null,
    failure_stage: 'plan_reader',
    failure_code: 'market_revision_conflict',
  };

  installFetch(accountFixture(), false, plan, decision);
  renderPage('zh');

  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() =>
    expect(recommendation).toHaveTextContent(
      '当日生成记录：生成失败，未形成可核验日报',
    ),
  );
  expect(recommendation).toHaveTextContent(
    '报价已超过 5 分钟，请等行情更新后重新核验。',
  );
  expect(recommendation).toHaveTextContent('账户级推荐暂不可用');
});

test('does not show a prior day generation result as the current report', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.reason_codes = [
    'market_quote_too_old_for_decision',
  ];
  const decision = decisionFixture();
  decision.generation = {
    run_date: '2026-09-13',
    status: 'failed_closed',
    attempt_run_id: 'prior-attempt',
    daily_evidence_run_id: null,
    scan_run_id: null,
    failure_stage: 'plan_reader',
    failure_code: 'market_revision_conflict',
  };

  installFetch(accountFixture(), false, plan, decision);
  renderPage('zh');

  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() =>
    expect(recommendation).toHaveTextContent('当日生成记录：状态暂不可核验'),
  );
  expect(recommendation).not.toHaveTextContent('当日生成记录：生成失败');
  expect(recommendation).toHaveTextContent('报价已超过 5 分钟');
});

test('explains why today has no actionable recommendation when evidence gates block it', async () => {
  const plan = tradingPlanFixture();
  plan.conclusion_status = 'account_truth_blocked';
  plan.account_action_recommendation!.status = 'unavailable';
  plan.account_action_recommendation!.reason_codes = [
    'promoted_strategy_not_configured',
    'valuation_snapshot_not_complete',
    'market_data_not_trusted',
    'account_truth_not_fresh',
  ];
  const decision = decisionFixture();
  decision.summary.workflow_tasks = [
    {
      id: 'data_refresh',
      priority: 10,
      status: 'blocked',
      title: 'Data refresh',
      description: 'Market evidence is stale.',
      required_actions: ['refresh_or_confirm_market_data'],
      blocking_reasons: ['market_data_not_fully_live'],
    },
    {
      id: 'account_truth',
      priority: 20,
      status: 'blocked',
      title: 'Account truth',
      description: 'Account truth is stale.',
      required_actions: ['account_truth_snapshot_stale'],
      blocking_reasons: ['account_truth_snapshot_stale'],
    },
  ];

  installFetch(accountFixture(), false, plan, decision);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() =>
    expect(recommendation).toHaveTextContent('账户级推荐暂不可用'),
  );
  expect(recommendation).toHaveTextContent('账户级推荐暂不可用');
  expect(
    within(recommendation).queryByTestId('overview-decision-actions'),
  ).not.toBeInTheDocument();
});

test('shows a read-only portfolio preview when strict execution freshness is blocked', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'blocked';
  plan.account_action_recommendation!.presentation = {
    level: 'portfolio_preview',
    actions: [
      {
        action_id: null,
        symbol: 'fixture-fund',
        display_name: '合成基金',
        asset_class: 'fund',
        side: 'buy',
        target_weight: 0.12,
        estimated_quantity: null,
        submission_status: 'read_only_signal',
      },
    ],
    signal_status: 'ready',
    portfolio_preview_status: 'ready',
    manual_review_status: 'blocked',
    configuration_blockers: [],
    signal_blockers: [],
    portfolio_preview_blockers: [],
    manual_review_blockers: ['account_truth_not_fresh'],
    read_only: true,
    authorizes_execution: false,
  };
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );

  await waitFor(() => expect(recommendation).toHaveTextContent('组合预览'));
  expect(recommendation).toHaveTextContent('买入');
  expect(recommendation).toHaveTextContent('合成基金');
  expect(recommendation).toHaveTextContent('4.8%');
  expect(recommendation).toHaveTextContent('12.0%');
  expect(recommendation).toHaveTextContent(
    '刷新账户事实与行情后可进入人工复核',
  );
  expect(recommendation).not.toHaveTextContent('预计数量');
  expect(
    within(recommendation).queryByRole('link', { name: '复核交易队列' }),
  ).not.toBeInTheDocument();
});

test('shows only strategy direction when account structure is not coherent enough for sizing', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'blocked';
  plan.account_action_recommendation!.presentation = {
    level: 'signal',
    actions: [
      {
        action_id: null,
        symbol: 'fixture-fund',
        display_name: '合成基金',
        asset_class: 'fund',
        side: 'sell',
        target_weight: 0,
        estimated_quantity: 87,
        estimated_price: 5.68,
        estimated_gross_amount: 494.16,
        estimated_total_fee: 8.93,
        frozen_market_date: '2026-09-11',
        submission_status: 'read_only_signal',
      },
    ],
    signal_status: 'ready',
    portfolio_preview_status: 'blocked',
    manual_review_status: 'blocked',
    configuration_blockers: [],
    signal_blockers: [],
    portfolio_preview_blockers: ['portfolio_preview_unresolved_mismatch'],
    manual_review_blockers: ['account_truth_unresolved_mismatch'],
    read_only: true,
    authorizes_execution: false,
  };
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );

  await waitFor(() => expect(recommendation).toHaveTextContent('策略信号'));
  expect(recommendation).toHaveTextContent('卖出');
  expect(recommendation).toHaveTextContent('合成基金');
  expect(recommendation).toHaveTextContent(
    '仅有策略信号，账户尚未生成交易金额和数量。',
  );
  const signal = within(recommendation).getByTestId(
    'overview-recommendation-item-fixture-fund',
  );
  expect(within(signal).getByTestId('recommendation-price')).toHaveTextContent(
    '¥5.68',
  );
  expect(signal).not.toHaveTextContent('本次卖出估价');
  expect(signal).not.toHaveTextContent('494.16');
  expect(signal).not.toHaveTextContent('8.93');
  expect(within(signal).queryByTestId('recommendation-amount')).toBeNull();
  expect(recommendation).not.toHaveTextContent('建议仓位');
  expect(recommendation).not.toHaveTextContent('预计数量');
  expect(
    within(recommendation).queryByRole('link', { name: '复核交易队列' }),
  ).not.toBeInTheDocument();
});

test('labels missing strategy promotion as configuration readiness rather than a safety failure', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'unavailable';
  plan.account_action_recommendation!.presentation = {
    level: 'unavailable',
    actions: [],
    signal_status: 'unavailable',
    portfolio_preview_status: 'blocked',
    manual_review_status: 'blocked',
    configuration_blockers: ['promoted_strategy_not_configured'],
    signal_blockers: ['promoted_strategy_not_configured'],
    portfolio_preview_blockers: [],
    manual_review_blockers: ['promoted_strategy_not_configured'],
    read_only: true,
    authorizes_execution: false,
  };
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );

  await waitFor(() =>
    expect(recommendation).toHaveTextContent(
      '尚未配置可用于账户建议的晋级策略',
    ),
  );
  expect(recommendation).not.toHaveTextContent('账户级推荐暂不可用');
});

test('labels scan with promoted_daily_candidate_strategy_missing as configuration readiness without green indicator', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'blocked';
  plan.account_action_recommendation!.reason_codes = [
    'promoted_daily_candidate_strategy_missing',
  ];
  plan.account_action_recommendation!.presentation = {
    level: 'blocked',
    actions: [],
    signal_status: 'unavailable',
    portfolio_preview_status: 'blocked',
    manual_review_status: 'blocked',
    configuration_blockers: [
      'promoted_daily_candidate_strategy_missing',
      'promoted_strategy_not_configured',
    ],
    signal_blockers: ['promoted_daily_candidate_strategy_missing'],
    portfolio_preview_blockers: [],
    manual_review_blockers: ['promoted_daily_candidate_strategy_missing'],
    read_only: true,
    authorizes_execution: false,
  };
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );

  await waitFor(() =>
    expect(recommendation).toHaveTextContent(
      '尚未配置可用于账户建议的晋级策略',
    ),
  );
  expect(recommendation).not.toHaveTextContent('账户级推荐暂不可用');
  expect(
    recommendation.querySelector('.bg-\\[var\\(--app-success-indicator\\)\\]'),
  ).toBeNull();
});

function morningFixture(): NonNullable<
  DailyTradingPlanResponse['ticket_review']
> {
  return {
    day: '2026-09-14',
    scan_run_id: 'scan-1',
    published_at: '2026-09-14T09:37:24+08:00',
    notification_status: 'unverified',
    read_only: true,
    authorizes_execution: false,
    entries: [
      {
        symbol: '600001',
        strategy_id: 'alpha',
        action_id: 11,
        side: 'buy',
        reference_date: '2026-09-11',
        reference_close: 20.1,
        limit_price: '20.50',
        limit_quote_at: '2026-09-14T09:36:02+08:00',
        actual: { status: 'no_linked_record' },
        last_observation: {
          timestamp: '2026-09-14T02:05:10Z',
          price: '20.25',
          provider: 'fixture',
          change_from_limit_pct: -1.22,
        },
      },
    ],
  };
}

function manualReviewPlanFixture() {
  const plan = tradingPlanFixture();
  plan.conclusion_status = 'manual_confirmation_ready';
  plan.review_expires_at = new Date(Date.now() + 120_000).toISOString();
  plan.manual_ready_count = 1;
  plan.order_intent_count = 1;
  plan.account_action_recommendation!.status = 'manual_review_required';
  plan.account_action_recommendation!.actions = [
    {
      action_id: 'action-1',
      symbol: 'fixture-fund',
      display_name: '合成基金',
      asset_class: 'fund',
      side: 'buy',
      target_weight: 0.12,
      estimated_quantity: 25,
      submission_status: 'manual_confirmation_required',
    },
  ];
  return plan;
}

test('renders a read-only publication even when account state stalls and then fails', async () => {
  const fetch = installFetch();
  let finishAccount!: (response: Response) => void;
  const accountRead = new Promise<Response>((resolve) => {
    finishAccount = resolve;
  });
  fetch.mockImplementation(async (input) => {
    if (String(input).endsWith('/api/portfolio/state?include_plan=true'))
      return accountRead;
    if (String(input).endsWith('/api/decision/ticket-review'))
      return Response.json({
        decision_date: '2026-09-14',
        generation: {
          run_date: '2026-09-14',
          status: 'completed_with_candidates',
          scan_run_id: 'scan-1',
        },
        ticket_review: {
          ...morningFixture(),
          entries: morningFixture().entries.map((entry) => ({
            ...entry,
            side: 'sell' as const,
          })),
          buy_screening: {
            status: 'incomplete',
            market_date: '2026-09-11',
            strategy_count: 1,
            gaps: [{ strategy_id: 'alpha', unresolved: 3 }],
          },
        },
        read_only: true,
        authorizes_execution: false,
      } satisfies PublishedTicketSummary);
    throw new Error('Account-dependent read attempted');
  });
  const { client } = renderPage('zh');
  const early = await screen.findByTestId('overview-published-tickets');
  // A disabled plan query can still contain a previously reviewable plan.
  await act(async () => {
    client.setQueryData(
      ['decision', 'trading-plan'],
      manualReviewPlanFixture(),
    );
  });
  expect(early).not.toHaveTextContent('合成基金');
  const loading = screen.getByTestId('overview-loading-workspace');
  expect(loading).toBeVisible();
  expect(loading).not.toHaveTextContent(/[¥$€£]|\d+[,\.]\d{2}/);
  expect(screen.getByTestId('overview-performance-card')).toContainElement(
    early,
  );
  expect(screen.getByTestId('equity-curve-skeleton')).toBeVisible();
  expect(screen.queryByRole('link', { name: '复核交易队列' })).toBeNull();
  expect(early).toHaveTextContent(/只读.*2026.09.14.*暂不可人工复核/);
  expect(early).toHaveTextContent('20.50');
  expect(early).toHaveTextContent(
    /买入筛选未完成.*3 只股票数据待核实.*2026-09-11/,
  );
  expect(early).toHaveTextContent('卖');
  expect(fetch).toHaveBeenCalledTimes(2);
  await act(async () => {
    finishAccount(new Response('unavailable', { status: 503 }));
  });
  await waitFor(() =>
    expect(client.getQueryState(['account-state'])?.status).toBe('error'),
  );
  expect(early).toBeVisible();
  expect(screen.getByRole('button', { name: '重试' })).toBeVisible();
  expect(loading).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: '复核交易队列' })).toBeNull();
  await act(async () => {
    client.setQueryData(['decision', 'ticket-review'], {
      decision_date: '2026-09-15',
      generation: {
        run_date: '2026-09-15',
        status: 'completed_with_candidates',
        scan_run_id: 'scan-1',
      },
      ticket_review: morningFixture(),
      read_only: true,
      authorizes_execution: false,
    });
  });
  await waitFor(() =>
    expect(screen.queryByTestId('morning-ticket-review')).toBeNull(),
  );
});

test.each(['failed', 'blocked', 'other scan'])(
  'shows a verified ticket before account replay completes and keeps it read only when %s',
  async (outcome) => {
    const fetch = installFetch();
    const normalRead = fetch.getMockImplementation()!;
    let finishPlan!: (response: Response) => void;
    const planRead = new Promise<Response>((resolve) => {
      finishPlan = resolve;
    });
    const summary: PublishedTicketSummary = {
      decision_date: '2026-09-14',
      generation: {
        run_date: '2026-09-14',
        status: 'completed_with_candidates',
        scan_run_id: 'scan-1',
      },
      ticket_review: morningFixture(),
      notification: { type: 'console', configured: true },
      read_only: true,
      authorizes_execution: false,
    };
    fetch.mockImplementation(async (input) => {
      if (String(input).endsWith('/api/decision/ticket-review'))
        return Response.json(summary);
      if (String(input).endsWith('/api/decision/trading-plan')) return planRead;
      return normalRead(input);
    });
    renderPage('zh');
    const ticket = await screen.findByTestId('morning-ticket-review');
    expect(ticket).toHaveTextContent('20.50');
    expect(screen.getByText(/正在核验当前账户与行情/)).toBeVisible();
    expect(screen.queryByRole('link', { name: '复核交易队列' })).toBeNull();
    const plan = tradingPlanFixture();
    const recommendation = plan.account_action_recommendation!;
    if (outcome === 'other scan') {
      plan.conclusion_status = 'manual_confirmation_ready';
      plan.manual_ready_count = 1;
      plan.review_expires_at = new Date(Date.now() + 120_000).toISOString();
      recommendation.status = 'manual_review_required';
      recommendation.promoted_scan.run_id = 'other';
      recommendation.actions = [
        {
          symbol: '600001',
          action_id: 11,
          side: 'buy',
          asset_class: 'stock',
          estimated_quantity: 400,
        },
      ];
    } else {
      plan.conclusion_status = 'review_blocked';
      recommendation.status = 'blocked';
      recommendation.reason_codes = [
        'promoted_strategy_scan_current_cash_insufficient',
      ];
    }
    await act(async () => {
      finishPlan(
        outcome === 'failed'
          ? new Response('unavailable', { status: 503 })
          : Response.json(plan),
      );
    });
    await waitFor(() =>
      expect(screen.queryByText(/正在核验当前账户与行情/)).toBeNull(),
    );
    expect(screen.getByTestId('morning-ticket-review')).toBeVisible();
    expect(screen.queryByRole('link', { name: '复核交易队列' })).toBeNull();
    expect(screen.queryByText(/400 股/)).toBeNull();
    if (outcome === 'blocked')
      expect(screen.getByText(/买入组合未通过资金校验/)).toBeVisible();
    if (outcome === 'other scan')
      expect(screen.getByText(/早盘记录与当前计划不一致/)).toBeVisible();
  },
);

test('shows the published sell size and current blocker before any disclosure', async () => {
  const plan = tradingPlanFixture();
  const ticket = morningFixture();
  const entry = ticket.entries[0]!;
  entry.side = 'sell';
  entry.display_name = '合成能源';
  entry.last_observation!.within_limit = false;
  entry.last_observation!.valid_until = new Date(
    Date.now() - 1000,
  ).toISOString();
  entry.quantity = 100;
  ticket.notification_status = 'console_only';
  ticket.buy_screening = {
    status: 'incomplete',
    market_date: '2026-09-11',
    strategy_count: 1,
    gaps: [{ strategy_id: 'alpha', unresolved: 1 }],
  };
  plan.ticket_review = ticket;
  plan.notification = { type: 'console', configured: true };
  plan.conclusion_status = 'review_blocked';
  const rec = plan.account_action_recommendation!;
  rec.status = 'blocked';
  rec.reason_codes = [
    'promoted_strategy_scan_market_receipts_changed',
    'promoted_strategy_scan_current_inputs_not_replayed',
  ];
  rec.presentation = {
    level: 'signal',
    actions: [
      {
        side: 'sell',
        symbol: entry.symbol,
        asset_class: 'stock',
        strategy_id: 'alpha',
        action_id: null,
        estimated_quantity: 900,
      },
    ],
  };
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const card = await screen.findByTestId('overview-strategy-recommendation');
  const review = await within(card).findByTestId('morning-ticket-review');
  const summary = within(review).getByRole('table', { name: '早盘原计划' });
  expect(
    within(summary).getByRole('columnheader', { name: '参考价' }),
  ).toBeVisible();
  const row = within(summary).getByRole('row', { name: /合成能源/ });
  expect(row).toHaveTextContent(/卖出.*合成能源.*100 股.*20\.50/);
  expect(row).not.toHaveTextContent(/不低于|20\.10|20\.25|09:36:02/);
  expect(review).not.toHaveTextContent('900 股');
  expect(within(review).getByText(/本机日志/)).not.toBeVisible();
  await userEvent.click(within(review).getByText('价格与通知明细'));
  expect(within(review).getByText(/仅历史观察/)).toBeVisible();
  expect(
    within(review).getByRole('table', { name: '价格明细' }),
  ).toHaveTextContent(/600001.*20\.50.*09:36:02/);
  expect(review).not.toHaveTextContent('超出原限价');
  expect(within(card).getByText('当前不可确认')).toBeVisible();
  expect(within(card).getByText(/早盘扫描后行情数据有更新/)).toBeVisible();
  expect(within(review).getByText(/买入筛选未完成/)).toBeVisible();
  expect(within(card).getAllByText(/本机日志/)).toHaveLength(1);
  expect(within(card).queryByRole('link', { name: '复核交易队列' })).toBeNull();
});

test('keeps the signal close, published limit and observation separate when review is blocked', async () => {
  const plan = tradingPlanFixture();
  plan.notification = { type: 'console', configured: true };
  plan.conclusion_status = 'review_blocked';
  const recommendation = plan.account_action_recommendation!;
  recommendation.status = 'blocked';
  recommendation.reason_codes = ['market_quote_too_old_for_decision'];
  recommendation.promoted_scan.status = 'completed';
  recommendation.presentation = {
    level: 'signal',
    actions: [
      {
        action_id: null,
        symbol: '600001',
        display_name: '合成股票',
        strategy_id: 'alpha',
        side: 'buy',
        asset_class: 'stock',
        estimated_price: 20.1,
        frozen_market_date: '2026-09-11',
      },
    ],
  };
  plan.ticket_review = morningFixture();
  plan.ticket_review.entries[0]!.last_observation!.within_limit = true;
  plan.ticket_review.entries[0]!.last_observation!.valid_until = new Date(
    Date.now() + 60_000,
  ).toISOString();
  plan.blockers = [
    {
      symbol: '600001',
      action_id: 11,
      reason: 'no_buy_capacity_or_target_delta',
      target: 'portfolio',
    },
  ];
  installFetch(accountFixture(), false, plan);
  const { client } = renderPage('zh');
  const review = await screen.findByTestId('morning-ticket-review');
  expect(review).toBeVisible();
  expect(review).toHaveTextContent('当前分配 0 股');
  const summary = within(review).getByRole('table', { name: '早盘原计划' });
  expect(summary).toHaveTextContent(/买入.*合成股票.*—.*20\.50.*当前分配 0 股/);
  expect(summary).not.toHaveTextContent(/不高于|20\.10|20\.25/);
  expect(within(review).getByText('观察价')).not.toBeVisible();
  await userEvent.click(within(review).getByText('价格与通知明细'));
  expect(within(review).getByRole('table', { name: '价格明细' })).toBeVisible();
  expect(review).toHaveTextContent('在原限价内');
  expect(review).toHaveTextContent(
    /信号收盘价.*早盘限价.*观察价.*合成股票.*20\.10.*09-11.*20\.50.*09:36:02.*20\.25.*10:05:10.*-1\.22%/,
  );
  expect(review).toHaveTextContent('账户暂无关联记录');
  expect(review).toHaveTextContent('通知回执未核实');
  expect(screen.getByText(/未开启手机推送/)).toBeVisible();
  expect(screen.getByText(/报价已超过 5 分钟/)).toBeVisible();
  expect(screen.queryByRole('link', { name: '复核交易队列' })).toBeNull();
  await act(async () => {
    client.setQueryData(['decision', 'trading-plan'], {
      ...plan,
      ticket_review: { ...plan.ticket_review, scan_run_id: 'another-scan' },
    });
  });
  await waitFor(() =>
    expect(screen.queryByTestId('morning-ticket-review')).toBeNull(),
  );
  expect(screen.getByText('信号收盘价')).toBeVisible();
  expect(screen.getByText(/参考价取自/)).toBeVisible();
});

test('shows a manual-review strategy action without implying automatic execution', async () => {
  const plan = manualReviewPlanFixture();
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() => expect(recommendation).toHaveTextContent('待人工复核'));
  expect(recommendation).toHaveTextContent('账户级推荐');
  expect(recommendation).toHaveTextContent('2026/09/14');
  expect(recommendation).toHaveTextContent('买入');
  expect(recommendation).toHaveTextContent('合成基金');
  expect(recommendation).toHaveTextContent('fixture-fund');
  expect(recommendation).toHaveTextContent('4.8%');
  expect(recommendation).toHaveTextContent('12.0%');
  expect(recommendation).toHaveTextContent('预计数量');
  expect(recommendation).toHaveTextContent('25 份');
  expect(
    within(recommendation).getByRole('link', { name: '复核交易队列' }),
  ).toHaveAttribute('href', '/trading');
  expect(
    within(recommendation).getByRole('link', { name: '查看决策证据' }),
  ).toHaveAttribute('href', '/decision');
});

test.each([false, true])('buy evidence pair (%s)', async (hasPair) => {
  const plan = tradingPlanFixture();
  plan.conclusion_status = 'manual_confirmation_ready';
  plan.review_expires_at = new Date(Date.now() + 120_000).toISOString();
  plan.manual_ready_count = 1;
  plan.order_intent_count = 1;
  plan.order_intents = [
    {
      action_id: 101,
      symbol: '600519',
      asset_class: 'stock',
      side: 'buy',
      target_weight: 0.15,
      estimated_price: 1688.0,
      estimated_quantity: 100,
      quantity_basis: 'board_lot_preview',
      estimated_gross_amount: 168800.0,
      estimated_total_fee: 84.4,
      estimated_net_cash_impact: -168884.4,
      available_cash_before: 200000.0,
      available_cash_after: 31115.6,
      cash_status: 'sufficient',
      cash_shortfall: 0,
      constraint_checks: [
        { id: 'cash_buffer', status: 'passed', target: 'cash_buffer' },
        { id: 'single_symbol_weight', status: 'passed', target: 'portfolio' },
      ],
      position_effect: {
        current_quantity: 0,
        current_avg_cost: null,
        current_market_value: 0,
        estimated_quantity_after: 100,
        estimated_avg_cost_after: 1688.0,
        cost_basis_method: 'weighted_average_preview',
      },
      fee_breakdown: {},
      risk_gate_status: 'passed',
      manual_confirmation_status: 'manual_confirmation_required',
      submission_status: 'manual_confirmation_required',
      does_not_submit_broker_order: true,
      evidence_refs: [],
    },
  ];
  plan.account_action_recommendation!.status = 'manual_review_required';
  plan.account_action_recommendation!.actions = [
    {
      action_id: 101,
      symbol: '600519',
      display_name: '贵州茅台',
      strategy_id: 'ai_formula_shadow:synthetic-published',
      frozen_market_date: '2026-09-11',
      asset_class: 'stock',
      side: 'buy',
      target_weight: 0.15,
      estimated_quantity: 100,
      estimated_price: 1688.0,
      estimated_gross_amount: 168800.0,
      estimated_net_cash_impact: -168884.4,
      estimated_total_fee: 84.4,
      submission_status: 'manual_confirmation_required',
    },
  ];

  plan.account_action_recommendation!.strategy_context = {
    'ai_formula_shadow:synthetic-published': {
      strategy_id: 'ai_formula_shadow:synthetic-published',
      strategy_stage: 'paper_shadow',
      strategy_artifact_fingerprint: 'e'.repeat(64),
      saved_backtest_id: 701,
      entry_conditions: '收盘价超过已冻结的入场均线',
      exit_conditions: '收盘价跌破已冻结的退出均线',
      condition_basis: 'frozen_strategy_text',
      economic_hypothesis: '合成策略假设：趋势延续',
      risk_impact: '合成风险：震荡行情可能反复止损',
      failure_conditions: ['费用可能超过策略优势'],
      forward: {
        status: 'not_started',
        observation_count: 0,
        lifecycles: [],
        publication_count: 0,
        outcome_count: 0,
        qualification_assessed: false,
      },
      historical_comparison: null,
      read_only: true,
      authorizes_execution: false,
    },
  };

  if (hasPair) {
    plan.account_action_recommendation!.strategy_context[
      'ai_formula_shadow:synthetic-published'
    ].historical_comparison = {
      status: 'recorded_pair',
      dataset_id: `sha256:${'a'.repeat(64)}`,
      start_date: '2020-01-02',
      end_date: '2026-10-16',
      instrument_count: 40,
      bar_row_count: 34547,
      corporate_action_mode: 'price_only',
      point_in_time_verified: false,
      baseline: {
        result_id: 702,
        total_return: 0.2,
        annual_return: 0.03,
        sharpe: 0.7,
        max_drawdown: 0.25,
      },
      candidate: {
        result_id: 703,
        total_return: 0.1,
        annual_return: 0.015,
        sharpe: 0.5,
        max_drawdown: 0.3,
      },
      independent_final_evaluation: false,
      authority_effect: 'none',
    };
  }

  installFetch(accountFixture(), false, plan);
  renderPage('zh');

  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() => expect(recommendation).toHaveTextContent('待人工复核'));
  expect(recommendation).toHaveTextContent('买入');
  expect(recommendation).toHaveTextContent('贵州茅台');
  expect(recommendation).toHaveTextContent('600519');
  expect(recommendation).toHaveTextContent('本次买入估价');
  expect(recommendation).toHaveTextContent('¥1,688.00');
  expect(recommendation).toHaveTextContent('预计数量');
  expect(recommendation).toHaveTextContent('100 股');
  expect(recommendation).toHaveTextContent('预估金额');
  expect(recommendation).toHaveTextContent('¥168,800.00');
  const row = within(recommendation).getByTestId(
    'overview-recommendation-item-600519',
  );
  expect(within(row).getByTestId('recommendation-amount')).toBeVisible();
  expect(
    within(row).getByTestId('overview-recommendation-detail'),
  ).not.toBeVisible();
  await userEvent.setup().click(within(row).getByText('贵州茅台'));
  expect(
    within(row).getByTestId('overview-recommendation-detail'),
  ).toBeVisible();
  expect(recommendation).toHaveTextContent('资金变动');
  expect(recommendation).toHaveTextContent('-¥168,884.40');
  expect(recommendation).toHaveTextContent('预估费用');
  expect(recommendation).toHaveTextContent('¥84.40');
  expect(recommendation).toHaveTextContent('预估持仓');
  expect(recommendation).toHaveTextContent('0 → 100 股');
  expect(recommendation).toHaveTextContent('预估成本');
  expect(recommendation).toHaveTextContent('新建立仓');
  expect(recommendation).toHaveTextContent('风控通过');
  expect(recommendation).toHaveTextContent('现金充足');
  expect(recommendation).toHaveTextContent('账户级建议 · 待人工确认');
  expect(recommendation).toHaveTextContent('收盘价超过已冻结的入场均线');
  expect(recommendation).not.toHaveTextContent('收盘价跌破已冻结的退出均线');
  expect(recommendation).toHaveTextContent('合成策略假设：趋势延续');
  expect(recommendation).toHaveTextContent('震荡行情可能反复止损');
  expect(recommendation).toHaveTextContent('前向观测（独立）：尚未开始');
  expect(
    within(recommendation).getByRole('link', { name: '查看真实回测 #701' }),
  ).toHaveAttribute('href', '/backtest?id=701');
  if (hasPair) {
    const comparison = within(recommendation).getByTestId(
      'overview-account-historical-comparison',
    );
    expect(comparison).toHaveTextContent('历史回测对比（研究）');
    expect(comparison).toHaveTextContent('2020');
    expect(comparison).toHaveTextContent('2026');
    expect(comparison).toHaveTextContent('40 只标的');
    expect(comparison).toHaveTextContent('34,547 条行情');
    expect(comparison).toHaveTextContent('20.0%');
    expect(comparison).toHaveTextContent('10.0%');
    expect(comparison).toHaveTextContent('仅价格收益，未计现金分红');
    expect(comparison).toHaveTextContent('数据未通过历史时点核验');
    expect(comparison).toHaveTextContent('不改变策略准入');
    expect(
      within(comparison).getByRole('link', { name: 'Gen7 #702' }),
    ).toHaveAttribute('href', '/backtest?id=702');
    expect(
      within(comparison).getByRole('link', { name: '候选策略 #703' }),
    ).toHaveAttribute('href', '/backtest?id=703');
  } else {
    expect(
      within(recommendation).queryByTestId(
        'overview-account-historical-comparison',
      ),
    ).not.toBeInTheDocument();
  }
});

test.each(['zh', 'en'] as const)(
  'shows saved historical research and separate forward states without account recommendations (%s)',
  async (locale) => {
    const plan = tradingPlanFixture();
    plan.account_action_recommendation!.status = 'unavailable';
    plan.account_action_recommendation!.reason_codes = [
      'promoted_daily_candidate_strategy_missing',
    ];
    plan.historical_research_comparison = historicalResearchFixture();
    installFetch(accountFixture(), false, plan);
    renderPage(locale);

    const history = await screen.findByTestId(
      'overview-historical-research-comparison',
    );
    const recommendation = screen.getByTestId(
      'overview-strategy-recommendation',
    );
    expect(
      within(recommendation).queryByTestId('overview-recommendation-item'),
    ).not.toBeInTheDocument();
    await userEvent.click(
      within(history).getByText(
        locale === 'zh'
          ? '历史研究对比 · Gen7 与候选策略'
          : 'Historical research · Gen7 and candidate',
      ),
    );
    const table = within(history).getByRole('table');
    expect(table).toBeVisible();
    expect(
      within(table).getByRole('link', { name: 'Gen7 #802' }),
    ).toHaveAttribute('href', '/backtest?id=802');
    expect(
      within(table).getByRole('link', {
        name: locale === 'zh' ? '候选策略 #803' : 'Candidate #803',
      }),
    ).toHaveAttribute('href', '/backtest?id=803');
    expect(table).toHaveTextContent('20.0%');
    expect(table).toHaveTextContent('10.0%');
    expect(table).not.toHaveTextContent('#801');
    expect(
      within(history).getByRole('link', {
        name: locale === 'zh' ? '公式来源 #801' : 'Formula source #801',
      }),
    ).toHaveAttribute('href', '/backtest?id=801');
    const forward = within(history).getByTestId(
      'overview-historical-forward-state',
    );
    expect(forward).toHaveTextContent(
      locale === 'zh'
        ? 'Gen7 #802：已有 2 项记录，资格需另行核验'
        : 'Gen7 #802：2 recorded; qualification needs separate verification',
    );
    expect(forward).toHaveTextContent(
      locale === 'zh'
        ? '候选策略 #803：尚未开始'
        : 'Candidate #803：Not started',
    );
    expect(history).toHaveTextContent(
      locale === 'zh'
        ? '数据未通过历史时点核验'
        : 'Historical point-in-time data not verified',
    );
    expect(within(history).queryByRole('button')).not.toBeInTheDocument();
    expect(plan.account_action_recommendation!.actions).toEqual([]);
    expect(plan.order_intents).toEqual([]);
  },
);

test.each([undefined, null])(
  'omits independent history when the API has no verified pair (%s)',
  async (comparison) => {
    const plan = tradingPlanFixture();
    plan.historical_research_comparison = comparison;
    installFetch(accountFixture(), false, plan);
    renderPage('zh');
    await screen.findByText('无操作');
    expect(
      screen.queryByTestId('overview-historical-research-comparison'),
    ).not.toBeInTheDocument();
  },
);

test('keeps cached historical research inspectable during closure while hiding cached account actions', async () => {
  const state = accountFixture();
  state.overview.market_session.status = 'non_trading_day';
  const fetch = installFetch(state);
  const { client } = renderPage('zh');
  await screen.findByTestId('overview-recommendation-market-closed');
  const plan = tradingPlanFixture();
  plan.historical_research_comparison = historicalResearchFixture();
  plan.account_action_recommendation!.status = 'manual_review_required';
  plan.account_action_recommendation!.actions = [
    {
      action_id: 'cached-action',
      symbol: 'cached-symbol',
      side: 'buy',
    },
  ];
  await act(async () => {
    client.setQueryData(['decision', 'trading-plan'], plan);
  });
  const history = await screen.findByTestId(
    'overview-historical-research-comparison',
  );
  await userEvent.click(
    within(history).getByText('历史研究对比 · Gen7 与候选策略'),
  );
  expect(within(history).getByRole('table')).toBeVisible();
  const recommendation = screen.getByTestId('overview-strategy-recommendation');
  expect(recommendation).toHaveTextContent('今日休市');
  expect(recommendation).not.toHaveTextContent('cached-symbol');
  expect(
    within(recommendation).queryByTestId('overview-recommendation-item'),
  ).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(4);
});

test('keeps explicit research what-if visible during closure without publishing formal actions', async () => {
  const state = accountFixture();
  state.overview.market_session.status = 'non_trading_day';
  const plan = tradingPlanFixture();
  plan.research_simulation_preview = researchSimulationFixture();
  plan.account_action_recommendation!.status = 'manual_review_required';
  plan.account_action_recommendation!.actions = [
    {
      action_id: 'formal-only',
      symbol: 'formal-only',
      display_name: '不可展示的正式动作',
      side: 'buy',
    },
  ];
  const fetch = installFetch(state, false, plan);
  renderPage('zh');
  const preview = await screen.findByTestId(
    'overview-research-simulation-preview',
  );
  expect(preview).toHaveTextContent('合成制造');
  expect(preview).toHaveTextContent('假设买入');
  expect(
    screen.getByTestId('overview-recommendation-market-closed'),
  ).toBeVisible();
  expect(screen.queryByText('不可展示的正式动作')).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => String(url))).toContain(
    '/api/decision/trading-plan',
  );
  expect(fetch.mock.calls.map(([url]) => String(url))).not.toContain(
    '/api/decision/today',
  );
  expect(screen.queryByTestId('morning-ticket-review')).toBeNull();
});

test('loads research separately when expanded while account recommendations remain available', async () => {
  const state = accountFixture();
  state.overview.market_session.status = 'non_trading_day';
  const plan = tradingPlanFixture();
  plan.historical_research_comparison = historicalResearchFixture();
  const fetch = installFetch(state, false, plan);
  const normalRead = fetch.getMockImplementation()!;
  let finishResearch!: (response: Response) => void;
  const researchRead = new Promise<Response>((resolve) => {
    finishResearch = resolve;
  });
  fetch.mockImplementation((input) =>
    String(input).includes('/api/decision/research-simulation-preview')
      ? researchRead
      : normalRead(input),
  );
  renderPage('zh');
  const history = await screen.findByTestId(
    'overview-historical-research-comparison',
  );
  await userEvent.click(
    within(history).getByText('历史研究对比 · Gen7 与候选策略'),
  );
  expect(within(history).getByRole('table')).toBeVisible();
  expect(fetch.mock.calls.map(([url]) => String(url))).not.toContain(
    '/api/decision/research-simulation-preview',
  );
  const section = await screen.findByTestId(
    'overview-research-simulation-details',
  );
  await userEvent.click(within(section).getByText('账户研究／模拟预览'));
  expect(await within(section).findByRole('status')).toHaveTextContent(
    '正在核验研究数据',
  );
  expect(
    screen.getByTestId('overview-recommendation-market-closed'),
  ).toBeVisible();
  expect(
    screen.getByTestId('overview-historical-research-comparison'),
  ).toBeVisible();
  await act(async () => {
    finishResearch(Response.json(researchSimulationFixture()));
  });
  expect(
    await screen.findByTestId('overview-research-simulation-preview'),
  ).toHaveTextContent('合成制造');
});

test('displays detailed sell recommendation with sell price and net cash inflow', async () => {
  const plan = tradingPlanFixture();
  plan.conclusion_status = 'manual_confirmation_ready';
  plan.review_expires_at = new Date(Date.now() + 120_000).toISOString();
  plan.manual_ready_count = 1;
  plan.order_intent_count = 1;
  plan.order_intents = [
    {
      action_id: 102,
      symbol: 'fixture-fund',
      asset_class: 'fund',
      side: 'sell',
      target_weight: 0.0,
      estimated_price: 2.5,
      estimated_quantity: 1000,
      quantity_basis: 'full_exit',
      estimated_gross_amount: 2500.0,
      estimated_total_fee: 2.5,
      estimated_net_cash_impact: 2497.5,
      available_cash_before: 5000.0,
      available_cash_after: 7497.5,
      cash_status: 'sufficient',
      cash_shortfall: 0,
      constraint_checks: [],
      position_effect: {
        current_quantity: 1000,
        current_avg_cost: 2.0,
        current_market_value: 2500.0,
        estimated_quantity_after: 0,
        estimated_avg_cost_after: null,
        cost_basis_method: 'sell_reduces_position_preview',
      },
      fee_breakdown: {},
      risk_gate_status: 'passed',
      manual_confirmation_status: 'manual_confirmation_required',
      submission_status: 'manual_confirmation_required',
      does_not_submit_broker_order: true,
      evidence_refs: [],
    },
  ];
  plan.account_action_recommendation!.status = 'manual_review_required';
  plan.account_action_recommendation!.actions = [
    {
      action_id: 102,
      symbol: 'fixture-fund',
      display_name: '合成基金',
      asset_class: 'fund',
      side: 'sell',
      target_weight: 0.0,
      estimated_quantity: 1000,
      estimated_price: 2.5,
      submission_status: 'manual_confirmation_required',
    },
  ];

  // A separate order on the same ticker must never supply this sale's amount.
  plan.order_intents.unshift({
    ...plan.order_intents[0],
    action_id: 101,
    side: 'buy',
    estimated_price: 88,
    estimated_gross_amount: 88000,
  });
  installFetch(accountFixture(), false, plan);
  renderPage('zh');

  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() => expect(recommendation).toHaveTextContent('待人工复核'));
  expect(recommendation).toHaveTextContent('卖出');
  expect(recommendation).toHaveTextContent('合成基金');
  expect(recommendation).toHaveTextContent('本次卖出估价');
  expect(recommendation).toHaveTextContent('¥2.50');
  expect(recommendation).toHaveTextContent('预计数量');
  expect(recommendation).toHaveTextContent('1,000 份');
  expect(recommendation).toHaveTextContent('预估金额');
  expect(recommendation).toHaveTextContent('¥2,500.00');
  const sell = within(recommendation).getByTestId(
    'overview-recommendation-item-fixture-fund',
  );
  expect(within(sell).getByTestId('recommendation-amount')).toHaveTextContent(
    '¥2,500.00',
  );
  expect(sell).not.toHaveTextContent('¥88,000.00');
  await userEvent.setup().click(within(sell).getByText('合成基金'));
  expect(recommendation).toHaveTextContent('资金变动');
  expect(recommendation).toHaveTextContent('+¥2,497.50');
  expect(recommendation).toHaveTextContent('预估费用');
  expect(recommendation).toHaveTextContent('¥2.50');
  expect(recommendation).toHaveTextContent('预估持仓');
  expect(recommendation).toHaveTextContent('1,000 → 0 份');
});

test('never surfaces blocked recommendation actions as buy or sell operations', async () => {
  const plan = tradingPlanFixture();
  plan.account_action_recommendation!.status = 'blocked';
  plan.account_action_recommendation!.actions = [
    {
      action_id: 'blocked-action',
      symbol: 'fixture-fund',
      display_name: '合成基金',
      asset_class: 'fund',
      side: 'sell',
      target_weight: 0,
      estimated_quantity: 100,
      submission_status: 'blocked_by_market_data',
    },
  ];
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() =>
    expect(recommendation).toHaveTextContent('账户级推荐暂不可用'),
  );
  expect(
    within(recommendation).queryByTestId('overview-decision-actions'),
  ).not.toBeInTheDocument();
  expect(recommendation).not.toHaveTextContent('卖出');
});

test('verified non-trading-day state stays compact when there is nothing to do', async () => {
  const state = accountFixture();
  state.overview.market_session.status = 'non_trading_day';
  installFetch(state);
  renderPage();
  await screen.findByTestId('overview-summary');
  expect(screen.queryByTestId('overview-today-queue')).not.toBeInTheDocument();
  expect(screen.queryByTestId('overview-data-status')).not.toBeInTheDocument();
  expect(screen.queryByTestId('overview-data-trust')).not.toBeInTheDocument();
});

test('a later failed refresh does not crowd a usable overview with diagnostics', async () => {
  const state = accountFixture();
  state.overview.refresh_health = {
    status: 'degraded',
    latest_attempt: {
      status: 'failed',
      updated_at: '2026-09-12T09:00:00+08:00',
    },
    blockers: ['synthetic-provider-error'],
  };
  installFetch(state);
  renderPage();
  expect(await screen.findByTestId('overview-summary')).toBeVisible();
  expect(screen.queryByTestId('overview-data-details')).not.toBeInTheDocument();
  expect(
    screen.queryByText('synthetic-provider-error'),
  ).not.toBeInTheDocument();
});

test.each(['degraded', 'unavailable'] as const)(
  'keeps %s valuation diagnostics out of the overview body',
  async (status) => {
    const state = accountFixture();
    state.overview.valuation_usability = status;
    state.overview.pricing_as_of = '2026-09-10';
    installFetch(state);
    renderPage();
    expect(await screen.findByTestId('overview-summary')).toBeVisible();
    expect(
      screen.queryByTestId('overview-data-status'),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId('overview-data-trust')).not.toBeInTheDocument();
  },
);

test('keeps fund pricing evidence out of overview while preserving holding drill-down', async () => {
  const state = accountFixture();
  state.snapshot.positions[0].quote_status = 'cached';
  installFetch(state);
  renderPage();
  await screen.findByTestId('overview-summary');
  expect(
    screen.queryByTestId('position-pricing-fixture-fund'),
  ).not.toBeInTheDocument();
  expect(screen.queryByText('Live quote')).not.toBeInTheDocument();
  expect(screen.queryByText(/27h|Cached quote/)).not.toBeInTheDocument();
  expect(screen.getAllByRole('link', { name: /合成基金/ })[0]).toHaveAttribute(
    'href',
    '/portfolio/fixture-fund',
  );
});

test.each(['estimated_nav', 'nav_pending'] as const)(
  'keeps fund %s diagnostics out of overview holdings',
  async (kind) => {
    const state = accountFixture();
    state.snapshot.positions[0].pricing_kind = kind;
    state.snapshot.positions[0].pricing_authority = 'non_authoritative';
    installFetch(state);
    renderPage();
    await screen.findByTestId('overview-summary');
    expect(
      screen.queryByTestId('position-pricing-fixture-fund'),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId('overview-holdings-section')).toBeVisible();
  },
);

test('attention unavailable cannot masquerade as zero actions', async () => {
  const state = accountFixture();
  state.overview.attention_status = 'unavailable';
  installFetch(state);
  renderPage();
  const queue = await screen.findByTestId('overview-today-queue');
  expect(within(queue).getByText('To-do status unavailable')).toBeVisible();
  expect(within(queue).queryByText('0')).not.toBeInTheDocument();
  expect(
    within(queue).queryByText('No items need your attention today.'),
  ).not.toBeInTheDocument();
});

test('renders canonical deduplicated actions without rebuilding downstream blockers', async () => {
  const state = accountFixture();
  state.overview.user_attention = [
    {
      schema_version: 'karkinos.operations_attention_item.v1',
      subsystem_id: 'market_data',
      status: 'blocked',
      target: 'market',
      evidence: { status: 'stale', observed_at: null },
      next_action: 'review_current_holding_market_evidence',
      resolution_condition: 'new_complete_market_evidence_required',
      task_fingerprint: 'one-root-cause',
      manual_acknowledgement_clears_status: false,
      read_only_projection: true,
      provider_contacted: false,
      database_writes_performed: false,
      authorizes_execution: false,
    },
  ];
  installFetch(state);
  renderPage();
  const queue = await screen.findByTestId('overview-today-queue');
  expect(within(queue).getByText('1')).toBeVisible();
  expect(within(queue).getAllByRole('link')).toHaveLength(1);
  expect(within(queue).getByRole('link')).toHaveAttribute('href', '/market');
  expect(queue).not.toHaveTextContent('authorizes_execution');
});

test('a failed equity widget preserves the account canvas and holdings', async () => {
  installFetch(accountFixture(), true);
  renderPage();
  await screen.findByText(/Failed to load equity curve/);
  expect(screen.getByTestId('overview-total-value')).toHaveTextContent(
    '18,585.11',
  );
  expect(screen.getByTestId('overview-holdings-section')).toBeVisible();
});

test('a failed account refresh retains the prior coherent financial view', async () => {
  const mock = installFetch();
  const { client } = renderPage();
  await screen.findByTestId('overview-summary');
  mock.mockImplementation(
    async () => new Response('unavailable', { status: 503 }),
  );
  await act(async () => {
    await client.refetchQueries({ queryKey: ['account-state'] });
  });
  expect(screen.getByTestId('overview-total-value')).toHaveTextContent(
    '18,585.11',
  );
  expect(screen.queryByTestId('overview-data-details')).not.toBeInTheDocument();
});

test('range control requests only a supported canonical series range', async () => {
  const mock = installFetch();
  renderPage();
  await screen.findByTestId('equity-range-controls');
  await userEvent.click(screen.getByRole('button', { name: /6M/ }));
  await waitFor(() =>
    expect(mock).toHaveBeenCalledWith(
      '/api/portfolio/equity-curve/series?range=6m',
      expect.anything(),
    ),
  );
});

test('calendar-year control requests year-to-date history from January 1', async () => {
  const mock = installFetch();
  renderPage('zh');
  await screen.findByTestId('equity-range-controls');
  await userEvent.click(screen.getByRole('button', { name: /今年/ }));
  await waitFor(() =>
    expect(mock).toHaveBeenCalledWith(
      '/api/portfolio/equity-curve/series?range=ytd',
      expect.anything(),
    ),
  );
});

test('Chinese presentation keeps zero-action state compact', async () => {
  installFetch();
  renderPage('zh');
  expect(
    await screen.findByRole('heading', { name: '投资总览' }),
  ).toBeVisible();
  await screen.findByTestId('overview-summary');
  expect(screen.queryByTestId('overview-today-queue')).not.toBeInTheDocument();
  expect(
    screen.queryByTestId('position-pricing-fixture-fund'),
  ).not.toBeInTheDocument();
});

test('keeps valuation coverage diagnostics in drill-down pages instead of overview', async () => {
  const state = accountFixture();
  state.snapshot.valuation_status = 'degraded';
  state.overview.valuation_usability = 'degraded';
  installFetch(state);
  renderPage('zh');
  expect(await screen.findByTestId('overview-summary')).toBeVisible();
  expect(
    screen.queryByTestId('overview-valuation-coverage'),
  ).not.toBeInTheDocument();
});

test.each(['missing', 'conflicting', 'unknown'] as const)(
  'preserves %s price authority as explicit unverified evidence',
  async (authority) => {
    const state = accountFixture();
    state.snapshot.positions[0].pricing_authority = authority;
    state.overview.valuation_usability = 'unavailable';
    state.summary.total_equity = null;
    installFetch(state);
    renderPage();
    expect(await screen.findByTestId('overview-total-value')).toHaveTextContent(
      'Awaiting valuation',
    );
    expect(
      screen.queryByTestId('position-pricing-fixture-fund'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId('overview-data-status'),
    ).not.toBeInTheDocument();
  },
);

test('shows a dated reference amount for overdue published fund NAV', async () => {
  const state = accountFixture();
  state.summary.total_equity = null;
  state.summary.indicative_total_equity = 18585.11;
  state.summary.indicative_fund_nav_date = '2026-09-21';
  state.summary.cumulative_pnl = null;
  state.snapshot.valuation_status = 'degraded';
  state.overview.valuation_usability = 'degraded';
  installFetch(state);
  renderPage('zh');

  expect(await screen.findByTestId('overview-total-value')).toHaveTextContent(
    '18,585.11',
  );
  expect(screen.getByTestId('overview-total-value-note')).toHaveTextContent(
    '参考估值 · 基金净值截至 2026-09-21',
  );
  expect(screen.getByTestId('overview-cumulative-pnl')).toHaveTextContent(
    '待估值',
  );
});

test('shows an indicative reference amount when quotes are pending update', async () => {
  const state = accountFixture();
  state.summary.total_equity = null;
  state.summary.indicative_total_equity = 18585.11;
  state.summary.indicative_fund_nav_date = null;
  state.summary.cumulative_pnl = null;
  state.snapshot.valuation_status = 'degraded';
  state.overview.valuation_usability = 'degraded';
  installFetch(state);
  renderPage('zh');

  expect(await screen.findByTestId('overview-total-value')).toHaveTextContent(
    '18,585.11',
  );
  expect(screen.getByTestId('overview-total-value-note')).toHaveTextContent(
    '参考估值 · 行情待更新',
  );
  expect(screen.getByTestId('overview-cumulative-pnl')).toHaveTextContent(
    '待估值',
  );
});

test('stock closing-price metadata stays out of the overview headline', async () => {
  const state = accountFixture();
  state.snapshot.positions[0] = {
    ...state.snapshot.positions[0],
    asset_class: 'stock',
    instrument_type: 'stock',
    pricing_kind: 'session_close',
  };
  installFetch(state);
  renderPage('zh');
  expect(await screen.findByTestId('overview-summary')).toBeVisible();
  expect(screen.queryByTestId('overview-data-status')).not.toBeInTheDocument();
});

test('usable authoritative fund NAV stays published when live-decision quote freshness is blocked', async () => {
  const state = accountFixture();
  state.snapshot.positions[0].quote_status = 'stale';
  state.snapshot.positions[0].stale_reason =
    'quote_older_than_expected_session';
  state.snapshot.positions[0].valuation_available = true;
  state.overview.decision_readiness = 'blocked';
  installFetch(state);
  renderPage();
  await screen.findByTestId('overview-summary');
  expect(
    screen.queryByTestId('position-pricing-fixture-fund'),
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId('overview-data-status')).not.toBeInTheDocument();
});

test('known valuation repair remains actionable when unrelated Operations evidence is unavailable', async () => {
  const state = accountFixture();
  state.overview.user_attention = [
    {
      schema_version: 'karkinos.operations_attention_item.v1',
      subsystem_id: 'market_data',
      status: 'blocked',
      target: 'market',
      evidence: { status: 'stale', observed_at: null },
      next_action: 'review_current_holding_market_evidence',
      resolution_condition: 'new_complete_market_evidence_required',
      task_fingerprint: 'one-root-cause',
      manual_acknowledgement_clears_status: false,
      read_only_projection: true,
      provider_contacted: false,
      database_writes_performed: false,
      authorizes_execution: false,
    },
  ];
  state.overview.attention_status = 'unavailable';
  installFetch(state);
  renderPage();
  const queue = await screen.findByTestId('overview-today-queue');
  expect(within(queue).getByText('--')).toBeVisible();
  expect(within(queue).getByText('To-do status unavailable')).toBeVisible();
  expect(within(queue).getAllByRole('link')).toHaveLength(2);
  expect(
    within(queue).getByRole('link', {
      name: 'Review current holding prices and NAV',
    }),
  ).toHaveAttribute('href', '/market');
  expect(queue).not.toHaveTextContent('authorizes_execution');
});

test('shows previous-session performance contributors from canonical account state', async () => {
  const state = accountFixture();
  state.summary.today_contributors = [
    {
      symbol: 'fixture-fund',
      display_name: '合成基金',
      asset_class: 'fund',
      today_change: -314.51,
    },
  ];
  installFetch(state);
  renderPage('zh');
  const drivers = await screen.findByTestId('overview-performance-drivers');
  expect(drivers).toHaveTextContent('合成基金');
  expect(drivers).toHaveTextContent('-¥314.51');
  expect(within(drivers).getByLabelText('收益率暂不可用')).toHaveTextContent(
    '—',
  );
  expect(drivers).toHaveTextContent('该交易日暂无正向持仓收益贡献。');
  expect(screen.getByTestId('overview-today-digest')).toHaveTextContent(
    '2026/09/11',
  );
});

test.each(['zh', 'en'] as const)(
  'keeps position P&L and return paired in ranked contribution groups (%s)',
  async (locale) => {
    const state = accountFixture();
    state.summary.today_contributors = [
      {
        symbol: 'gain-small',
        display_name: 'Small gain',
        asset_class: 'fund',
        today_change: 7.89,
        today_change_pct: 0.009,
      },
      {
        symbol: 'loss',
        display_name: 'Loss',
        asset_class: 'stock',
        today_change: -2,
        today_change_pct: -0.015,
      },
      {
        symbol: 'gain-large',
        display_name: 'Large gain',
        asset_class: 'stock',
        today_change: 72,
        today_change_pct: 0.008,
      },
      {
        symbol: 'gain-third',
        display_name: 'Third gain',
        asset_class: 'stock',
        today_change: 5,
        today_change_pct: 0.006,
      },
      {
        symbol: 'loss-small',
        display_name: 'Small loss',
        asset_class: 'fund',
        today_change: -1.5,
        today_change_pct: -0.001,
      },
    ];
    installFetch(state);
    renderPage(locale);
    const digest = await screen.findByTestId('overview-today-digest');
    const [gains, drags] = within(digest).getAllByRole('list');
    const rows = within(gains).getAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('Large gain');
    expect(rows[0]).toHaveTextContent('+¥72.00');
    expect(rows[0]).toHaveTextContent('+0.8%');
    expect(rows[1]).toHaveTextContent('Small gain');
    expect(rows[1]).toHaveTextContent('+¥7.89');
    expect(rows[1]).toHaveTextContent('+0.9%');
    expect(rows).toHaveLength(3);
    expect(rows[2]).toHaveTextContent('Third gain');
    expect(within(drags).getAllByRole('listitem')).toHaveLength(2);
    expect(drags).toHaveTextContent('-¥2.00');
    expect(drags).toHaveTextContent('-1.5%');
    expect(drags).toHaveTextContent('Small loss');
    expect(drags).toHaveTextContent('-¥1.50');
    expect(within(rows[0]).getByRole('link')).toHaveAttribute(
      'href',
      '/portfolio/gain-large',
    );
    expect(digest).toHaveTextContent(
      locale === 'zh' ? '持仓收益率' : 'Position return',
    );
  },
);

test.each(['zh', 'en'] as const)(
  'explains when the session has no negative contribution (%s)',
  async (locale) => {
    const state = accountFixture();
    state.summary.today_contributors = [
      {
        symbol: 'gain',
        display_name: 'Positive driver',
        asset_class: 'stock',
        today_change: 72,
        today_change_pct: 0.008,
      },
    ];
    installFetch(state);
    renderPage(locale);
    const digest = await screen.findByTestId('overview-today-digest');
    expect(digest).toHaveTextContent(
      locale === 'zh'
        ? '该交易日暂无负向持仓收益贡献。'
        : 'No negative position contribution in this session.',
    );
    expect(digest).toHaveTextContent(
      locale === 'zh'
        ? '正向、负向各展示最多 3 项'
        : 'Up to three positive and three negative contributions',
    );
    expect(within(digest).getAllByRole('list')).toHaveLength(1);
  },
);

test('toggles between equity curve and return calendar views', async () => {
  const fetchMock = installFetch();
  const user = userEvent.setup();
  renderPage('zh');

  expect(
    await screen.findByTestId('equity-range-controls'),
  ).toBeInTheDocument();
  expect(screen.queryByTestId('return-calendar-card')).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([url]) =>
      String(url).includes('/api/portfolio/explainability'),
    ),
  ).toBe(false);

  const calendarTab = screen.getByRole('tab', { name: '收益日历' });
  await user.click(calendarTab);

  expect(await screen.findByTestId('return-calendar-card')).toBeInTheDocument();
  expect(screen.queryByTestId('equity-range-controls')).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([url]) =>
      String(url).includes('/api/portfolio/explainability'),
    ),
  ).toBe(true);
  expect(
    fetchMock.mock.calls.some(([url]) =>
      String(url).includes('/api/market/calendar'),
    ),
  ).toBe(true);

  const curveTab = screen.getByRole('tab', { name: '资产余额' });
  await user.click(curveTab);

  expect(
    await screen.findByTestId('equity-range-controls'),
  ).toBeInTheDocument();
  expect(screen.queryByTestId('return-calendar-card')).not.toBeInTheDocument();
});

test('renders detailed strategy recommendation with buy and sell prices', async () => {
  const plan = tradingPlanFixture();
  plan.conclusion_status = 'manual_confirmation_ready';
  plan.review_expires_at = new Date(Date.now() + 120_000).toISOString();
  plan.manual_ready_count = 1;
  plan.account_action_recommendation = {
    schema_version: 'karkinos.decision.account_action_recommendation.v1',
    decision_date: '2026-09-14',
    status: 'manual_review_required',
    reason_codes: ['strategy_action_ready'],
    source_action_task_ids: [],
    actions: [
      {
        action_id: 'act-1',
        symbol: '600519',
        symbol_name: '贵州茅台',
        asset_class: 'stock',
        side: 'buy',
        target_allocation: 0.15,
        target_quantity: 100,
        target_amount: 180050,
        target_price: 1800.5,
        estimated_execution_price: 1800.5,
        limit_price: 1805.0,
        current_quantity: 0,
        post_trade_quantity: 100,
        estimated_net_amount: -180050,
        estimated_commission: 27.01,
        estimated_stamp_duty: 0,
        estimated_total_cost: 27.01,
        reason: 'trend_continuation',
      },
    ],
    promoted_scan: {
      run_id: 'scan-1',
      status: 'completed_with_signals',
      input_fingerprint: 'a'.repeat(64),
      output_fingerprint: 'b'.repeat(64),
      selected_signal_count: 1,
    },
    account_evidence: {
      valuation_snapshot_id: 'synthetic-snapshot',
      ledger_cutoff_id: 42,
      quote_set_fingerprint: 'synthetic-quotes',
      valuation_status: 'complete',
      account_truth_status: 'passed',
      account_qualification_status: 'passed',
      account_positions_evaluated: true,
    },
    presentation: {
      level: 'manual_review',
      actions: [
        {
          action_id: 'act-1',
          symbol: '600519',
          symbol_name: '贵州茅台',
          side: 'buy',
          target_allocation: 0.15,
          target_quantity: 100,
          target_amount: 180050,
          target_price: 1800.5,
          estimated_execution_price: 1800.5,
          limit_price: 1805.0,
          current_quantity: 0,
          post_trade_quantity: 100,
          estimated_net_amount: -180050,
          estimated_commission: 27.01,
          estimated_stamp_duty: 0,
          estimated_total_cost: 27.01,
          reason: 'trend_continuation',
        },
      ],
      blockers: [],
      warnings: [],
    },
    read_only: true,
    manual_confirmation_required: true,
    creates_oms_order: false,
    submits_broker_order: false,
    authorizes_execution: false,
    execution_blocked: false,
    blockers: [],
    limitations: [],
  };
  installFetch(accountFixture(), false, plan);
  renderPage('zh');

  const recommendation = await screen.findByTestId(
    'overview-strategy-recommendation',
  );
  await waitFor(() => expect(recommendation).toHaveTextContent('待人工复核'));

  expect(recommendation).toHaveTextContent('贵州茅台');
  expect(recommendation).toHaveTextContent('本次买入估价');
  expect(recommendation).toHaveTextContent('¥1,800.50');
  const stock = within(recommendation).getByTestId(
    'overview-recommendation-item-600519',
  );
  expect(within(stock).getByText('买入')).toBeVisible();
  expect(stock).not.toHaveTextContent('建议买入价');
  expect(stock).not.toHaveTextContent('¥1,805.00');
  expect(recommendation).toHaveTextContent('100 股');
  expect(recommendation).toHaveTextContent('¥180,050.00');
});

test('keeps a missing historical drawdown distinct from zero in overview', async () => {
  const state = accountFixture();
  state.summary.current_drawdown = null;
  installFetch(state);
  renderPage('zh');

  const riskSection = await screen.findByTestId('overview-allocation-risk');
  expect(within(riskSection).queryByText('当前回撤')).toBeNull();
  expect(within(riskSection).queryByText('0.00%')).toBeNull();
});

test('does not treat an expired or degraded valuation as a complete valuation in overview', async () => {
  const state = accountFixture();
  state.summary.total_equity = null;
  state.summary.indicative_total_equity = 18585.11;
  state.summary.indicative_fund_nav_date = '2026-09-21';
  state.summary.today_pnl = null;
  state.summary.cumulative_pnl = null;
  state.snapshot.valuation_status = 'degraded';
  state.overview.valuation_usability = 'degraded';
  installFetch(state);
  renderPage('zh');

  const summarySection = await screen.findByTestId('overview-summary');
  expect(
    within(summarySection).getByTestId('overview-total-value-note'),
  ).toHaveTextContent('参考估值 · 基金净值截至 2026-09-21');
  expect(
    within(summarySection).getByTestId('overview-session-pnl'),
  ).toHaveTextContent('待估值');
  expect(
    within(summarySection).getByTestId('overview-cumulative-pnl'),
  ).toHaveTextContent('待估值');
  expect(within(summarySection).queryByText('Evidence complete')).toBeNull();
});

test('daily diagnostics loads on demand and separates service status from blocked decisions', async () => {
  const base = installFetch();
  const user = userEvent.setup();
  const url = '/api/operations/daily-diagnostics';
  const calls = vi.fn(async (input: RequestInfo | URL) =>
    String(input) === url
      ? Response.json({
          as_of: '2026-12-14T04:00:00Z',
          runtime: { status: 'ready' },
          account: { status: 'ready' },
          daily_bars: {
            status: 'ready',
            trade_date: '2026-12-11',
            row_count: 5579,
            provider: 'fixture',
          },
          receipt_inventory: {
            status: 'available',
            ranges: [
              {
                provider_name: 'fixture',
                first_day: '2025-01-02',
                last_day: '2025-12-31',
                sessions: 243,
                min_rows: 158,
                max_rows: 166,
              },
            ],
          },
          research_inventory: {
            status: 'available',
            ranges: [
              {
                first_day: '2025-01-02',
                last_day: '2025-12-31',
                instruments: 5247,
                dataset_id: 'example',
              },
            ],
          },
          history: {
            status: 'blocked',
            uncovered: 120,
            latest_uncovered: 3,
            missing_exchanges: ['BSE'],
            halted: 80,
            archived_halts: 71,
            exchange_halts: 9,
            no_transactions: 4,
            unverified: 110,
            missing_bars: 8,
            conflicts: 2,
            session_status: {
              primary: 'access_denied',
              verification: 'degraded',
              code: '10001011',
              market_unresolved_count: 3,
              market_unresolved_symbols: ['600001', '600002', '600003'],
              unresolved_count: 1,
              unresolved_symbols: ['600001'],
              eastmoney: {
                status: 'checked',
                overlap_count: 3,
                confirmed_count: 0,
                closing_confirmed_count: 0,
              },
            },
          },
          budget: {
            groups: { example: { used: 100, remaining: 0, limit: 100 } },
          },
          new_forward_window: {
            status: 'insufficient_weekdays',
            checkpoint: '2027-02-13',
            minimum_observations: 60,
            remaining_weekdays: 43,
          },
          rehearsal: {
            status: 'signals',
            phase: 'close',
            decision_date: '2026-12-15',
            buy_count: 2,
            sell_count: 1,
            holding_count: 1,
            pending_fund_nav_count: 1,
            required_quote_symbols: ['600001', '600002'],
            excluded_counts: { insufficient_cash_for_one_lot: 24 },
          },
          research: {
            status: 'failed',
            reason: 'deepseek_off_peak_runway_insufficient',
          },
          decision: {
            status: 'blocked',
            reason:
              'promoted_strategy_universe_scan:signal_selection_changed_after_quote_freeze',
          },
          window: {
            status: 'available',
            official_calendar_verified: true,
            window_start: '2026-12-15T09:35:00+08:00',
            window_end: '2026-12-15T09:45:00+08:00',
          },
        })
      : base(input),
  );
  vi.stubGlobal('fetch', calls);
  renderPage('zh');
  expect(calls.mock.calls.some(([path]) => String(path) === url)).toBe(false);
  const trigger = screen.getByRole('button', { name: '每日运行诊断' });
  expect(screen.queryByRole('dialog')).toBeNull();
  await user.click(trigger);
  const panel = await screen.findByRole('dialog', { name: '每日运行诊断' });
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  expect(within(panel).getByRole('button', { name: '关闭诊断' })).toHaveFocus();
  expect(await within(panel).findByText('心跳正常')).toBeTruthy();
  expect(within(panel).getByText(/09:35.*09:45/)).toBeTruthy();
  expect(
    within(panel).getAllByText('冻结行情后选集发生变化').length,
  ).toBeGreaterThan(0);
  expect(within(panel).getByText('剩余低峰时段不足')).toBeVisible();
  expect(within(panel).getByText('BaoStock · 访问受限')).toBeVisible();
  expect(within(panel).getByText(/待核实 3 只/)).toBeVisible();
  await user.click(within(panel).getByText('停复牌核验'));
  expect(
    within(panel).getByText(/两源均有记录 3 只，整日停牌一致 0 只/),
  ).toBeVisible();
  expect(
    within(panel).getByText(/腾讯和新浪收盘记录共同确认连续停牌 0 只/),
  ).toBeVisible();
  expect(within(panel).getByText(/600001 · 600002 · 600003/)).toBeVisible();
  expect(within(panel).getByText(/买入筛选范围内待核实 1 只/)).toBeVisible();
  expect(within(panel).getByText(/2026-12-15 · 买入 2 · 卖出 1/)).toBeVisible();
  await user.click(within(panel).getByText('次日预演 · 只读'));
  expect(within(panel).getByText(/资金不足一手 · 24/)).toBeVisible();
  expect(within(panel).getByText(/预演不产生订单/)).toBeVisible();
  expect(
    within(panel).getByText(/剩 43 个工作日，至少需 60 个交易日/),
  ).toBeVisible();
  expect(within(panel).getByText(/example · 100 \/ 100/)).not.toBeVisible();
  await user.click(within(panel).getByText('全市场研究历史'));
  expect(within(panel).getByText(/交易所日线整批缺失 · BSE/)).toBeVisible();
  expect(
    within(panel).getByText(/最近交易日缺口 3 个，历史遗留 117 个/),
  ).toBeVisible();
  expect(
    within(panel).getByText(/有交易记录但缺日线 8 · 状态待核实 110 · 冲突 2/),
  ).toBeVisible();
  expect(within(panel).getByText(/其中归档核实停牌 71/)).toBeVisible();
  expect(within(panel).getByText(/其中交易所补证停牌 9/)).toBeVisible();
  expect(within(panel).getByText(/北交所无成交 4 个证券交易日/)).toBeVisible();
  expect(
    within(panel).getByText(/主库日线 · fixture.*每日 158–166 条/),
  ).toBeVisible();
  expect(
    within(panel).getByText(/研究目录 · 2025-01-02.*个标的/),
  ).toBeVisible();
  expect(within(panel).getByText(/不保证逐日覆盖/)).toBeVisible();
  await user.click(within(panel).getByText('数据源额度'));
  expect(within(panel).getByText(/example · 100 \/ 100/)).toBeTruthy();
  await user.click(within(panel).getByRole('button', { name: '刷新状态' }));
  await waitFor(() =>
    expect(
      calls.mock.calls.filter(([path]) => String(path) === url),
    ).toHaveLength(2),
  );
  await user.keyboard('{Escape}');
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await waitFor(() =>
    expect(screen.queryByRole('dialog', { name: '每日运行诊断' })).toBeNull(),
  );
});

test('checks the same publication and current quantities before linking a repriced plan', async () => {
  const plan = manualReviewPlanFixture();
  const ticket = morningFixture();
  ticket.entries[0]!.quantity = 200;
  const rec = plan.account_action_recommendation!;
  rec.promoted_scan.status = 'completed';
  rec.reason_codes = ['manual_confirmation_required'];
  const action = {
    action_id: 11,
    symbol: '600001',
    side: 'buy',
    asset_class: 'stock',
    estimated_quantity: 100,
    submission_status: 'manual_confirmation_required',
  };
  rec.actions = [action];
  plan.order_intents = [
    {
      ...action,
      target_weight: 0.1,
      estimated_price: 20.6,
      quantity_basis: 'board_lot',
      estimated_gross_amount: 2060,
      estimated_total_fee: 5,
      estimated_net_cash_impact: -2065,
      available_cash_before: 5000,
      available_cash_after: 2935,
      cash_status: 'sufficient',
      cash_shortfall: 0,
      constraint_checks: [],
      fee_breakdown: {},
      risk_gate_status: 'passed',
      manual_confirmation_status: 'ready_for_manual_confirmation',
      does_not_submit_broker_order: true,
      evidence_refs: [],
    },
  ];
  const fetch = installFetch(accountFixture(), false, plan);
  const normal = fetch.getMockImplementation()!;
  fetch.mockImplementation(async (input) =>
    String(input).endsWith('/api/decision/ticket-review')
      ? Response.json({
          decision_date: ticket.day,
          generation: {
            run_date: ticket.day,
            status: 'completed_with_candidates',
            scan_run_id: ticket.scan_run_id,
          },
          ticket_review: ticket,
          read_only: true,
          authorizes_execution: false,
        } satisfies PublishedTicketSummary)
      : normal(input),
  );
  const { client } = renderPage('zh');
  const summary = await screen.findByRole('table', { name: '早盘原计划' });
  expect(summary).toHaveTextContent(/200 股.*20\.50/);
  const link = () => screen.queryByRole('link', { name: '复核交易队列' });
  await screen.findByText(/早盘记录与当前计划不一致/);
  expect(link()).toBeNull();
  const update = async (next: DailyTradingPlanResponse) => {
    await act(async () => {
      client.setQueryData(['decision', 'trading-plan'], next);
    });
  };
  const matched = { ...plan, ticket_review: ticket };
  for (const delta of [
    {
      ticket_review: {
        ...ticket,
        entries: [{ ...ticket.entries[0]!, symbol: '600002' }],
      },
    },
    { order_intents: [{ ...plan.order_intents[0]!, side: 'sell' }] },
    { order_intents: [{ ...plan.order_intents[0]!, action_id: 12 }] },
    { order_intents: [{ ...plan.order_intents[0]!, estimated_quantity: 0 }] },
    { order_intents: [{ ...plan.order_intents[0]!, estimated_quantity: 200 }] },
  ]) {
    await update(matched);
    await waitFor(() => expect(link()).toBeVisible());
    await update({ ...matched, ...delta });
    await waitFor(() => expect(link()).toBeNull());
    expect(summary).toBeVisible();
  }
  await update(matched);
  await waitFor(() => expect(link()).toBeVisible());
  await act(async () => {
    client.setQueryData(['decision', 'ticket-review'], {
      decision_date: '2026-09-15',
      generation: {
        run_date: '2026-09-15',
        status: 'not_generated',
        scan_run_id: null,
      },
      ticket_review: null,
      read_only: true,
      authorizes_execution: false,
    } satisfies PublishedTicketSummary);
  });
  await waitFor(() => expect(link()).toBeNull());
});

test('distinguishes linked fill quantities and unresolved execution evidence on the original plan', async () => {
  const plan = tradingPlanFixture();
  const ticket = morningFixture();
  const entry = ticket.entries[0]!;
  const fills = {
    status: 'fills_linked' as const,
    average_price: '20.00',
    fill_count: 1,
  };
  ticket.entries = [
    { ...entry, quantity: 100, actual: { ...fills, quantity: '50' } },
    {
      ...entry,
      quantity: 100,
      action_id: 12,
      actual: { ...fills, quantity: '100' },
    },
    {
      ...entry,
      quantity: 100,
      action_id: 13,
      actual: { ...fills, quantity: '200' },
    },
    { ...entry, action_id: 14, actual: { status: 'order_recorded_no_fill' } },
    { ...entry, action_id: 15, actual: { status: 'review_changed' } },
    { ...entry, action_id: 16, actual: { status: 'unavailable' } },
    { ...entry, action_id: 17, reported_status: 'partial' },
  ];
  plan.ticket_review = ticket;
  installFetch(accountFixture(), false, plan);
  renderPage('zh');
  const table = await screen.findByRole('table', { name: '早盘原计划' });
  for (const label of [
    '部分成交 50 股',
    '已关联成交 100 股',
    '成交超出计划 200 股',
    '有订单，暂无关联成交',
    '复核证据已变化',
    '成交证据待核验',
    '自报部分执行',
  ]) {
    expect(table).toHaveTextContent(label);
  }
});
