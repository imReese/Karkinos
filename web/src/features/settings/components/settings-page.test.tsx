import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import { PreferencesProvider } from '../../../app/providers/preferences-provider';
import type { MarketDataHealthResponse } from '../settings-feature-boundary';
import type {
  AssetMetadataStatusResponse,
  DataSourceStatusResponse,
} from '../api';
import { SettingsPage } from './settings-page';

const defaultSettings = {
  host: '0.0.0.0',
  port: 8000,
  initial_cash: 100000,
  start_date: '2025-01-02',
  end_date: '2026-05-16',
  assets: [
    { symbol: '600519', asset_class: 'stock' },
    { symbol: '019999', asset_class: 'fund' },
  ],
  strategy: 'dual_ma',
  short_period: 5,
  long_period: 20,
  data_source: 'akshare',
  tushare_token_configured: true,
  notification: { type: 'console', configured: true },
  live_poll_interval: 60,
  account_commission_rate: 0.0001,
  account_min_commission: 5,
};

const defaultLiveStatus = {
  running: true,
  initialized: true,
  activation_guarded: false,
  market_open: true,
};

const defaultMarketHealth: MarketDataHealthResponse = {
  quotes: [],
  market_open: true,
  refresh_policy: 'live',
  provider_status: 'healthy',
  provider_name: 'akshare',
  provider_configured: true,
  provider_requires_token: false,
  provider_supports_funds: true,
  provider_last_error: null,
  provider_timeout_seconds: 8,
  next_action: null,
  metadata_configured_count: 2,
  source_health: 'live',
  cache_age_seconds: null,
  latest_quote_timestamp: '2026-05-16T22:40:00+08:00',
  last_refresh_attempt: null,
  last_refresh_error: null,
  stale_symbols_count: 0,
  stale_symbols_sample: [],
  real_data_available: true,
  has_persistent_cache: true,
  latest_persistent_quote_timestamp: '2026-05-16T22:40:00+08:00',
  persistent_cache_status: 'available',
};

const defaultDataSourceStatus: DataSourceStatusResponse = {
  data_source: 'akshare',
  provider_name: 'akshare',
  provider_configured: true,
  provider_supports_funds: true,
  provider_requires_token: false,
  requires_restart: false,
  next_action: null,
  metadata_configured_count: 2,
  has_persistent_cache: true,
  latest_persistent_quote_timestamp: '2026-05-16T22:40:00+08:00',
  persistent_cache_status: 'available',
  available_providers: ['akshare', 'tushare'],
};

const defaultAssetMetadataStatus: AssetMetadataStatusResponse = {
  configured_count: 2,
  missing_symbols: [],
  configured_assets: [
    {
      symbol: '600519',
      display_name: '贵州茅台',
      asset_class: 'stock',
      provider_symbol: '600519',
      aliases: [],
      source: 'assets',
    },
    {
      symbol: '019999',
      display_name: '示例基金',
      asset_class: 'fund',
      provider_symbol: '019999',
      aliases: [],
      source: 'assets',
    },
  ],
  suggested_config: { assets: [] },
  metadata_source: 'config',
  has_missing_metadata: false,
};

const defaultOverview = {
  total_equity: 4101.16,
  available_cash: 2301.2,
  total_deposits: 4000,
  positions_count: 3,
  unrealized_pnl: 101.16,
  realized_pnl: 0,
  cash_ratio: 0.561,
  valuation_timestamp: '2026-05-16T22:40:00+08:00',
  quote_status: 'live',
};

type MockSettings = Omit<typeof defaultSettings, 'notification'> & {
  notification?: Record<string, unknown>;
};

type MockOverview = Omit<
  typeof defaultOverview,
  'quote_status' | 'valuation_timestamp'
> & {
  quote_status?: string;
  valuation_timestamp?: string | null;
};

type MockOptions = {
  settings?: Partial<MockSettings> & Record<string, unknown>;
  liveStatus?: typeof defaultLiveStatus;
  marketHealth?: MarketDataHealthResponse;
  dataSourceStatus?: DataSourceStatusResponse;
  assetMetadataStatus?: AssetMetadataStatusResponse;
  overview?: Partial<MockOverview> & Record<string, unknown>;
  failLiveStatus?: boolean;
  failMarketHealth?: boolean;
  failMetadata?: boolean;
};

