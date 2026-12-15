import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, test, vi } from 'vitest';

import { PreferencesProvider } from '../../../app/providers/preferences-provider';
import { MarketPage } from './market-page';

function jsonResponse(body: unknown, init?: ResponseInit) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
}

const health = {
  quotes: [
    {
      symbol: '600519',
      asset_class: 'stock',
      timestamp: '2026-06-17T14:10:00+08:00',
      price: 100,
      quote_status: 'live',
      quote_source: 'fixture',
      quote_age_seconds: 60,
      stale_reason: null,
      last_refresh_attempt: '2026-06-17T14:10:00+08:00',
      last_refresh_error: null,
    },
  ],
  market_open: true,
  refresh_policy: 'live',
  provider_status: 'available',
  provider_name: 'fixture',
  provider_configured: true,
  provider_requires_token: false,
  provider_supports_funds: true,
  provider_last_error: null,
  provider_timeout_seconds: 8,
  next_action: null,
  metadata_configured_count: 1,
  source_health: 'healthy',
  cache_age_seconds: 60,
  latest_quote_timestamp: '2026-06-17T14:10:00+08:00',
  last_refresh_attempt: '2026-06-17T14:10:00+08:00',
  last_refresh_error: null,
  stale_symbols_count: 0,
  stale_symbols_sample: [],
};

const currentHoldingMarketEvidenceReview = {
  schema_version: 'karkinos.current_holding_market_evidence_review.v1',
  status: 'complete',
  next_manual_action: 'none',
  current_holding_count: 1,
  confirmed_holding_count: 1,
  review_required_count: 0,
  fund_nav_review_count: 0,
  estimated_review_count: 0,
  stale_or_cached_review_count: 0,
  missing_or_error_review_count: 0,
  unknown_status_review_count: 0,
  refreshable_symbols: [],
  items: [],
  source_blockers: [],
  review_fingerprint: `sha256:${'b'.repeat(64)}`,
  valuation_snapshot_id: 'valuation-market-fixture',
  valuation_as_of: '2026-06-17T14:10:00+08:00',
  valuation_trade_date: '2026-06-17',
  valuation_policy: 'karkinos.persisted_valuation.v4',
  valuation_status: 'complete',
  ledger_cutoff_id: 27,
  ledger_fingerprint: 'ledger-market-fixture',
  quote_set_fingerprint: 'quotes-market-fixture',
  reads_persisted_facts_only: true,
  provider_contact_performed: false,
  runtime_connector_query_performed: false,
  database_writes_performed: false,
  does_not_mutate_oms: true,
  does_not_mutate_production_ledger: true,
  does_not_mutate_risk: true,
  does_not_mutate_kill_switch: true,
  does_not_change_capital_authority: true,
  authorizes_execution: false,
};