function jsonResponse(body: unknown, init?: ResponseInit) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
}

function installFetchMock({
  settings = defaultSettings,
  liveStatus = defaultLiveStatus,
  marketHealth = defaultMarketHealth,
  dataSourceStatus = defaultDataSourceStatus,
  assetMetadataStatus = defaultAssetMetadataStatus,
  overview = defaultOverview,
  failLiveStatus = false,
  failMarketHealth = false,
  failMetadata = false,
}: MockOptions = {}) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof Request
          ? input.url
          : input.toString();

    if (url.includes('/api/settings/board-buy-permissions')) {
      if (init?.method === 'PUT') {
        const payload = JSON.parse(String(init.body)) as {
          boards: Record<string, string>;
        };
        return jsonResponse({
          status: 'current',
          resolved_for_date: '2026-09-24',
          evidence_fingerprint: 'sha256:review',
          boards: payload.boards,
          source: 'self_reported_broker_account',
          reviewed_at: '2026-09-24T09:00:00+08:00',
          expires_on: '2026-10-24',
        });
      }
      return jsonResponse({
        status: 'unavailable',
        resolved_for_date: '2026-09-24',
        evidence_fingerprint: null,
        boards: { chinext: 'unknown', star: 'unknown', beijing: 'unknown' },
        source: null,
        reviewed_at: null,
        expires_on: null,
      });
    }

    if (url.includes('/api/settings/data-source')) {
      if (init?.method === 'PUT') {
        return jsonResponse({
          ...settings,
          ...(JSON.parse(String(init?.body ?? '{}')) as object),
        });
      }
      return jsonResponse(dataSourceStatus);
    }
    if (url.includes('/api/settings/asset-metadata')) {
      return failMetadata
        ? jsonResponse({ detail: 'metadata unavailable' }, { status: 503 })
        : jsonResponse(assetMetadataStatus);
    }
    if (url.includes('/api/settings/notification/test')) {
      return jsonResponse({ status: 'console_only', message: 'logged' });
    }
    if (url.endsWith('/api/settings')) {
      if (init?.method === 'PUT') {
        return jsonResponse({
          ...settings,
          ...(JSON.parse(String(init?.body ?? '{}')) as object),
        });
      }
      return jsonResponse(settings);
    }
    if (url.includes('/api/settings/live/status')) {
      return failLiveStatus
        ? jsonResponse({ detail: 'live unavailable' }, { status: 503 })
        : jsonResponse(liveStatus);
    }
    if (url.includes('/api/market/data-health')) {
      return failMarketHealth
        ? jsonResponse({ detail: 'health unavailable' }, { status: 503 })
        : jsonResponse(marketHealth);
    }
    if (url.includes('/api/portfolio/overview')) {
      return jsonResponse(overview);
    }
    return new Response('Not found', { status: 404 });
  });
}

function renderSettingsPage(options: MockOptions = {}) {
  window.localStorage.clear();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes('prefers-color-scheme: dark'),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const fetchMock = installFetchMock(options);
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <SettingsPage />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  return { fetchMock, queryClient };
}

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('displays settings sections directly in an accessible flat layout without folding', async () => {
  renderSettingsPage();

  await screen.findByText('Configuration register');
  for (const testId of [
    'settings-metadata-disclosure',
    'settings-operational-controls-disclosure',
    'settings-local-preferences-boundaries-disclosure',
    'settings-live-services-disclosure',
    'settings-data-safety-disclosure',
    'settings-preferences-disclosure',
  ]) {
    const section = screen.getByTestId(testId);
    expect(section).toBeTruthy();
    expect(section.tagName).toBe('SECTION');
  }
});