function installMarketFetchMock(
  overrides: {
    health?: Record<string, unknown>;
    quotes?: Array<Record<string, unknown>>;
    marketEvidenceReview?: Record<string, unknown>;
    items?: Array<Record<string, unknown>>;
    notes?: Array<Record<string, unknown>>;
    boardResponse?: Promise<Response>;
    klineResponse?: Promise<Response>;
    dailyCollection?: Array<Record<string, unknown>>;
    dailyCollectionResponse?: Response;
    dailyBudget?: Record<string, unknown>;
    dailyBudgetResponse?: Response;
  } = {},
) {
  const boardHealth = {
    ...health,
    ...overrides.health,
    quotes: overrides.quotes ?? health.quotes,
  };
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString();

      if (url.includes('/api/market/research-board')) {
        if (overrides.boardResponse) {
          return overrides.boardResponse;
        }
        return jsonResponse({
          health: boardHealth,
          items: overrides.items ?? [
            {
              symbol: '600519',
              asset_class: 'stock',
              name: '测试标的',
              is_holding: true,
              quantity: 100,
              avg_cost: 90,
              market_value: 10000,
              unrealized_pnl: 1000,
              realized_pnl: 0,
              last_snapshot_at: '2026-06-17T14:10:00+08:00',
              price: 100,
              volume: 1000,
              research_count: 1,
              last_research_at: '2026-06-17T10:00:00+08:00',
            },
          ],
        });
      }
      if (url.includes('/api/portfolio/market-evidence-review')) {
        return jsonResponse(
          overrides.marketEvidenceReview ?? currentHoldingMarketEvidenceReview,
        );
      }
      if (url.includes('/api/market/fund-nav/confirmed/refresh')) {
        return jsonResponse({
          schema_version: 'karkinos.confirmed_fund_nav_refresh.v1',
          request_id: '12345678-1234-4234-8234-123456789abc',
          idempotent_replay: false,
          status: 'success',
          requested_symbols: ['FUND-A'],
          refreshed_symbols: ['FUND-A'],
          skipped_symbols: [],
          failed_symbols: {},
          run: {
            run_id: 'fund-nav-confirmed-fixture',
          },
          valuation_snapshot_id: 'valuation-market-fixture-next',
        });
      }
      if (url.includes('/api/market/quotes/refresh')) {
        return jsonResponse({
          quote_status: 'live',
          refreshed: [],
          skipped: [],
          failed: [],
        });
      }
      if (url.includes('/api/market/quote-fetch-runs')) {
        return jsonResponse([
          {
            run_id: 'run-1',
            trigger: 'manual',
            provider: 'fixture',
            asset_type: 'stock',
            status: 'completed',
            started_at: '2026-06-17T14:10:00+08:00',
            finished_at: '2026-06-17T14:10:01+08:00',
            symbol_count: 1,
            success_count: 1,
            failure_count: 0,
            cache_hit_count: 0,
            error_message: null,
            metadata: null,
          },
        ]);
      }
      if (url.includes('/api/market/verified-source-health')) {
        return jsonResponse({
          sample_count: 13,
          outcome_counts: {
            missing_data: 2,
            single_source: 1,
            matched: 4,
            conflict: 1,
            quality_blocked: 1,
            unavailable: 4,
          },
          matched_after_failover_count: 2,
          deferred_count: 3,
          unavailable_provider_counts: [{ provider: 'akshare', count: 6 }],
        });
      }
      if (url.includes('/api/market/daily-collection-quality')) {
        return (
          overrides.dailyCollectionResponse ??
          jsonResponse(overrides.dailyCollection ?? [])
        );
      }
      if (url.includes('/api/market/daily-provider-budget')) {
        return (
          overrides.dailyBudgetResponse ??
          jsonResponse(
            overrides.dailyBudget ?? {
              schema_version: 'karkinos.market_daily_provider_budget.v1',
              scope: 'managed_daily_market_jobs',
              shanghai_date: '2026-06-17',
              reset_at: '2026-06-17T16:00:00+00:00',
              groups: {
                baostock: { used: 0, limit: 100, remaining: 100 },
              },
            },
          )
        );
      }
      if (url.includes('/api/market/research-notes')) {
        return jsonResponse({ items: overrides.notes ?? [] });
      }
      if (url.includes('/api/market/instrument-metadata/backfill')) {
        return jsonResponse({
          provider: 'fixture',
          requested_count: 1,
          updated_count: 1,
          skipped_count: 0,
          failed_count: 0,
        });
      }
      if (url.includes('/api/market/bars/backfill')) {
        return jsonResponse({
          provider: 'fixture',
          interval: '1d',
          start: '2026-06-01',
          end: '2026-06-17',
          requested_count: 1,
          updated_count: 1,
          cached_count: 0,
          failed_count: 0,
        });
      }
      if (url.includes('/api/market/kline/')) {
        if (overrides.klineResponse) {
          return overrides.klineResponse;
        }
        return jsonResponse([
          {
            timestamp: '2026-06-17T00:00:00+08:00',
            open: 98,
            high: 101,
            low: 97,
            close: 100,
            volume: 1000,
          },
        ]);
      }
      return new Response('Not found', { status: 404 });
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderMarketPage(
  overrides: Parameters<typeof installMarketFetchMock>[0] = {},
) {
  window.localStorage.clear();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes('prefers-color-scheme: dark'),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const fetchMock = installMarketFetchMock(overrides);
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <MarketPage />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  return { fetchMock };
}

afterEach(() => {
  window.history.replaceState(window.history.state, '', '/market');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('does not present the empty valuation sentinel as a market evidence date', async () => {
  renderMarketPage({
    marketEvidenceReview: {
      ...currentHoldingMarketEvidenceReview,
      valuation_as_of: '1970-01-01T08:00:00+08:00',
    },
  });
  expect(
    (await screen.findAllByText(/No valid valuation time/)).length,
  ).toBeGreaterThan(0);
  expect(screen.queryByText(/01\/01.*08:00/)).toBeNull();
});

test('preserves the market master-detail composition while persisted evidence loads', async () => {
  let resolveBoard!: (response: Response) => void;
  const boardResponse = new Promise<Response>((resolve) => {
    resolveBoard = resolve;
  });
  const { fetchMock } = renderMarketPage({ boardResponse });

  const loadingWorkspace = await screen.findByTestId(
    'market-instrument-loading-workspace',
  );
  expect(loadingWorkspace.getAttribute('aria-busy')).toBe('true');
  expect(loadingWorkspace.className).toContain(
    'md:grid-cols-[minmax(280px,320px)_minmax(0,1fr)]',
  );
  expect(screen.queryByTestId('market-instrument-workspace')).toBeNull();
  expect(screen.queryByText('测试标的')).toBeNull();
  expect(screen.queryByText('¥100.00')).toBeNull();
  expect(fetchMock.mock.calls.map(([input]) => String(input))).not.toContain(
    '/api/market/quote-fetch-runs?limit=8',
  );
  expect(fetchMock.mock.calls.map(([input]) => String(input))).not.toContain(
    '/api/portfolio/market-evidence-review',
  );

  resolveBoard(
    jsonResponse({
      health,
      items: [
        {
          symbol: '600519',
          asset_class: 'stock',
          name: '测试标的',
          is_holding: true,
          quantity: 100,
          avg_cost: 90,
          market_value: 10000,
          unrealized_pnl: 1000,
          realized_pnl: 0,
          last_snapshot_at: '2026-06-17T14:10:00+08:00',
          price: 100,
          volume: 1000,
          research_count: 1,
          last_research_at: '2026-06-17T10:00:00+08:00',
        },
      ],
    }),
  );

  expect(await screen.findByTestId('market-instrument-workspace')).toBeTruthy();
  await waitFor(() => {
    expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain(
      '/api/market/quote-fetch-runs?limit=8',
    );
    expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain(
      '/api/portfolio/market-evidence-review',
    );
  });
});

test('presents known quote-source identifiers as localized source labels', async () => {
  renderMarketPage({
    quotes: [
      {
        ...health.quotes[0],
        quote_source: 'tushare_realtime_quote',
      },
    ],
  });

  expect(await screen.findByText('TuShare real-time quote')).toBeTruthy();
  expect(screen.queryByText('tushare_realtime_quote')).toBeNull();
});

test('renders market data operations and triggers manual backfills', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderMarketPage();

  expect(
    (await screen.findAllByText('Data operations')).length,
  ).toBeGreaterThan(0);
  await user.click(
    screen
      .getByTestId('market-data-operations-disclosure')
      .querySelector('summary') as HTMLElement,
  );
  expect(await screen.findByText(/manual · completed/i)).toBeTruthy();

  await user.click(screen.getByRole('button', { name: 'Backfill metadata' }));
  await user.click(screen.getByRole('button', { name: 'Backfill daily bars' }));

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/market/instrument-metadata/backfill',
      expect.objectContaining({ method: 'POST' }),
    );
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/market/bars/backfill',
      expect.objectContaining({ method: 'POST' }),
    );
  });
});

test('shows managed daily-bar quality, revision rounds, and attempt budget in market evidence', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderMarketPage({
    dailyCollection: [
      {
        job_id: 'budget-deferred',
        trade_date: '2026-06-16',
        instrument: { symbol: '000002', instrument_type: 'stock' },
        observation_round: 'post_close.next_session.2026-06-18',
        job_status: 'queued',
        attempt: 1,
        error: 'market_daily_provider_call_budget_exhausted',
        quality_read_status: 'not_recorded',
        quality_attribution_status: 'not_checked',
        quality: null,
      },
      {
        job_id: 'baseline-job',
        trade_date: '2026-06-16',
        instrument: { symbol: '600519', instrument_type: 'stock' },
        observation_round: null,
        job_status: 'succeeded',
        attempt: 1,
        error: null,
        quality_read_status: 'available',
        quality_attribution_status: 'verified',
        quality: {
          status: 'pass',
          provider: 'baostock',
          checked_at: '2026-06-16T16:02:00+08:00',
        },
      },
      {
        job_id: 'revision-job',
        trade_date: '2026-06-16',
        instrument: { symbol: '600519', instrument_type: 'stock' },
        observation_round: 'post_close.next_session.2026-06-17',
        job_status: 'succeeded',
        attempt: 1,
        error: null,
        quality_read_status: 'available',
        quality_attribution_status: 'verified',
        quality: {
          status: 'pass',
          provider: 'baostock',
          checked_at: '2026-06-17T16:03:00+08:00',
        },
      },
      {
        job_id: 'unattributed-job',
        trade_date: '2026-06-15',
        instrument: { symbol: '000001', instrument_type: 'stock' },
        observation_round: null,
        job_status: 'succeeded',
        attempt: 1,
        error: null,
        quality_read_status: 'available',
        quality_attribution_status: 'mismatch',
        quality: {
          status: 'pass',
          provider: null,
          checked_at: '2026-06-15T16:03:00+08:00',
        },
      },
    ],
    dailyBudget: {
      schema_version: 'karkinos.market_daily_provider_budget.v1',
      scope: 'managed_daily_market_jobs',
      shanghai_date: '2026-06-17',
      reset_at: '2026-06-17T16:00:00+00:00',
      history_remaining: { baostock: 78, tencent: 79 },
      priority_demand: { baostock: 0, tencent: 0 },
      delayed: {
        count: 3,
        next_at: '2026-06-17T14:00:00+00:00',
        history_jobs_at_provider_limit: 2,
        attempt_limit_per_job_provider: 3,
      },
      sdk: {
        mode: 'enforce',
        enforcing: true,
        first_day: '2026-06-15',
        endpoints: {
          'tushare.daily': {
            limits: { minute: 40, daily: 4000, background_minute: 30 },
            used: 210,
            completed: 207,
            failed: 3,
            deferred: 1,
            minute_used: 30,
            hour_used: 210,
            reason: null,
            retry_at: null,
            background_reason: 'sdk_minute_limit',
            background_retry_at: '2026-06-17T14:00:00+00:00',
            last_success_at: null,
            last_error: null,
            last_error_at: null,
          },
        },
      },
      groups: {
        baostock: { used: 2, limit: 100, remaining: 98 },
        tencent: { used: 1, limit: 100, remaining: 99 },
      },
    },
  });

  const disclosure = await screen.findByTestId('market-global-data-evidence');
  expect(
    fetchMock.mock.calls.some(([input]) =>
      String(input).includes('/api/market/daily-collection-quality'),
    ),
  ).toBe(false);
  await user.click(disclosure.querySelector('summary') as HTMLElement);

  const panel = await screen.findByTestId('market-daily-research-collection');
  expect(
    (await within(panel).findAllByText(/Single-source checks passed/)).length,
  ).toBe(2);
  expect(within(panel).getAllByText('Baseline capture')).toHaveLength(2);
  expect(
    within(panel).getByText('Next-session recheck · 2026-06-17'),
  ).toBeTruthy();
  expect(within(panel).getByText(/Evidence attribution mismatch/)).toBeTruthy();
  expect(within(panel).getByText(/Used 2\/100 · Remaining 98/)).toBeTruthy();
  expect(
    within(panel).getByText(/Job: Queued · Quality: Not established/),
  ).toBeTruthy();
  expect(
    within(panel).getByText(/scheduler will retry this job automatically/),
  ).toBeTruthy();
  expect(within(panel).queryByText(/^Error:/)).toBeNull();
  expect(within(panel).getByText('tushare.daily')).toBeTruthy();
  expect(within(panel).getByText(/210 \/ 4,000/)).toBeTruthy();
  expect(within(panel).getByText('Failed 3')).toBeTruthy();
  expect(within(panel).getByText(/History · Local minute limit/)).toBeTruthy();
  const outcomes = within(await screen.findByTestId('verified-source-health'));
  expect(
    (await outcomes.findByText('Recovered by fallback')).parentElement
      ?.textContent,
  ).toContain('2');
  expect(
    outcomes.getByText('Unavailable').parentElement?.textContent,
  ).toContain('1');
  expect(outcomes.getByText('Deferred').parentElement?.textContent).toContain(
    '3',
  );
  expect(outcomes.getByText('Missing bars · 2')).toBeTruthy();
  expect(outcomes.getByText('Single source · 1')).toBeTruthy();
  expect(within(panel).getByText(/Delayed jobs 3/)).toBeTruthy();
  expect(
    within(panel).getByText(/2 history jobs reached the daily limit of 3/),
  ).toBeTruthy();
  expect(within(panel).getByText(/Next budget reset:/)).toBeTruthy();
  expect(within(panel).getByText(/Shanghai midnight/)).toBeTruthy();
  expect(
    within(panel).getByText(
      /Automatic single-source and explicit two-source managed daily-bar jobs share this budget/,
    ),
  ).toBeTruthy();
  expect(
    within(panel).getByText(/does not establish cross-source agreement/),
  ).toBeTruthy();
  await waitFor(() => {
    expect(fetchMock.mock.calls.map(([input]) => String(input))).toContain(
      '/api/market/daily-provider-budget',
    );
  });
});