test('renders backend data status and service state', async () => {
  renderSettingsPage();

  expect(await screen.findByText('Configuration register')).toBeTruthy();
  expect(await screen.findByText('Data status')).toBeTruthy();
  expect(
    await screen.findByLabelText('Market state: Market open'),
  ).toBeTruthy();
  expect(await screen.findByLabelText('Refresh policy: Live')).toBeTruthy();
  expect(await screen.findByText('Scheduler running')).toBeTruthy();
  expect(await screen.findByText('Saved configuration')).toBeTruthy();
  expect(screen.queryByText('Runtime boundary')).toBeNull();
  expect(
    await screen.findByLabelText('Boundary item: Scheduler Scheduler running'),
  ).toBeTruthy();
  expect(
    await screen.findByLabelText(
      'Boundary item: Execution default Manual confirmation',
    ),
  ).toBeTruthy();
  expect(await screen.findByText('Safety register')).toBeTruthy();
  expect(
    await screen.findByLabelText(
      'Safety item: Execution default Manual confirmation required',
    ),
  ).toBeTruthy();
  expect(
    await screen.findByTestId('settings-configuration-editor'),
  ).toBeTruthy();
  expect(screen.getByTestId('settings-configuration-editor').tagName).toBe(
    'SECTION',
  );
  expect(
    await screen.findByLabelText('Current provider: akshare'),
  ).toBeTruthy();
  expect(await screen.findByText('2 tracked assets')).toBeTruthy();
  expect(await screen.findByText('Operations register')).toBeTruthy();
  expect(
    await screen.findByLabelText('Register item: Quote source akshare'),
  ).toBeTruthy();
  expect(
    await screen.findByLabelText('Register item: Poll interval 60s'),
  ).toBeTruthy();
  expect(await screen.findByText('Quote source configuration')).toBeTruthy();
  expect(await screen.findByText('Metadata readiness')).toBeTruthy();
});

test('prioritizes saved configuration before operational controls and live services', async () => {
  renderSettingsPage();

  const dataStatus = await screen.findByText('Data status');
  const persistedConfiguration = await screen.findByText('Saved configuration');
  const liveServices = await screen.findByText('Live services');

  expect(
    persistedConfiguration.compareDocumentPosition(dataStatus) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    dataStatus.compareDocumentPosition(liveServices) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('shows cached quote guidance for cache-only and stale valuation states', async () => {
  const user = userEvent.setup();
  renderSettingsPage({
    marketHealth: {
      ...defaultMarketHealth,
      market_open: false,
      refresh_policy: 'cache_only',
    },
    overview: {
      ...defaultOverview,
      quote_status: 'stale',
    },
  });

  expect(
    await screen.findByLabelText('Quote state: Cached quotes'),
  ).toBeTruthy();
  expect(
    await screen.findByText(
      'Current valuation is based on cached market data. Next action: Refresh quotes or check the data source',
    ),
  ).toBeTruthy();
  const refreshControlsLink = await screen.findByRole('link', {
    name: 'Review controlled refresh',
  });
  expect(refreshControlsLink.getAttribute('href')).toBe(
    '#settings-operational-controls-disclosure',
  );
  expect(
    screen.getByTestId('settings-operational-controls-disclosure'),
  ).toBeTruthy();
  expect(screen.getByTestId('settings-data-source-disclosure')).toBeTruthy();
  await user.click(refreshControlsLink);
  expect(screen.queryByText(/real-time/i)).toBeNull();
});

test('surfaces non-cache unconfirmed valuation states as needing review', async () => {
  renderSettingsPage({
    overview: {
      ...defaultOverview,
      quote_status: 'confirmed_nav_missing',
    },
  });

  expect(
    await screen.findByLabelText('Quote state: Confirmed NAV missing'),
  ).toBeTruthy();
  expect(await screen.findByText('Valuation requires review')).toBeTruthy();
  expect(
    await screen.findByText(
      'Quote state is Confirmed NAV missing. Treat valuation and returns as unconfirmed until data is refreshed or reconciled. Next action: Wait for confirmed fund NAV or sync NAV data',
    ),
  ).toBeTruthy();
});

test('does not claim live interface availability when live status fails', async () => {
  renderSettingsPage({ failLiveStatus: true });

  expect(
    await screen.findByText('Failed to load settings state.'),
  ).toBeTruthy();
  expect((await screen.findAllByText('Status unknown')).length).toBeGreaterThan(
    0,
  );
  expect(screen.queryByText('Interface status available')).toBeNull();
});

test('does not infer broker readiness from a running scheduler', async () => {
  renderSettingsPage({
    liveStatus: {
      running: true,
      initialized: true,
      activation_guarded: false,
      market_open: true,
    },
  });

  expect(await screen.findByText('Scheduler running')).toBeTruthy();
  expect((await screen.findAllByText('Status unknown')).length).toBeGreaterThan(
    0,
  );
  expect(screen.queryByText('Interface status available')).toBeNull();
});

test('renders the scheduler as a read-only always-on invariant', async () => {
  renderSettingsPage();

  expect(await screen.findByText('Scheduler running')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Start scheduler' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Stop scheduler' })).toBeNull();
});

test('treats a stopped scheduler as unavailable', async () => {
  renderSettingsPage({
    liveStatus: {
      running: false,
      initialized: false,
      activation_guarded: false,
      market_open: false,
    },
  });

  const schedulerRow = await screen.findByLabelText(
    'Boundary item: Scheduler Scheduler unavailable',
  );
  expect(
    schedulerRow.querySelector('[aria-hidden="true"]')?.className,
  ).toContain('var(--app-danger-border)');
});

test('updates local theme and language preferences', async () => {
  const user = userEvent.setup();
  renderSettingsPage();

  await screen.findByText('Configuration register');
  await user.click(screen.getByRole('button', { name: 'Latte' }));
  expect(window.localStorage.getItem('karkinos.theme')).toBe('light');

  await user.click(screen.getByRole('button', { name: '中文' }));
  expect(window.localStorage.getItem('karkinos.locale')).toBe('zh');
  expect(await screen.findByText('配置登记')).toBeTruthy();
  expect(screen.getByText('行情源配置')).toBeTruthy();
  expect(screen.getByText('行情源能力矩阵')).toBeTruthy();
  expect(document.body.textContent).not.toContain('供应商配置');
  expect(document.body.textContent).not.toContain('需要 token');
});

test('saves account commission settings through the settings endpoint', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderSettingsPage();
  await screen.findByTestId('settings-configuration-editor');

  const rateInput = (await screen.findByRole('spinbutton', {
    name: 'Stock commission rate',
  })) as HTMLInputElement;
  const minInput = screen.getByRole('spinbutton', {
    name: 'Minimum commission',
  }) as HTMLInputElement;

  await waitFor(() => expect(rateInput.disabled).toBe(false));
  await user.clear(rateInput);
  await user.type(rateInput, '0.00025');
  await user.clear(minInput);
  await user.type(minInput, '3');
  await user.click(screen.getByRole('button', { name: 'Save account costs' }));

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/settings',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({
          account_commission_rate: 0.00025,
          account_min_commission: 3,
        }),
      }),
    );
  });
  expect(await screen.findByText('Account costs saved')).toBeTruthy();
});