test('distinguishes daily-bar evidence read failures from no collection samples', async () => {
  const user = userEvent.setup();
  renderMarketPage({
    dailyCollectionResponse: new Response('unavailable', { status: 503 }),
    dailyBudgetResponse: new Response('unavailable', { status: 503 }),
  });
  const disclosure = await screen.findByTestId('market-global-data-evidence');
  await user.click(disclosure.querySelector('summary') as HTMLElement);
  const panel = await screen.findByTestId('market-daily-research-collection');
  expect(
    await within(panel).findByText(/Budget usage is unknown/),
  ).toBeTruthy();
  expect(
    await within(panel).findByText(/Collection records could not be read/),
  ).toBeTruthy();
  expect(
    within(panel).queryByText(/No managed daily-bar collection records/),
  ).toBeNull();
});

test('reports an empty managed daily-bar history without claiming coverage', async () => {
  const user = userEvent.setup();
  renderMarketPage();
  const disclosure = await screen.findByTestId('market-global-data-evidence');
  await user.click(disclosure.querySelector('summary') as HTMLElement);
  const panel = await screen.findByTestId('market-daily-research-collection');
  expect(
    await within(panel).findByText(
      /No managed daily-bar collection records yet/,
    ),
  ).toBeTruthy();
});

test('keeps full research-note evidence behind an explicit disclosure', async () => {
  const user = userEvent.setup();
  const updatedAt = '2026-06-17T14:10:00+08:00';
  const snapshotId = `valuation-${'a'.repeat(64)}`;
  renderMarketPage({
    notes: [
      {
        id: 7,
        symbol: '600519',
        asset_class: 'stock',
        entry_kind: 'thesis',
        title: '持仓逻辑复核',
        content: `估值证据 ${snapshotId} · ledger_cutoff_id=21 · ${updatedAt}`,
        priority: 'high',
        event_date: '2026-06-20',
        created_at: updatedAt,
        updated_at: updatedAt,
      },
    ],
  });

  const disclosure = await screen.findByTestId(
    'market-research-note-disclosure-7',
  );
  const content = screen.getByTestId('market-research-note-content-7');
  const timestamp = disclosure.parentElement?.querySelector('time');

  expect(disclosure.hasAttribute('open')).toBe(false);
  expect(timestamp?.getAttribute('datetime')).toBe(updatedAt);
  expect(timestamp?.textContent).not.toBe(updatedAt);
  expect(content.textContent).toContain(snapshotId);
  expect(content.textContent).toContain('ledger_cutoff_id=21');

  await user.click(
    within(disclosure).getByText('View full record', { exact: true }),
  );

  expect(disclosure.hasAttribute('open')).toBe(true);
  expect(within(disclosure).getByText('Hide full record')).toBeTruthy();
});

test('keeps missing quote and holding values unavailable instead of inventing zeroes', async () => {
  renderMarketPage({
    items: [
      {
        symbol: '600519',
        asset_class: 'stock',
        name: '测试标的',
        is_holding: true,
        quantity: 100,
        avg_cost: 90,
        market_value: null,
        unrealized_pnl: null,
        realized_pnl: 0,
        last_snapshot_at: '2026-06-17T14:10:00+08:00',
        price: null,
        volume: null,
        research_count: 1,
        last_research_at: '2026-06-17T10:00:00+08:00',
      },
    ],
  });

  const instrument = await screen.findByRole('button', {
    name: '测试标的 600519',
  });
  const row = instrument.closest('[data-market-instrument-row]');
  expect(row).toBeTruthy();
  expect(within(row as HTMLElement).getAllByText('--')).toHaveLength(2);
  expect(within(row as HTMLElement).queryByText('¥0.00')).toBeNull();
  const detail = await screen.findByTestId('market-selected-instrument');
  expect(within(detail).getAllByText('--').length).toBeGreaterThan(0);
  expect(screen.queryByText('¥0.00')).toBeNull();
});

test('does not present a pending persisted K-line request as missing evidence', async () => {
  let resolveKline!: (response: Response) => void;
  const klineResponse = new Promise<Response>((resolve) => {
    resolveKline = resolve;
  });
  renderMarketPage({ klineResponse });

  const selectedInstrument = await screen.findByTestId(
    'market-selected-instrument',
  );
  expect(
    await within(selectedInstrument).findByText(
      'Loading persisted price structure',
    ),
  ).toBeTruthy();
  expect(
    within(selectedInstrument).queryByText(
      'No price structure available for the selected symbol.',
    ),
  ).toBeNull();

  resolveKline(
    jsonResponse([
      {
        timestamp: '2026-06-17T00:00:00+08:00',
        open: 98,
        high: 101,
        low: 97,
        close: 100,
        volume: 1000,
      },
    ]),
  );
  expect(
    await within(selectedInstrument).findByTestId(
      'price-structure-chart-scroll',
    ),
  ).toBeTruthy();
});