test('requires broker-account review before saving board buy access', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderSettingsPage();
  await screen.findByTestId('settings-operational-controls-disclosure');
  await screen.findByTestId('settings-board-permissions-disclosure');

  const save = screen.getByRole('button', { name: 'Save access review' });
  expect((save as HTMLButtonElement).disabled).toBe(true);
  await user.selectOptions(screen.getByLabelText('ChiNext'), 'disabled');
  await user.click(
    screen.getByRole('checkbox', {
      name: /I checked these permissions in my broker account/,
    }),
  );
  await user.click(save);

  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/settings/board-buy-permissions',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({
          reviewed_by: 'local_user',
          boards: { chinext: 'disabled', star: 'unknown', beijing: 'unknown' },
          confirmation:
            'I_checked_these_board_permissions_in_my_broker_account',
        }),
      }),
    ),
  );
});

test('shows provider timeout guidance without alternate local provider action', async () => {
  renderSettingsPage({
    marketHealth: {
      ...defaultMarketHealth,
      provider_last_error: 'provider_timeout',
      last_refresh_error: 'provider_timeout',
      source_health: 'degraded',
      next_action: 'check_provider_network_or_use_cache',
    },
    dataSourceStatus: {
      ...defaultDataSourceStatus,
      provider_supports_funds: false,
      next_action: 'switch_to_fund_supported_provider',
    },
  });

  expect(
    await screen.findByText('The configured quote source is timing out.'),
  ).toBeTruthy();
});