test('keeps a failed persisted K-line request distinct from an empty result', async () => {
  renderMarketPage({
    klineResponse: Promise.resolve(
      new Response('fixture failure', { status: 500 }),
    ),
  });

  const selectedInstrument = await screen.findByTestId(
    'market-selected-instrument',
  );
  expect(
    await within(selectedInstrument).findByText(
      'Price structure could not be loaded',
    ),
  ).toBeTruthy();
  expect(
    within(selectedInstrument).queryByText(
      'No price structure available for the selected symbol.',
    ),
  ).toBeNull();
  expect(
    within(selectedInstrument).getByRole('button', { name: 'Retry' }),
  ).toBeTruthy();
});

test('counts cache estimated and missing quotes as market data needing confirmation', async () => {
  renderMarketPage({
    health: {
      source_health: 'cache',
      refresh_policy: 'cache_only',
      stale_symbols_count: undefined,
    },
    quotes: [
      { ...health.quotes[0], quote_status: 'cache' },
      { ...health.quotes[0], symbol: '000001', quote_status: 'estimated' },
      { ...health.quotes[0], symbol: '000002', quote_status: 'missing' },
    ],
  });

  expect((await screen.findAllByText('Cached quotes')).length).toBeGreaterThan(
    0,
  );
  expect((await screen.findAllByText('Cache only')).length).toBeGreaterThan(0);
  const globalEvidence = await screen.findByTestId(
    'market-global-data-evidence',
  );
  const globalSummary = globalEvidence.querySelector('summary');
  expect(globalSummary?.textContent).toContain('Cache only');
  expect(globalSummary?.textContent).toContain('3');
});

test('states the personal-universe boundary and shows quote age separately from status', async () => {
  renderMarketPage({
    health: {
      source_health: 'live',
      provider_status: 'live',
      refresh_policy: 'live',
    },
  });

  expect(
    (await screen.findAllByText('Personal universe')).length,
  ).toBeGreaterThan(0);
  expect(
    await screen.findByText(
      'Watchlist and current-holding research only; this is not a broad-market dashboard or a portfolio-contribution view.',
    ),
  ).toBeTruthy();
  expect((await screen.findAllByText('1m')).length).toBeGreaterThan(0);
  expect((await screen.findAllByText('Healthy')).length).toBeGreaterThan(0);
  expect(screen.getByText('Refresh during market hours')).toBeTruthy();
  expect(screen.getByText('Available')).toBeTruthy();
  expect(screen.queryByText('Live')).toBeNull();
});

test('surfaces selected symbol next action without leaking raw data status codes', async () => {
  renderMarketPage({
    health: {
      source_health: 'cache',
      refresh_policy: 'cache_only',
      next_action: null,
    },
    quotes: [
      {
        ...health.quotes[0],
        asset_class: 'fund',
        quote_status: 'confirmed_nav_missing',
        quote_source: 'eastmoney_fund_estimate',
        stale_reason: 'confirmed_fund_nav_missing_estimate_only',
      },
    ],
    items: [
      {
        symbol: '600519',
        asset_class: 'fund',
        name: '测试基金',
        is_holding: true,
        quantity: 100,
        avg_cost: 90,
        market_value: 10000,
        unrealized_pnl: 1000,
        realized_pnl: 0,
        last_snapshot_at: '2026-06-17T14:10:00+08:00',
        price: 100,
        volume: 1000,
        research_count: 1,
        last_research_at: '2026-06-17T10:00:00+08:00',
      },
    ],
  });

  const selectedInstrument = await screen.findByTestId(
    'market-selected-instrument',
  );
  expect(
    await within(selectedInstrument).findByText('Confirmed NAV missing'),
  ).toBeTruthy();
  expect(
    await within(selectedInstrument).findByText(
      'Wait for confirmed fund NAV or sync NAV data',
    ),
  ).toBeTruthy();
  expect(
    screen.queryByText('confirmed_fund_nav_missing_estimate_only'),
  ).toBeNull();
});

test('does not inherit a fund-only provider action into a selected stock', async () => {
  renderMarketPage({
    health: {
      next_action: 'switch_to_fund_supported_provider',
    },
  });

  const selectedInstrument = await screen.findByTestId(
    'market-selected-instrument',
  );
  expect(
    within(selectedInstrument).queryByText('Switch to a fund-capable source'),
  ).toBeNull();
  expect(
    within(selectedInstrument).getByText('Next action').nextElementSibling
      ?.textContent,
  ).toBe('--');
  const sourceHealth = screen.getByTestId('market-data-health-summary');
  expect(
    within(sourceHealth).getByText('Portfolio-wide fund coverage'),
  ).toBeTruthy();
  expect(
    within(sourceHealth).getByText('Switch to a fund-capable source'),
  ).toBeTruthy();
});

test('fails closed to asset metadata review when fund-only status targets a stock', async () => {
  renderMarketPage({
    quotes: [
      {
        ...health.quotes[0],
        quote_status: 'confirmed_nav_missing',
        stale_reason: 'confirmed_fund_nav_missing_estimate_only',
      },
    ],
  });

  const selectedInstrument = await screen.findByTestId(
    'market-selected-instrument',
  );
  expect(
    within(selectedInstrument).getByText('Configure asset metadata'),
  ).toBeTruthy();
  expect(
    within(selectedInstrument).queryByText(
      'Wait for confirmed fund NAV or sync NAV data',
    ),
  ).toBeNull();
});

test('uses a compact master-detail instrument workspace with local list overflow', async () => {
  renderMarketPage();

  const workspace = await screen.findByTestId('market-instrument-workspace');
  const list = within(workspace).getByRole('list', {
    name: 'Research board',
  });
  const selected = within(list).getByRole('button', {
    name: '测试标的 600519',
  });
  expect(selected.getAttribute('aria-pressed')).toBe('true');
  expect(selected.getAttribute('aria-controls')).toBe(
    'market-instrument-detail',
  );
  expect(list.getAttribute('data-mobile-layout')).toBe('horizontal-rail');
  expect(list.classList.contains('grid-flow-col')).toBe(true);
  expect(list.classList.contains('overflow-x-auto')).toBe(true);
  expect(list.classList.contains('md:overflow-y-auto')).toBe(true);
  expect(workspace.className).toContain(
    'md:grid-cols-[minmax(280px,320px)_minmax(0,1fr)]',
  );
  expect(workspace.className).toContain(
    'xl:grid-cols-[minmax(320px,360px)_minmax(0,1fr)]',
  );
  const remove = within(list).getByRole('button', {
    name: 'Remove: 测试标的 600519',
  });
  expect(remove.className).toContain('opacity-70');
  expect(remove.className).toContain('h-10');
  expect(remove.className).toContain('xl:h-8');
  expect(remove.className).toContain('focus-visible:opacity-100');
  expect(
    screen.getByTestId('market-instrument-price-600519').className,
  ).not.toContain('font-mono');
  const instrumentStatus = screen.getByTestId(
    'market-instrument-status-600519',
  );
  expect(instrumentStatus.className).not.toContain('truncate');
  expect(instrumentStatus.textContent).toContain('Recorded quote · 1m');
  expect(instrumentStatus.textContent).toContain('1 research record');
  expect(selected.getAttribute('aria-describedby')).toBe(instrumentStatus.id);
  const instrumentName = screen.getByTestId('market-instrument-name-600519');
  expect(instrumentName.className).toContain('whitespace-normal');
  expect(instrumentName.className).toContain('[overflow-wrap:anywhere]');
  expect(instrumentName.className).not.toContain('truncate');
  expect(screen.getByTestId('market-selected-price').className).not.toContain(
    'font-mono',
  );
  expect(
    within(workspace).getByTestId('market-selected-instrument'),
  ).toBeTruthy();

  const providerDetails = screen.getByTestId('market-provider-details');
  expect(providerDetails.hasAttribute('open')).toBe(false);
  expect(screen.getByTestId('market-data-health-summary')).toBeTruthy();
});

test('keeps instrument selection explicit and updates the single detail canvas', async () => {
  const user = userEvent.setup();
  renderMarketPage({
    quotes: [
      health.quotes[0],
      {
        ...health.quotes[0],
        symbol: '000001',
        price: 12.5,
        daily_change: -0.2,
      },
    ],
    items: [
      {
        symbol: '600519',
        asset_class: 'stock',
        name: '测试标的',
        is_holding: true,
        quantity: 100,
        avg_cost: 90,
        market_value: 10000,
        unrealized_pnl: 1000,
        realized_pnl: 0,
        last_snapshot_at: '2026-06-17T14:10:00+08:00',
        price: 100,
        volume: 1000,
        research_count: 1,
        last_research_at: '2026-06-17T10:00:00+08:00',
      },
      {
        symbol: '000001',
        asset_class: 'stock',
        name: '第二标的',
        is_holding: false,
        quantity: null,
        avg_cost: null,
        market_value: null,
        unrealized_pnl: null,
        realized_pnl: null,
        last_snapshot_at: '2026-06-17T14:10:00+08:00',
        price: 12.5,
        volume: 800,
        research_count: 2,
        last_research_at: '2026-06-17T11:00:00+08:00',
      },
    ],
  });

  const first = await screen.findByRole('button', {
    name: '测试标的 600519',
  });
  const second = screen.getByRole('button', { name: '第二标的 000001' });
  expect(first.getAttribute('aria-pressed')).toBe('true');
  expect(second.getAttribute('aria-pressed')).toBe('false');

  await user.click(second);

  expect(first.getAttribute('aria-pressed')).toBe('false');
  expect(second.getAttribute('aria-pressed')).toBe('true');
  const detail = screen.getByTestId('market-selected-instrument');
  expect(
    within(detail).getByRole('heading', { name: '第二标的' }),
  ).toBeTruthy();
  expect(within(detail).getAllByText('¥12.50').length).toBeGreaterThan(0);
  expect(within(detail).getByText('-¥0.20')).toBeTruthy();
});