test('shows tushare capability matrix', async () => {
  renderSettingsPage({
    settings: {
      ...defaultSettings,
      data_source: 'tushare',
    },
    marketHealth: {
      ...defaultMarketHealth,
      provider_name: 'tushare',
      provider_status: 'partial',
      provider_supports_funds: true,
      provider_last_error: 'tushare_fund_nav_permission_denied',
      last_refresh_error: 'tushare_fund_nav_permission_denied',
      next_action: 'refresh_quotes_or_check_source',
      quotes: [
        {
          symbol: '600519',
          asset_class: 'stock',
          timestamp: '2026-06-15T11:20:35+08:00',
          price: 28.72,
          quote_status: 'live',
          quote_source: 'tushare_realtime_quote',
          quote_age_seconds: 120,
          stale_reason: null,
          last_refresh_attempt: null,
          last_refresh_error: null,
          using_persistent_cache: false,
          nav_date: null,
        },
        {
          symbol: '019999',
          asset_class: 'fund',
          timestamp: '2026-06-15 11:20',
          price: 2.3077,
          quote_status: 'live',
          quote_source: 'eastmoney_fund_estimate',
          quote_age_seconds: 180,
          stale_reason: 'tushare_fund_nav_permission_denied',
          last_refresh_attempt: null,
          last_refresh_error: null,
          using_persistent_cache: false,
          nav_date: null,
        },
      ],
    },
    dataSourceStatus: {
      ...defaultDataSourceStatus,
      data_source: 'tushare',
      provider_name: 'tushare',
      provider_requires_token: true,
      provider_supports_funds: false,
      next_action: 'switch_to_fund_supported_provider',
    },
  });

  expect(await screen.findByText('Provider capability matrix')).toBeTruthy();
  expect(await screen.findByText('TuShare permissions')).toBeTruthy();
  expect(
    (await screen.findAllByText('Fund NAV capability')).length,
  ).toBeGreaterThan(0);
  expect(screen.queryByText('fund_nav')).toBeNull();
  expect(
    (await screen.findAllByText('Permission blocked')).length,
  ).toBeGreaterThan(0);
  expect(
    (await screen.findAllByText('Sina intraday fund estimate')).length,
  ).toBeGreaterThan(0);
});

test('guides users to configure asset metadata when none is available', async () => {
  renderSettingsPage({
    marketHealth: {
      ...defaultMarketHealth,
      metadata_configured_count: 0,
    },
    dataSourceStatus: {
      ...defaultDataSourceStatus,
      metadata_configured_count: 0,
      next_action: 'configure_asset_metadata',
    },
    assetMetadataStatus: {
      ...defaultAssetMetadataStatus,
      configured_count: 0,
      missing_symbols: ['029999', '012999'],
      configured_assets: [],
      suggested_config: {
        assets: [
          {
            symbol: '029999',
            asset_class: 'fund',
            display_name: '<填入资产名称>',
            provider_symbol: '029999',
            aliases: ['029999'],
          },
        ],
      },
      has_missing_metadata: true,
    },
  });

  expect(
    await screen.findByText('Asset metadata is not configured'),
  ).toBeTruthy();
  expect(
    await screen.findByText(
      'Complete missing asset names and quote symbols in locally saved metadata. Keep private runtime configuration local.',
    ),
  ).toBeTruthy();
  expect(await screen.findByText('Assets missing metadata')).toBeTruthy();
  expect(await screen.findByText('029999, 012999')).toBeTruthy();
  const snippet = (await screen.findByLabelText(
    'Suggested config snippet',
  )) as HTMLTextAreaElement;
  expect(snippet.value).toContain('"symbol": "029999"');
});

test('shows configured asset metadata state when no symbols are missing', async () => {
  renderSettingsPage();

  expect(await screen.findByText('Asset metadata configured')).toBeTruthy();
  expect(
    await screen.findByText(
      'Current holdings have traceable names and quote symbols.',
    ),
  ).toBeTruthy();
  expect(await screen.findByText('Local saved configuration')).toBeTruthy();
  expect((await screen.findAllByText('05/16, 22:40')).length).toBeGreaterThan(
    0,
  );
  expect(screen.queryByText('2026-05-16T22:40:00+08:00')).toBeNull();
  expect(screen.queryByText('undefined')).toBeNull();
});