test('keeps holding evidence separate from and after the selected market canvas', async () => {
  renderMarketPage();

  const workspace = await screen.findByTestId('market-instrument-workspace');
  const chart = await within(workspace).findByTestId(
    'price-structure-chart-scroll',
  );
  const review = await screen.findByTestId(
    'current-holding-market-evidence-review',
  );
  expect(workspace.contains(review)).toBe(false);
  expect(
    chart.compareDocumentPosition(review) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('routes confirmed NAV blockers through confirmation-only ingestion', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderMarketPage({
    marketEvidenceReview: {
      ...currentHoldingMarketEvidenceReview,
      status: 'review_required',
      next_manual_action: 'review_current_holding_market_evidence',
      current_holding_count: 2,
      confirmed_holding_count: 1,
      review_required_count: 1,
      fund_nav_review_count: 1,
      quote_refresh_symbols: [],
      confirmed_fund_nav_refresh_symbols: ['FUND-A'],
      refreshable_symbols: ['FUND-A'],
      evidence_lanes: [
        {
          asset_class: 'stock',
          status: 'complete',
          current_holding_count: 1,
          confirmed_holding_count: 1,
          review_required_count: 0,
          blocker_statuses: [],
        },
        {
          asset_class: 'fund',
          status: 'degraded',
          current_holding_count: 1,
          confirmed_holding_count: 0,
          review_required_count: 1,
          blocker_statuses: ['confirmed_nav_missing'],
        },
      ],
      items: [
        {
          symbol: 'FUND-A',
          name: '证据基金',
          asset_class: 'fund',
          quantity: 1200,
          quote_status: 'confirmed_nav_missing',
          quote_source: 'eastmoney_fund_estimate',
          quote_timestamp: '2026-06-17T14:10:00+08:00',
          stale_reason: 'confirmed_fund_nav_missing_estimate_only',
          nav_date: null,
          review_reason: 'confirmed_nav_missing',
          next_manual_action:
            'wait_for_confirmed_nav_then_run_explicit_refresh',
          explicit_refresh_eligible: true,
          blocks_authoritative_decisions: true,
        },
      ],
    },
  });

  const panel = await screen.findByTestId(
    'current-holding-market-evidence-review',
  );
  const stockLane = await within(panel).findByTestId(
    'holding-evidence-lane-stock',
  );
  const fundLane = within(panel).getByTestId('holding-evidence-lane-fund');
  expect(
    within(stockLane).getByText(
      'Stock quote evidence is complete, so stock research that does not depend on account equity may continue. This does not authorize orders or pass account-level risk.',
    ),
  ).toBeTruthy();
  expect(
    within(fundLane).getByText(
      'Confirmed fund NAV is still pending. Full-account authoritative valuation and risk remain blocked; ordinary quote refresh cannot clear this lane.',
    ),
  ).toBeTruthy();
  expect(await within(panel).findByText('证据基金')).toBeTruthy();
  expect(within(panel).getByText(/FUND-A/)).toBeTruthy();
  expect(
    within(panel).getByText('1 current holding needs review'),
  ).toBeTruthy();
  expect(
    within(panel).getByRole('list', {
      name: 'Holdings requiring market evidence review',
    }),
  ).toBeTruthy();
  expect(
    within(panel).getByText(
      'Confirmed NAV has not been published or recorded.',
    ),
  ).toBeTruthy();
  expect(
    within(panel).getByText(
      'A newer confirmed quote or NAV must replace this record.',
    ),
  ).toBeTruthy();
  expect(
    within(panel).getByTestId('holding-evidence-compact-list'),
  ).toBeTruthy();
  expect(panel.getAttribute('data-density')).toBe('compact');
  expect(panel.querySelector('article')).toBeNull();
  expect(within(panel).queryByText('valuation-market-fixture')).toBeNull();
  const actionCluster = within(panel).getByTestId('holding-evidence-actions');
  expect(actionCluster.className).toContain('gap-2');
  for (const action of [
    within(panel).getByRole('button', { name: 'View evidence details' }),
    within(panel).getByRole('button', { name: 'Sync confirmed NAV' }),
  ]) {
    expect(action.className).toContain('h-10');
    expect(action.className).toContain('sm:h-8');
    expect(action.className).toContain('app-type-micro');
  }
  await user.click(
    within(panel).getByRole('button', { name: 'View evidence details' }),
  );
  expect(await screen.findByText('valuation-market-fixture')).toBeTruthy();
  await user.keyboard('{Escape}');
  expect(
    within(panel).queryByRole('button', { name: 'Refresh quotes' }),
  ).toBeNull();

  await user.click(
    within(panel).getByRole('button', { name: 'Sync confirmed NAV' }),
  );

  await waitFor(() => {
    const refreshCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('/api/market/fund-nav/confirmed/refresh'),
    );
    expect(refreshCall).toBeTruthy();
    const requestBody = JSON.parse(String(refreshCall?.[1]?.body));
    expect(requestBody.symbols).toEqual(['FUND-A']);
    expect(requestBody.request_id).toEqual(expect.any(String));
  });
  expect(
    await within(panel).findByText('1 confirmed fund NAV recorded'),
  ).toBeTruthy();
});

test('keeps incomplete valuation-basis blockers ahead of quote review', async () => {
  renderMarketPage({
    marketEvidenceReview: {
      ...currentHoldingMarketEvidenceReview,
      status: 'blocked_identity',
      next_manual_action: 'restore_valuation_identity_before_review',
      valuation_snapshot_id: null,
      source_blockers: ['valuation_snapshot_id_missing'],
    },
  });

  const panel = await screen.findByTestId(
    'current-holding-market-evidence-review',
  );
  expect(await within(panel).findByText('Valuation basis')).toBeTruthy();
  expect(
    within(panel).getByText('1 required reference field is missing'),
  ).toBeTruthy();
  expect(
    within(panel).getByText(
      'Save and validate a complete snapshot binding before reviewing quote evidence.',
    ),
  ).toBeTruthy();
  expect(within(panel).queryByText('valuation_snapshot_id_missing')).toBeNull();
  expect(
    within(panel).queryByText('There are no current holdings to review.'),
  ).toBeNull();
});

test('supports keyboard navigation (↑ / ↓ / j / k) to cycle watchlist items', async () => {
  renderMarketPage({
    items: [
      {
        symbol: '600519',
        asset_class: 'stock',
        name: '贵州茅台',
        is_holding: true,
        quantity: 100,
        avg_cost: 1600,
        market_value: 170000,
        unrealized_pnl: 10000,
        realized_pnl: 0,
        last_snapshot_at: '2026-06-17T14:10:00+08:00',
        price: 1700,
        volume: 1000,
        research_count: 3,
        last_research_at: '2026-06-17T10:00:00+08:00',
      },
      {
        symbol: '000001',
        asset_class: 'stock',
        name: '平安银行',
        is_holding: false,
        quantity: 0,
        avg_cost: 0,
        market_value: 0,
        unrealized_pnl: 0,
        realized_pnl: 0,
        last_snapshot_at: '2026-06-17T14:10:00+08:00',
        price: 12,
        volume: 5000,
        research_count: 1,
        last_research_at: '2026-06-17T10:00:00+08:00',
      },
    ],
  });
  const user = userEvent.setup();

  // Initially, 600519 is selected
  expect(
    await screen.findByTestId('market-instrument-name-600519'),
  ).toBeTruthy();
  const detail = await screen.findByTestId('market-selected-instrument');
  expect(within(detail).getByText('贵州茅台')).toBeTruthy();

  // Press ArrowDown to switch to 000001
  await user.keyboard('{ArrowDown}');
  await waitFor(() => {
    expect(within(detail).getByText('平安银行')).toBeTruthy();
  });

  // Press k to switch back to 600519
  await user.keyboard('k');
  await waitFor(() => {
    expect(within(detail).getByText('贵州茅台')).toBeTruthy();
  });

  // Press j to switch to 000001
  await user.keyboard('j');
  await waitFor(() => {
    expect(within(detail).getByText('平安银行')).toBeTruthy();
  });

  // Press ArrowUp to switch back to 600519
  await user.keyboard('{ArrowUp}');
  await waitFor(() => {
    expect(within(detail).getByText('贵州茅台')).toBeTruthy();
  });
});

test('cancels a note edit and resets its identity when the selected symbol changes', async () => {
  const user = userEvent.setup();
  const commonItem = {
    asset_class: 'stock',
    is_holding: false,
    quantity: null,
    avg_cost: null,
    market_value: null,
    unrealized_pnl: null,
    realized_pnl: null,
    last_snapshot_at: null,
    price: 100,
    volume: null,
    research_count: 1,
    last_research_at: null,
  };
  renderMarketPage({
    items: [
      { ...commonItem, symbol: '600519', name: '第一标的' },
      { ...commonItem, symbol: '000001', name: '第二标的' },
    ],
    notes: [
      {
        id: 7,
        symbol: '600519',
        asset_class: 'stock',
        entry_kind: 'note',
        title: 'Saved first-symbol note',
        content: 'Evidence',
        priority: 'normal',
        event_date: null,
        updated_at: '2026-06-17T10:00:00+08:00',
      },
    ],
  });
  await user.click(await screen.findByRole('button', { name: 'Edit note' }));
  const title = screen.getByRole('textbox', { name: 'Title' });
  expect(title).toHaveValue('Saved first-symbol note');
  await user.click(screen.getByRole('button', { name: 'Cancel editing' }));
  expect(title).toHaveValue('');
  await user.click(screen.getByRole('button', { name: 'Edit note' }));
  await user.click(
    screen.getByTestId('market-instrument-name-000001').closest('button')!,
  );
  await waitFor(() => expect(title).toHaveValue(''));
  expect(screen.queryByRole('button', { name: 'Cancel editing' })).toBeNull();
  expect(new URL(window.location.href).searchParams.get('symbol')).toBe(
    '000001',
  );
});

test('leaves symbol selection alone when keyboard navigation belongs to a select', async () => {
  const user = userEvent.setup();
  const commonItem = {
    asset_class: 'stock',
    is_holding: false,
    quantity: null,
    avg_cost: null,
    market_value: null,
    unrealized_pnl: null,
    realized_pnl: null,
    last_snapshot_at: null,
    price: 100,
    volume: null,
    research_count: 0,
    last_research_at: null,
  };
  renderMarketPage({
    items: [
      { ...commonItem, symbol: '600519', name: '第一标的' },
      { ...commonItem, symbol: '000001', name: '第二标的' },
    ],
  });
  const history = await screen.findByTestId('market-research-note-history');
  const filter = within(history).getByRole('combobox', { name: 'Record type' });
  filter.focus();
  await user.keyboard('{ArrowDown}');
  expect(
    within(screen.getByTestId('market-selected-instrument')).getByRole(
      'heading',
      { name: '第一标的' },
    ),
  ).toBeTruthy();
});

test('locks the note editor through a delayed delete after switching symbols', async () => {
  const user = userEvent.setup();
  const commonItem = {
    asset_class: 'stock',
    is_holding: false,
    quantity: null,
    avg_cost: null,
    market_value: null,
    unrealized_pnl: null,
    realized_pnl: null,
    last_snapshot_at: null,
    price: 100,
    volume: null,
    research_count: 1,
    last_research_at: null,
  };
  const { fetchMock } = renderMarketPage({
    items: [
      { ...commonItem, symbol: '600519', name: '第一标的' },
      { ...commonItem, symbol: '000001', name: '第二标的' },
    ],
    notes: [
      {
        id: 7,
        symbol: '600519',
        asset_class: 'stock',
        entry_kind: 'note',
        title: 'First-symbol note',
        content: 'Evidence',
        priority: 'normal',
        event_date: null,
        updated_at: '2026-06-17T10:00:00+08:00',
      },
    ],
  });
  await user.click(await screen.findByRole('button', { name: 'Edit note' }));
  const title = screen.getByRole('textbox', { name: 'Title' });
  let finish!: (response: Response) => void;
  const deleteResponse = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  vi.stubGlobal(
    'fetch',
    vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('/api/market/research-notes/7') &&
      init?.method === 'DELETE'
        ? deleteResponse
        : fetchMock(input, init),
    ),
  );
  const history = screen.getByTestId('market-research-note-history');
  await user.click(within(history).getByRole('button', { name: 'Remove' }));
  await user.click(
    within(history).getByRole('button', { name: 'Confirm removal' }),
  );
  await waitFor(() => expect(title).toBeDisabled());
  await user.click(
    screen.getByTestId('market-instrument-name-000001').closest('button')!,
  );
  await waitFor(() => expect(title).toHaveValue(''));
  await user.click(
    screen.getByTestId('market-research-note-editor').querySelector('summary')!,
  );
  await user.type(title, 'Unsafe concurrent draft');
  expect(title).toHaveValue('');
  expect(screen.getByRole('button', { name: 'Save note' })).toBeDisabled();
  await act(async () => {
    finish(jsonResponse({ status: 'deleted' }));
  });
  await waitFor(() => expect(title).not.toBeDisabled());
  await user.type(title, 'New-symbol draft');
  expect(title).toHaveValue('New-symbol draft');
  expect(
    within(screen.getByTestId('market-selected-instrument')).getByRole(
      'heading',
      { name: '第二标的' },
    ),
  ).toBeTruthy();
});