test('keeps saved source identity operator-facing without implementation keys', async () => {
  renderSettingsPage({
    assetMetadataStatus: {
      ...defaultAssetMetadataStatus,
      metadata_source: 'db+watchlist+legacy_config',
    },
  });

  expect(await screen.findByText('Saved register and watchlist')).toBeTruthy();
  expect(screen.queryByText('db+watchlist+legacy_config')).toBeNull();
  expect(screen.queryByText('provider_symbol')).toBeNull();
  expect(screen.queryByText(/TUSHARE_TOKEN/)).toBeNull();
  expect(screen.queryByText(/live status/i)).toBeNull();
  expect(screen.queryByText(/live-like/i)).toBeNull();
});

test('handles missing backend status without crashing', async () => {
  renderSettingsPage({
    settings: {
      ...defaultSettings,
      assets: [],
      notification: {},
    },
    overview: {
      ...defaultOverview,
      valuation_timestamp: null,
      quote_status: undefined,
    },
  });

  expect(await screen.findByText('No valuation timestamp')).toBeTruthy();
  expect(await screen.findByText('0 tracked assets')).toBeTruthy();
  expect(
    await screen.findByText('No notification channel configured'),
  ).toBeTruthy();
});

test.each([null, '1970-01-01T08:00:00+08:00'])(
  'does not display the overview read clock when canonical valuation as-of is %s',
  async (asOf) => {
    renderSettingsPage({
      overview: {
        ...defaultOverview,
        valuation_as_of: asOf,
      },
    });
    expect(
      (
        await screen.findAllByText(
          asOf ? 'No valid valuation time' : 'No valuation timestamp',
        )
      ).length,
    ).toBeGreaterThan(0);
    const valuationMetric = screen.getByText('Valuation time').closest('div')!;
    expect(within(valuationMetric).queryByText(/05\/16.*22:40/)).toBeNull();
  },
);

test('local notification tests explicitly report log output only', async () => {
  const user = userEvent.setup();
  renderSettingsPage();
  expect(
    await screen.findByText(/Phone notifications|No phone notifications/),
  ).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Test log output' }));
  expect(await screen.findByText(/No push was sent/)).toBeVisible();
  expect(screen.queryByText(/Accepted by provider/)).toBeNull();
});

test('disables notification tests when environment credentials are missing', async () => {
  renderSettingsPage({
    settings: {
      ...defaultSettings,
      notification: { type: 'telegram', configured: false },
    },
  });

  expect(
    await screen.findByText('Required environment values are missing'),
  ).toBeTruthy();
  expect(
    (
      screen.getByRole('button', {
        name: 'Send test notification',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
});

test('preserves an unsaved cost draft when saved settings refresh', async () => {
  const user = userEvent.setup();
  const { queryClient } = renderSettingsPage();
  const rate = await screen.findByRole('spinbutton', {
    name: 'Stock commission rate',
  });
  await waitFor(() => expect(rate).toHaveValue(0.0001));
  await user.clear(rate);
  await user.type(rate, '0.00025');
  await act(async () => {
    queryClient.setQueryData(['settings'], {
      ...defaultSettings,
      account_commission_rate: 0.0002,
      account_min_commission: 4,
    });
  });
  expect(rate).toHaveValue(0.00025);
  expect(
    screen.getByRole('spinbutton', { name: 'Minimum commission' }),
  ).toHaveValue(5);
});

test('keeps a blank cost draft unsaved and applies the floor when the rate is zero', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderSettingsPage({
    settings: { ...defaultSettings, account_commission_rate: 0 },
  });
  const rate = await screen.findByRole('spinbutton', {
    name: 'Stock commission rate',
  });
  await waitFor(() => expect(rate).toHaveValue(0));
  const previews = screen.getByLabelText('Commission preview');
  expect(within(previews).getAllByText('Commission ¥5.00')).toHaveLength(3);
  await user.clear(rate);
  expect(
    screen.getByRole('button', { name: 'Save account costs' }),
  ).toBeDisabled();
  expect(screen.queryByLabelText('Commission preview')).toBeNull();
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(
    false,
  );
});

test('restores an editable source and integer poll interval with a narrow save', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderSettingsPage();
  const source = await screen.findByRole('combobox', {
    name: 'Select data source',
  });
  await waitFor(() => expect(source).toHaveValue('akshare'));
  await user.selectOptions(source, 'tushare');
  const interval = screen.getByRole('spinbutton', {
    name: 'Poll interval (seconds)',
  });
  await user.clear(interval);
  await user.type(interval, '120');
  await user.click(screen.getByRole('button', { name: 'Save data settings' }));
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/settings/data-source',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({
          data_source: 'tushare',
          live_poll_interval: 120,
        }),
      }),
    ),
  );
  expect(await screen.findByText('Data settings saved')).toBeTruthy();
  expect(screen.queryByText('Mesh Live')).toBeNull();
});

test('locks cost fields during save and keeps the draft after a failed save', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderSettingsPage();
  const rate = await screen.findByRole('spinbutton', {
    name: 'Stock commission rate',
  });
  await waitFor(() => expect(rate).toHaveValue(0.0001));
  let finish!: (response: Response) => void;
  const saveResponse = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  vi.stubGlobal(
    'fetch',
    vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith('/api/settings') && init?.method === 'PUT'
        ? saveResponse
        : fetchMock(input, init),
    ),
  );
  await user.clear(rate);
  await user.type(rate, '0.00025');
  await user.click(screen.getByRole('button', { name: 'Save account costs' }));
  await waitFor(() => expect(rate).toBeDisabled());
  await act(async () => {
    finish(
      jsonResponse({ detail: 'fixture storage unavailable' }, { status: 503 }),
    );
  });
  expect(await screen.findByText('fixture storage unavailable')).toBeTruthy();
  expect(rate).toHaveValue(0.00025);
  expect(rate).not.toBeDisabled();
});

test('does not describe failed market or metadata reads as closed or complete', async () => {
  renderSettingsPage({ failMarketHealth: true, failMetadata: true });
  expect(
    await screen.findByText('Failed to load settings state.'),
  ).toBeTruthy();
  expect(screen.queryByLabelText('Market state: Market closed')).toBeNull();
  expect(screen.queryByText('Metadata complete')).toBeNull();
  expect(
    await screen.findByText(
      'Metadata status could not be read. Retry before assessing coverage.',
    ),
  ).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Retry status' })).toBeTruthy();
});

test('keeps ETF and other asset identities distinct in the tracked pool', async () => {
  renderSettingsPage({
    assetMetadataStatus: {
      ...defaultAssetMetadataStatus,
      configured_count: 3,
      configured_assets: [
        { symbol: 'ETF-A', display_name: 'Example ETF', asset_class: 'etf' },
        { symbol: 'GOLD-A', display_name: 'Example gold', asset_class: 'gold' },
        { symbol: 'BOND-A', display_name: 'Example bond', asset_class: 'bond' },
      ],
    },
  });
  const metadata = await screen.findByTestId('settings-metadata-disclosure');
  expect(await within(metadata).findByText('Example ETF')).toBeTruthy();
  expect(within(metadata).getByText('ETF')).toBeTruthy();
  expect(within(metadata).getByText('Gold')).toBeTruthy();
  expect(within(metadata).getByText('Bond')).toBeTruthy();
});

test('keeps saved settings metadata separate from unsaved editor drafts', async () => {
  const user = userEvent.setup();
  const { fetchMock } = renderSettingsPage();
  const source = await screen.findByRole('combobox', {
    name: 'Select data source',
  });
  await waitFor(() => expect(source).toHaveValue('akshare'));
  await user.selectOptions(source, 'tushare');
  const interval = screen.getByRole('spinbutton', {
    name: 'Poll interval (seconds)',
  });
  await user.clear(interval);
  await user.type(interval, '120');
  const rate = screen.getByRole('spinbutton', {
    name: 'Stock commission rate',
  });
  await user.clear(rate);
  await user.type(rate, '0.00025');
  const categories = screen.getByRole('navigation', {
    name: 'Settings Categories',
  });
  expect(within(categories).getByText('akshare · 60s')).toBeTruthy();
  expect(within(categories).getByText('1.0 bp')).toBeTruthy();
  expect(
    screen.getByLabelText('Register item: Poll interval 60s'),
  ).toBeTruthy();
  expect(
    screen.queryByLabelText('Register item: Poll interval 120s'),
  ).toBeNull();
  expect(
    screen.getByText('Manual trade default: 2.50 bp, minimum ¥5.00'),
  ).toBeTruthy();
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(
    false,
  );
});
