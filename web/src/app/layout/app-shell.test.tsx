import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from '@tanstack/react-router';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, test, vi } from 'vitest';

import { AppShell } from './app-shell';
import { PreferencesProvider } from '../providers/preferences-provider';
import type { MarketDataHealthResponse } from '../../features/market/api';

type MatchMediaMock = {
  setDarkMode: (matches: boolean) => void;
  setWideStatusRail: (matches: boolean) => void;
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
  daily_operations: {
    default_execution_mode: 'paper_shadow',
  },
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
  provider_status: 'live',
  provider_name: 'tushare',
  provider_configured: true,
  provider_requires_token: false,
  provider_supports_funds: true,
  provider_last_error: null,
  provider_timeout_seconds: null,
  next_action: null,
  metadata_configured_count: 0,
  source_health: 'live',
  cache_age_seconds: null,
  latest_quote_timestamp: null,
  last_refresh_attempt: null,
  last_refresh_error: null,
  stale_symbols_count: 0,
  stale_symbols_sample: [],
};

type ShellStatusMockOptions = {
  overview?: typeof defaultOverview;
  liveStatus?: typeof defaultLiveStatus;
  marketHealth?: Partial<MarketDataHealthResponse>;
  fetchImpl?: typeof fetch;
  locale?: 'en' | 'zh';
  wideStatusRail?: boolean;
  initialPath?: '/overview' | '/portfolio';
};

function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function installShellStatusFetchMock({
  overview = defaultOverview,
  liveStatus = defaultLiveStatus,
  marketHealth = defaultMarketHealth,
  fetchImpl,
}: ShellStatusMockOptions = {}) {
  const resolvedMarketHealth = {
    ...defaultMarketHealth,
    ...marketHealth,
  };
  const statusFetch =
    fetchImpl ??
    vi.fn(async (input: RequestInfo | URL) => {
      const url =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString();
      if (url.includes('/api/portfolio/state')) {
        return jsonResponse({ summary: overview });
      }
      if (url.includes('/api/portfolio/overview')) {
        return jsonResponse(overview);
      }
      if (url.includes('/api/settings/live/status')) {
        return jsonResponse(liveStatus);
      }
      if (url.includes('/api/market/data-health')) {
        return jsonResponse(resolvedMarketHealth);
      }
      if (url.includes('/api/market/quotes/refresh')) {
        return jsonResponse({
          requested_symbols: [],
          refreshed: [],
          failed: [],
          skipped: [],
          refresh_policy: 'live',
          market_open: true,
          started_at: '2026-05-16T22:40:00+08:00',
          completed_at: '2026-05-16T22:40:01+08:00',
          duration_ms: 100,
          quote_status: 'live',
          last_refresh_attempt: '2026-05-16T22:40:01+08:00',
          last_refresh_error: null,
          message: 'ok',
        });
      }
      return new Response('Not found', { status: 404 });
    });

  vi.stubGlobal('fetch', statusFetch);
  return statusFetch;
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function installMatchMediaMock(
  initialDark = false,
  initialWideStatusRail = true,
): MatchMediaMock {
  let darkMode = initialDark;
  let wideStatusRail = initialWideStatusRail;
  const listeners = new Map<
    string,
    Set<(event: MediaQueryListEvent) => void>
  >();

  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('prefers-color-scheme: dark')
        ? darkMode
        : query === '(min-width: 1360px)'
          ? wideStatusRail
          : false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(
        (event: string, listener: (event: MediaQueryListEvent) => void) => {
          if (event === 'change') {
            const queryListeners = listeners.get(query) ?? new Set();
            queryListeners.add(listener);
            listeners.set(query, queryListeners);
          }
        },
      ),
      removeEventListener: vi.fn(
        (event: string, listener: (event: MediaQueryListEvent) => void) => {
          if (event === 'change') {
            listeners.get(query)?.delete(listener);
          }
        },
      ),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });

  return {
    setDarkMode(matches: boolean) {
      darkMode = matches;
      const event = {
        matches,
        media: '(prefers-color-scheme: dark)',
      } as MediaQueryListEvent;
      listeners
        .get('(prefers-color-scheme: dark)')
        ?.forEach((listener) => listener(event));
    },
    setWideStatusRail(matches: boolean) {
      wideStatusRail = matches;
      const event = {
        matches,
        media: '(min-width: 1360px)',
      } as MediaQueryListEvent;
      listeners
        .get('(min-width: 1360px)')
        ?.forEach((listener) => listener(event));
    },
  };
}

function renderShell(options: ShellStatusMockOptions = {}) {
  window.scrollTo = () => {};
  window.localStorage.clear();
  if (options.locale) {
    window.localStorage.setItem('karkinos.locale', options.locale);
  }
  installShellStatusFetchMock(options);
  const matchMedia = installMatchMediaMock(
    false,
    options.wideStatusRail ?? true,
  );

  const rootRoute = createRootRoute({
    component: () => (
      <AppShell>
        <Outlet />
      </AppShell>
    ),
  });

  const indexRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/overview',
    component: () => <div>Overview page</div>,
  });

  const portfolioRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/portfolio',
    component: () => <div>Portfolio page</div>,
  });

  const routeTree = rootRoute.addChildren([indexRoute, portfolioRoute]);
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({
      initialEntries: [options.initialPath ?? '/overview'],
    }),
  });
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  return { matchMedia };
}

test('renders portfolio workspace navigation', async () => {
  renderShell();
  const navigation = await screen.findByLabelText('Navigation');

  expect(await within(navigation).findByText('Overview')).toBeTruthy();
  expect(
    within(await screen.findByTestId('sidebar-nav-portfolio')).getByText(
      'Portfolio',
    ),
  ).toBeTruthy();
  expect(await within(navigation).findByText('Ledger')).toBeTruthy();
  expect(await within(navigation).findByText('Market')).toBeTruthy();
  expect(await within(navigation).findByText('Strategy Backtest')).toBeTruthy();
  expect(await within(navigation).findByText('Evidence Research')).toBeTruthy();
  expect(await within(navigation).findByText('Risk')).toBeTruthy();
  expect(within(navigation).queryByText('Account Truth')).toBeNull();
  expect(await within(navigation).findByText('Decision')).toBeTruthy();
  expect(await within(navigation).findByText('Operations')).toBeTruthy();
  expect(await within(navigation).findByText('Execution')).toBeTruthy();
  expect(await within(navigation).findByText('Investment')).toBeTruthy();
  expect(
    await within(navigation).findByText('Research & validation'),
  ).toBeTruthy();
  expect(
    await within(navigation).findByText('Execution & records'),
  ).toBeTruthy();
  expect(await within(navigation).findByText('System')).toBeTruthy();
  expect(await screen.findByText('Overview page')).toBeTruthy();
  expect(screen.queryByText('Workspace toolbar')).toBeNull();
  expect(await screen.findByLabelText('Account Status')).toBeTruthy();
  expect(
    screen.getByRole('link', { name: 'Public home' }).getAttribute('href'),
  ).toBe('/');

  const navOrder = Array.from(
    document.querySelectorAll('[data-testid^="sidebar-nav-"]'),
  )
    .map((element) => element.getAttribute('data-testid') ?? '')
    .filter((testId) => !testId.endsWith('-icon'));
  expect(navOrder).toEqual([
    'sidebar-nav-overview',
    'sidebar-nav-portfolio',
    'sidebar-nav-decision',
    'sidebar-nav-risk',
    'sidebar-nav-aiResearch',
    'sidebar-nav-backtest',
    'sidebar-nav-market',
    'sidebar-nav-trading',
    'sidebar-nav-activity',
    'sidebar-nav-operations',
    'sidebar-nav-settings',
  ]);
});

test('uses minimalist sidebar active styling and subtext icons', async () => {
  renderShell();

  const activeItem = await screen.findByTestId('sidebar-nav-overview');
  const activeIcon = await screen.findByTestId('sidebar-nav-overview-icon');
  const inactiveIcon = await screen.findByTestId('sidebar-nav-portfolio-icon');

  expect(activeItem.className).toContain('app-nav-item-active');
  expect(activeItem.className).not.toContain('app-button-primary');
  expect(activeIcon.getAttribute('class')).toContain('app-nav-icon');
  expect(inactiveIcon.getAttribute('class')).toContain('app-nav-icon');
});

test('keeps a compact mobile navigation control visible in the header', async () => {
  renderShell();
  const user = userEvent.setup();

  const toggle = await screen.findByTestId('mobile-navigation-toggle');
  expect(toggle.className).toContain('inline-flex');
  expect(toggle.className.split(/\s+/)).not.toContain('hidden');
  expect(toggle.getAttribute('aria-controls')).toBe('app-shell-navigation');
  expect(toggle.getAttribute('aria-expanded')).toBe('false');
  expect(await screen.findByTestId('mobile-navigation-icon')).toBeTruthy();

  await user.click(toggle);

  expect(toggle.getAttribute('aria-expanded')).toBe('true');
  expect(toggle.getAttribute('aria-label')).toBe('Close navigation');
  const navigation = document.getElementById('app-shell-navigation');
  expect(navigation).toBeTruthy();
  expect(navigation?.className).toContain('z-[100]');
  expect(
    (await screen.findByTestId('mobile-navigation-backdrop')).className,
  ).toContain('z-[90]');
  const drawerClose = within(navigation as HTMLElement)
    .getAllByRole('button', { name: 'Close navigation' })
    .find((button) => button.className.includes('xl:hidden'));
  expect(drawerClose).toBeTruthy();
  expect(document.activeElement).toBe(drawerClose);

  await user.keyboard('{Escape}');
  expect(toggle.getAttribute('aria-expanded')).toBe('false');
  expect(toggle.getAttribute('aria-label')).toBe('Open navigation');
  expect(document.activeElement).toBe(toggle);
});

test('consolidates mobile display preferences behind one compact control', async () => {
  renderShell();
  const user = userEvent.setup();

  const toggle = await screen.findByTestId('mobile-preferences-toggle');
  expect(toggle.className).toContain('h-8');
  expect(toggle.className).toContain('w-8');
  expect(toggle.getAttribute('aria-expanded')).toBe('false');

  await user.click(toggle);
  const preferences = await screen.findByRole('dialog', {
    name: 'Theme · Language',
  });
  expect(toggle.getAttribute('aria-expanded')).toBe('true');

  await user.click(
    within(preferences).getByRole('button', { name: 'Dark theme' }),
  );
  expect(document.documentElement.dataset.theme).toBe('dark');
  expect(window.localStorage.getItem('karkinos.theme')).toBe('dark');
  expect(toggle.getAttribute('aria-expanded')).toBe('false');
  expect(document.activeElement).toBe(toggle);
  expect(preferences.getAttribute('data-motion-state')).toBe('closing');
  expect(preferences.getAttribute('aria-hidden')).toBe('true');
  expect(preferences.hasAttribute('inert')).toBe(true);
  await waitFor(() =>
    expect(document.querySelector('.app-shell-popover')).toBeNull(),
  );
});

test('keeps one branded lockup per responsive shell context', async () => {
  renderShell();

  const brandMarks = await screen.findAllByText('Karkinos');
  const sidebarBrand = brandMarks[0] as HTMLElement;
  const toolbarBrand = brandMarks[1] as HTMLElement;

  expect(sidebarBrand.className).toContain('whitespace-nowrap');
  expect(sidebarBrand.className).toContain('truncate');
  expect(sidebarBrand.closest('.app-brand-lockup')).toBeTruthy();
  expect(screen.getByRole('region', { name: 'Market session' })).toBeTruthy();
  expect(screen.queryByText('Quant workbench')).toBeNull();
  expect(toolbarBrand.closest('.app-toolbar-brand')).toBeTruthy();
  expect(toolbarBrand.closest('.app-toolbar-brand')?.className).toContain(
    'xl:hidden',
  );
});

test('switches interface language from english to chinese', async () => {
  renderShell();
  const user = userEvent.setup();

  await user.click(await screen.findByRole('button', { name: 'Language' }));
  await user.click(await screen.findByRole('menuitemradio', { name: '中文' }));
  const navigation = await screen.findByLabelText('导航');

  expect(await within(navigation).findByText('总览')).toBeTruthy();
  expect(await within(navigation).findByText('组合')).toBeTruthy();
  expect(await within(navigation).findByText('账本')).toBeTruthy();
  expect(await within(navigation).findByText('行情')).toBeTruthy();
  expect(await within(navigation).findByText('策略回测')).toBeTruthy();
  expect(await within(navigation).findByText('证据研究')).toBeTruthy();
  expect(await within(navigation).findByText('风控')).toBeTruthy();
  expect(within(navigation).queryByText('账户事实')).toBeNull();
  expect(await within(navigation).findByText('决策')).toBeTruthy();
  expect(await within(navigation).findByText('运营')).toBeTruthy();
  expect(await within(navigation).findByText('执行')).toBeTruthy();
  expect(await within(navigation).findByText('投资工作台')).toBeTruthy();
  expect(await within(navigation).findByText('研究与验证')).toBeTruthy();
  expect(await within(navigation).findByText('执行与记录')).toBeTruthy();
  expect(await within(navigation).findByText('系统')).toBeTruthy();
  expect(screen.queryByText('全局工具栏')).toBeNull();
  expect(window.localStorage.getItem('karkinos.locale')).toBe('zh');
});

test('localizes grouped navigation without decorative workspace copy', async () => {
  renderShell();
  const user = userEvent.setup();

  await user.click(await screen.findByRole('button', { name: 'Language' }));
  await user.click(await screen.findByRole('menuitemradio', { name: '中文' }));

  const navigation = await screen.findByLabelText('导航');
  const groupTitle = await within(navigation).findByText('投资工作台');
  const overviewNav = await screen.findByTestId('sidebar-nav-overview');

  expect(groupTitle.className).toContain('uppercase');
  expect(overviewNav.className).toContain('font-medium');
  expect(screen.queryByText('量化投研平台')).toBeNull();
});

test('switches theme preference and persists it', async () => {
  const { matchMedia } = renderShell();
  const user = userEvent.setup();

  await user.click(await screen.findByRole('button', { name: 'Dark theme' }));
  expect(document.documentElement.dataset.theme).toBe('dark');
  expect(window.localStorage.getItem('karkinos.theme')).toBe('dark');

  const lightTheme = await screen.findByRole('button', {
    name: 'Light theme',
  });
  await user.click(lightTheme);
  expect(document.documentElement.dataset.theme).toBe('light');
  expect(window.localStorage.getItem('karkinos.theme')).toBe('light');
  expect(lightTheme.className).toContain('bg-[var(--app-surface-overlay)]');
  expect(lightTheme.className).not.toContain('bg-[var(--app-accent-bg)]');

  act(() => {
    matchMedia.setDarkMode(true);
  });
  expect(document.documentElement.dataset.theme).toBe('light');

  await user.click(await screen.findByRole('button', { name: 'System theme' }));
  expect(window.localStorage.getItem('karkinos.theme')).toBeNull();
  expect(document.documentElement.dataset.theme).toBe('dark');

  act(() => {
    matchMedia.setDarkMode(false);
  });
  expect(document.documentElement.dataset.theme).toBe('light');
});

test('keeps the desktop toolbar controls in a single centered row', async () => {
  renderShell({ initialPath: '/portfolio' });

  await screen.findByText('Portfolio page');
  const toolbarShell = document.querySelector(
    '.app-toolbar-shell',
  ) as HTMLElement | null;
  const toolbarRow = toolbarShell?.firstElementChild as HTMLElement | null;
  expect(toolbarShell?.className).toContain('relative');
  expect(toolbarShell?.className).toContain('z-[80]');
  expect(toolbarShell?.className).toContain('overflow-visible');
  expect(toolbarShell?.className).toContain('border-b');
  expect(toolbarShell?.className).not.toContain('backdrop-blur');
  expect(toolbarShell?.className).not.toContain('rounded-');
  expect(toolbarRow).toBeTruthy();
  expect(toolbarRow?.className).toContain('h-12');
  expect(toolbarRow?.className).toContain('items-center');
  expect(toolbarRow?.className).toContain('px-3');

  expect(screen.queryByLabelText('Current workspace')).toBeNull();
  expect(await screen.findByLabelText('Mode: Paper / shadow')).toBeTruthy();
  expect(screen.queryByLabelText(/Evidence: .* · Data: .*/i)).toBeNull();
  expect(screen.getAllByTestId('karkinos-mark')).toHaveLength(2);
  const commandTrigger = await screen.findByTestId('workspace-command-trigger');
  expect(commandTrigger.getAttribute('aria-haspopup')).toBe('dialog');
  expect(commandTrigger.getAttribute('aria-expanded')).toBe('false');

  const accountStatus = await screen.findByLabelText('Account Status');
  expect(accountStatus.className).toContain('app-toolbar-status-rail');
  expect(accountStatus.className).toContain('min-[1360px]:flex');
  expect(document.querySelector('.app-status-footer')).toBeNull();

  const themeSwitcher = await screen.findByRole('group', { name: 'Theme' });
  expect(themeSwitcher.className).toContain('flex-row');
  expect(themeSwitcher.className).toContain('items-center');
  expect(themeSwitcher.className).toContain('app-radius-control');
  expect(themeSwitcher.className).toContain('h-8');

  const languageButton = await screen.findByRole('button', {
    name: 'Language',
  });
  expect(languageButton.className).toContain('h-8');
  expect(languageButton.className).toContain('w-auto');
  expect(languageButton.className).toContain('whitespace-nowrap');
  expect(languageButton.className).toContain('text-xs');
  expect(languageButton.textContent).toBe('English');
});

test('opens a keyboard-accessible route command menu', async () => {
  renderShell();
  const user = userEvent.setup();

  await user.keyboard('{Control>}k{/Control}');
  const dialog = await screen.findByRole('dialog', {
    name: 'Go to workspace',
  });
  const search = within(dialog).getByRole('textbox', {
    name: 'Search routes',
  });
  expect(document.activeElement).toBe(search);

  await user.type(search, 'risk');
  const riskLink = within(dialog).getByRole('link', { name: 'Risk' });
  expect(riskLink).toBeTruthy();
  expect(within(dialog).queryByRole('link', { name: 'Portfolio' })).toBeNull();

  await user.tab({ shift: true });
  expect(document.activeElement).toBe(riskLink);
  await user.tab();
  expect(document.activeElement).toBe(search);

  await user.keyboard('{Escape}');
  expect(screen.queryByRole('dialog', { name: 'Go to workspace' })).toBeNull();
  expect(
    document
      .querySelector('.app-command-backdrop')
      ?.getAttribute('data-motion-state'),
  ).toBe('closing');
  await waitFor(() =>
    expect(document.querySelector('.app-command-backdrop')).toBeNull(),
  );
});

test.each([
  { locale: 'zh' as const, query: 'risk', label: '风控', ticker: 'AAPL' },
  { locale: 'en' as const, query: '风控', label: 'Risk', ticker: '600519' },
])(
  'matches route labels across languages in $locale',
  async ({ locale, query, label, ticker }) => {
    renderShell({ locale });
    const user = userEvent.setup();
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog');
    const search = within(dialog).getByRole('textbox');
    await user.type(search, query);
    expect(
      within(dialog).getByRole('link', { name: label }).getAttribute('href'),
    ).toBe('/risk');
    expect(within(dialog).getAllByRole('link')).toHaveLength(1);
    await user.clear(search);
    await user.type(search, ticker);
    expect(within(dialog).getAllByRole('link')).toHaveLength(1);
    expect(within(dialog).getByRole('link').getAttribute('href')).toContain(
      '/market',
    );
    expect(within(dialog).getByRole('link').textContent).toContain(ticker);
  },
);

test('supports slash shortcut and keyboard arrow navigation in command menu', async () => {
  renderShell();
  const user = userEvent.setup();

  // Test slash shortcut when not in input
  await user.keyboard('/');
  const dialog = await screen.findByRole('dialog', {
    name: 'Go to workspace',
  });
  const search = within(dialog).getByRole('textbox', {
    name: 'Search routes',
  });
  expect(document.activeElement).toBe(search);

  // Initial active item is the first one (Overview)
  const results = within(dialog).getAllByRole('link');
  expect(results[0].getAttribute('data-command-active')).toBe('true');

  // Press ArrowDown to cycle to next item (Portfolio)
  await user.keyboard('{ArrowDown}');
  expect(results[1].getAttribute('data-command-active')).toBe('true');
  expect(results[0].getAttribute('data-command-active')).toBeNull();

  // Press ArrowUp to cycle back to first item (Overview)
  await user.keyboard('{ArrowUp}');
  expect(results[0].getAttribute('data-command-active')).toBe('true');

  // Type a ticker query (e.g. 600519) and verify direct quote jump
  await user.type(search, '600519');
  const directLink = within(dialog).getByRole('link', {
    name: /View 600519 in Market/i,
  });
  expect(directLink).toBeTruthy();
  expect(directLink.getAttribute('data-command-active')).toBe('true');

  await user.keyboard('{Escape}');
  await waitFor(() =>
    expect(
      screen.queryByRole('dialog', { name: 'Go to workspace' }),
    ).toBeNull(),
  );
});

test('surfaces compact persisted status in the desktop toolbar', async () => {
  renderShell({ initialPath: '/portfolio' });

  const statusRail = await screen.findByLabelText('Account Status');
  expect(statusRail.className).toContain('min-[1360px]:flex');
  expect(statusRail.className).toContain('app-toolbar-status-rail');
  expect(within(statusRail).queryByText('Recorded evidence')).toBeNull();
  const valuationStatus = within(statusRail).getByTestId(
    'status-pill-valuation',
  );
  const marketStatus = within(statusRail).getByTestId('status-pill-market');
  expect(valuationStatus).toBeTruthy();
  expect(marketStatus).toBeTruthy();
  const valuationShell = valuationStatus.closest('.group');
  const marketShell = marketStatus.closest('.group');
  expect(valuationShell?.className).toContain('h-7');
  expect(valuationShell?.className).not.toContain('w-[11.5rem]');
  expect(valuationShell?.className).toContain('border-r');
  expect(valuationStatus.className).toContain('text-xs');
  expect(valuationStatus.className).toContain('whitespace-nowrap');
  expect(marketShell?.className).toContain('h-7');
  expect(marketShell?.className).not.toContain('w-[11.5rem]');
  expect(marketShell?.className).toContain('border-r');
  expect(marketStatus.className).toContain('text-xs');
  expect(marketStatus.className).toContain('whitespace-nowrap');
  expect(
    within(statusRail).queryByRole('button', {
      name: 'Refresh quotes: Market',
    }),
  ).toBeNull();
  expect(within(statusRail).queryByTestId('status-pill-ledger')).toBeNull();
  expect(within(statusRail).queryByTestId('status-pill-broker')).toBeNull();
  expect(within(statusRail).queryByRole('link', { name: 'Market' })).toBeNull();
  expect(
    within(statusRail).queryByRole('link', { name: 'Execution' }),
  ).toBeNull();
});

test('defers laptop status projections until the compact status entry opens', async () => {
  const user = userEvent.setup();
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = input.toString();
    if (url.includes('/api/portfolio/overview')) {
      return jsonResponse(defaultOverview);
    }
    if (url.includes('/api/market/data-health')) {
      return jsonResponse(defaultMarketHealth);
    }
    return new Response('Not found', { status: 404 });
  });
  const { matchMedia } = renderShell({
    initialPath: '/portfolio',
    fetchImpl: fetchMock,
    wideStatusRail: false,
  });

  expect(await screen.findByText('Portfolio page')).toBeTruthy();
  expect(
    fetchMock.mock.calls.some(([input]) =>
      input.toString().includes('/api/portfolio/overview'),
    ),
  ).toBe(false);
  expect(
    fetchMock.mock.calls.some(([input]) =>
      input.toString().includes('/api/market/data-health'),
    ),
  ).toBe(false);

  const compactStatus = await screen.findByTestId('compact-status-trigger');
  expect(compactStatus.getAttribute('aria-expanded')).toBe('false');
  await user.click(compactStatus);

  expect(compactStatus.getAttribute('aria-expanded')).toBe('true');
  expect(
    await screen.findByRole('dialog', { name: 'Account Status' }),
  ).toBeTruthy();

  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([input]) =>
        input.toString().includes('/api/portfolio/overview'),
      ),
    ).toBe(true),
  );
  expect(
    fetchMock.mock.calls.some(([input]) =>
      input.toString().includes('/api/market/data-health'),
    ),
  ).toBe(true);

  await user.keyboard('{Escape}');
  expect(screen.queryByRole('dialog', { name: 'Account Status' })).toBeNull();

  act(() => matchMedia.setWideStatusRail(true));
  expect(screen.queryByTestId('compact-status-trigger')).toBeNull();
  expect(await screen.findByLabelText('Account Status')).toBeTruthy();
});

test('offers primary mobile tasks without shrinking the complete drawer', async () => {
  renderShell();
  const user = userEvent.setup();

  const primaryNavigation = await screen.findByLabelText('Primary navigation');
  expect(
    within(primaryNavigation).getByRole('link', { name: 'Overview' }),
  ).toBeTruthy();
  expect(
    within(primaryNavigation).getByRole('link', { name: 'Portfolio' }),
  ).toBeTruthy();
  expect(
    within(primaryNavigation).getByRole('link', { name: 'Decision' }),
  ).toBeTruthy();
  expect(
    within(primaryNavigation).getByRole('link', { name: 'Research' }),
  ).toBeTruthy();
  const moreButton = within(primaryNavigation).getByRole('button', {
    name: 'More',
  });
  expect(moreButton.getAttribute('aria-expanded')).toBe('false');

  await user.click(moreButton);

  expect(moreButton.getAttribute('aria-expanded')).toBe('true');
  expect(await screen.findByLabelText('Navigation')).toBeTruthy();
  expect(await screen.findByTestId('sidebar-nav-operations')).toBeTruthy();
});

test('keeps app shell overflow from clipping responsive content', async () => {
  renderShell();

  expect(await screen.findByText('Overview page')).toBeTruthy();

  const root = document.querySelector('.app-root') as HTMLElement | null;
  const frame = document.querySelector(
    '.app-shell-frame',
  ) as HTMLElement | null;
  const main = document.querySelector('.app-shell-main') as HTMLElement | null;
  const content = document.querySelector(
    '.app-shell-content',
  ) as HTMLElement | null;
  const contentInner = content?.firstElementChild as HTMLElement | null;

  expect(root).toBeTruthy();
  expect(frame).toBeTruthy();
  expect(main).toBeTruthy();
  expect(content).toBeTruthy();
  expect(contentInner).toBeTruthy();

  expect(root?.className).not.toContain('overflow-hidden');
  expect(main?.className).not.toContain('overflow-hidden');
  expect(frame?.className).toContain('min-w-0');
  expect(main?.className).toContain('min-w-0');
  expect(content?.className).toContain('min-w-0');
  expect(content?.className).toContain('overflow-y-auto');
  expect(content?.className).toContain('overflow-x-hidden');
  expect(content?.className).not.toContain('overflow-x-auto');
  expect(content?.className).toContain('[contain:layout_paint]');
  expect(contentInner?.className).toContain('min-w-0');
});

test('restores independent workspace scroll positions across routes', async () => {
  renderShell();
  const user = userEvent.setup();
  expect(await screen.findByText('Overview page')).toBeTruthy();
  const content = document.querySelector('.app-shell-content') as HTMLElement;

  content.scrollLeft = 9;
  content.scrollTop = 128;
  await user.click(await screen.findByTestId('sidebar-nav-portfolio'));
  expect(await screen.findByText('Portfolio page')).toBeTruthy();
  expect(content.scrollLeft).toBe(0);
  expect(content.scrollTop).toBe(0);

  content.scrollLeft = 3;
  content.scrollTop = 44;
  await user.click(await screen.findByTestId('sidebar-nav-overview'));
  expect(await screen.findByText('Overview page')).toBeTruthy();
  expect(content.scrollLeft).toBe(9);
  expect(content.scrollTop).toBe(128);

  await user.click(await screen.findByTestId('sidebar-nav-portfolio'));
  expect(await screen.findByText('Portfolio page')).toBeTruthy();
  expect(content.scrollLeft).toBe(3);
  expect(content.scrollTop).toBe(44);
});

test('uses full language names and fluid menu width', async () => {
  renderShell();
  const user = userEvent.setup();

  const languageButton = await screen.findByRole('button', {
    name: 'Language',
  });
  expect(languageButton.className).toContain('w-auto');
  expect(languageButton.className).toContain('px-2.5');
  expect(languageButton.textContent).toBe('English');

  await user.click(languageButton);

  expect(languageButton.className).toContain('bg-[var(--app-surface-overlay)]');
  expect(languageButton.className).not.toContain(
    'border-[var(--app-accent-border)]',
  );

  const menu = await screen.findByRole('menu', { name: 'Language' });
  expect(menu.className).toContain('min-w-max');
  expect(
    await screen.findByRole('menuitemradio', { name: 'English' }),
  ).toBeTruthy();
  expect(
    await screen.findByRole('menuitemradio', { name: '中文' }),
  ).toBeTruthy();

  await user.keyboard('{Escape}');
  expect(document.activeElement).toBe(languageButton);
  const closingMenu = document.querySelector(
    '.app-shell-popover[role="menu"]',
  ) as HTMLElement | null;
  expect(closingMenu).toBeTruthy();
  expect(closingMenu?.getAttribute('data-motion-state')).toBe('closing');
  expect(closingMenu?.getAttribute('aria-hidden')).toBe('true');
  await waitFor(() =>
    expect(document.querySelector('.app-shell-popover')).toBeNull(),
  );
});

test('shows cached quote status and valuation time from account overview', async () => {
  vi.setSystemTime(new Date('2026-09-22T12:00:00+08:00'));
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    overview: {
      ...defaultOverview,
      quote_status: 'stale',
      valuation_timestamp: '2026-05-16T22:40:00+08:00',
    },
  });
  const user = userEvent.setup();

  expect((await screen.findAllByText('缓存行情')).length).toBeGreaterThan(0);
  expect(await screen.findByText('05-16 22:40')).toBeTruthy();
  const valuationStatus = await screen.findByTestId('status-pill-valuation');
  await user.click(valuationStatus);
  expect(valuationStatus.className).toContain(
    'bg-[var(--app-surface-overlay)]',
  );
  expect(valuationStatus.className).not.toContain(
    'border-[var(--app-accent-border)]',
  );
  expect(
    valuationStatus
      .querySelector('[data-status-chip-part="chevron"]')
      ?.getAttribute('class'),
  ).toContain('rotate-180');
  const valuationDialog = await screen.findByRole('dialog', { name: '净值' });
  expect(within(valuationDialog).getByText('估值 05-16 22:40')).toBeTruthy();
  const valuationPopover = valuationDialog.closest(
    '.app-status-popover-root',
  ) as HTMLElement | null;
  expect(valuationPopover?.className).toContain('top-[calc(100%+8px)]');
  expect(valuationPopover?.className).toContain('z-[90]');
  expect(valuationPopover?.getAttribute('data-popup-placement')).toBe('bottom');
  expect(screen.queryByText('行情实时')).toBeNull();
  expect(screen.queryByText('估值已启用')).toBeNull();
  expect(screen.queryByText('账本已同步')).toBeNull();

  await user.click(valuationStatus);
  const closingPopover = document.querySelector(
    '.app-status-popover-root',
  ) as HTMLElement | null;
  expect(closingPopover?.getAttribute('data-motion-state')).toBe('closing');
  expect(closingPopover?.getAttribute('aria-hidden')).toBe('true');
  expect(closingPopover?.hasAttribute('inert')).toBe(true);
  await waitFor(() =>
    expect(document.querySelector('.app-status-popover-root')).toBeNull(),
  );

  await user.click(valuationStatus);
  expect(await screen.findByRole('dialog', { name: '净值' })).toBeTruthy();
  await user.keyboard('{Escape}');
  await waitFor(() =>
    expect(screen.queryByRole('dialog', { name: '净值' })).toBeNull(),
  );
  expect(document.activeElement).toBe(valuationStatus);

  await user.hover(valuationStatus);
  expect(screen.getByText('查看估值详情')).toBeTruthy();
  await user.click(valuationStatus);
  expect(screen.queryByText('查看估值详情')).toBeNull();
  expect(await screen.findByRole('dialog', { name: '净值' })).toBeTruthy();
  await user.click(await screen.findByText('Portfolio page'));
  await waitFor(() =>
    expect(screen.queryByRole('dialog', { name: '净值' })).toBeNull(),
  );
});

test('keeps compact header status read-only and provider-free', async () => {
  vi.setSystemTime(new Date('2026-09-22T12:00:00+08:00'));
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = input.toString();
    if (url.includes('/api/portfolio/overview')) {
      return jsonResponse(defaultOverview);
    }
    if (url.includes('/api/market/data-health')) {
      return jsonResponse({
        ...defaultMarketHealth,
        source_health: 'cache',
        provider_status: 'cache',
        refresh_policy: 'live',
        latest_quote_timestamp: '2026-05-16T22:40:01+08:00',
      });
    }
    return new Response('Not found', { status: 404 });
  });
  renderShell({ initialPath: '/portfolio', fetchImpl: fetchMock });
  const user = userEvent.setup();
  const marketStatus = await screen.findByTestId('status-pill-market');
  await waitFor(() =>
    expect(marketStatus.getAttribute('aria-label')).toContain('22:40'),
  );
  await user.click(marketStatus);

  expect(
    fetchMock.mock.calls.some(([input]) =>
      input.toString().includes('/api/market/quotes/refresh'),
    ),
  ).toBe(false);
  const marketDialog = await screen.findByRole('dialog', { name: 'Market' });
  expect(within(marketDialog).getByText('Last status check')).toBeTruthy();
  expect(within(marketDialog).getByText('05-16 22:40')).toBeTruthy();
});

test('shows cache-only market state from data health', async () => {
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    marketHealth: {
      quotes: [],
      market_open: false,
      refresh_policy: 'cache_only',
    },
  });

  expect(await screen.findByText('市场休市')).toBeTruthy();
});

test('shows closed market with healthy cached quotes as available', async () => {
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    marketHealth: {
      quotes: [],
      market_open: false,
      refresh_policy: 'cache_only',
      source_health: 'live',
      stale_symbols_count: 0,
    },
  });

  expect(await screen.findByText('市场休市')).toBeTruthy();
  expect(
    screen.getByTestId('status-pill-market-indicator').style.backgroundColor,
  ).toBe('var(--app-success-indicator)');
});

test('shows cache-only open-market state without claiming live quotes', async () => {
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    marketHealth: {
      quotes: [],
      market_open: true,
      refresh_policy: 'cache_only',
    },
  });

  expect(await screen.findByText('缓存行情')).toBeTruthy();
  expect(screen.queryByText('行情实时')).toBeNull();
});

test('shows cached market status when source health is cache during live policy', async () => {
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    marketHealth: {
      market_open: true,
      refresh_policy: 'live',
      source_health: 'cache',
      provider_status: 'cache',
      stale_symbols_count: 1,
    },
  });

  expect(await screen.findByText('缓存行情')).toBeTruthy();
  expect(screen.queryByText('行情实时')).toBeNull();
});

test('does not report ready states while status queries are loading', async () => {
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    fetchImpl: vi.fn(() => new Promise<Response>(() => {})),
  });

  expect((await screen.findAllByText('检查中')).length).toBeGreaterThan(0);
  expect(screen.queryByText('券商接口可用')).toBeNull();
  expect(screen.queryByText('估值可用')).toBeNull();
  expect(screen.queryByText('行情可用')).toBeNull();
});

test('shows degraded states when status APIs fail', async () => {
  renderShell({
    initialPath: '/portfolio',
    locale: 'zh',
    fetchImpl: vi.fn(async () => {
      throw new Error('offline');
    }),
  });

  expect(await screen.findByText('估值异常')).toBeTruthy();
  expect(await screen.findByText('行情异常')).toBeTruthy();
  expect(screen.queryByText('券商接口可用')).toBeNull();
});

test('shows market status details without simulated latency', async () => {
  renderShell({ initialPath: '/portfolio' });
  const user = userEvent.setup();

  await user.click(await screen.findByTestId('status-pill-market'));

  const dialog = await screen.findByRole('dialog', {
    name: 'Market',
  });
  expect(dialog).toBeTruthy();
  expect(within(dialog).getByText('Market open')).toBeTruthy();
  expect(screen.queryByText('42ms')).toBeNull();
});

test('toggles mobile navigation from the global toolbar', async () => {
  renderShell();
  const user = userEvent.setup();

  const openButton = (
    await screen.findAllByRole('button', { name: 'Open navigation' })
  ).find((button) => button.hasAttribute('aria-expanded'));
  expect(openButton).toBeTruthy();
  if (!openButton) {
    return;
  }
  expect(openButton.getAttribute('aria-expanded')).toBe('false');

  await user.click(openButton);

  expect(
    (await screen.findAllByRole('button', { name: 'Close navigation' })).length,
  ).toBeGreaterThan(0);
  expect(openButton.getAttribute('aria-expanded')).toBe('true');
  expect(await screen.findByLabelText('Navigation')).toBeTruthy();
});

test('Overview keeps the shared financial status rail in the global toolbar', async () => {
  const fetchMock = vi.fn(async () => jsonResponse(defaultOverview));
  renderShell({ fetchImpl: fetchMock });
  await screen.findByText('Overview page');
  expect(await screen.findByTestId('status-pill-market')).toBeTruthy();
  expect(await screen.findByTestId('status-pill-valuation')).toBeTruthy();
  expect(screen.queryByTestId('compact-status-trigger')).toBeNull();
  expect(fetchMock).toHaveBeenCalled();
  expect(screen.getByTestId('sidebar-nav-market').getAttribute('href')).toBe(
    '/market',
  );
});

test('allows triggering quote refresh directly from the global toolbar', async () => {
  let refreshed = false;
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof Request
          ? input.url
          : input.toString();
    if (url.includes('/api/account/overview')) {
      return jsonResponse(defaultOverview);
    }
    if (url.includes('/api/market/quotes/refresh')) {
      refreshed = true;
      return jsonResponse({
        quote_status: 'live',
        refreshed: [{ symbol: '600519.SH', status: 'live' }],
        skipped: [],
        failed: [],
      });
    }
    if (url.includes('/api/market/health')) {
      return jsonResponse({
        ...defaultMarketHealth,
        latest_quote_timestamp: refreshed
          ? '2026-05-16T22:45:00+08:00'
          : '2026-05-16T22:40:00+08:00',
      });
    }
    return new Response('Not found', { status: 404 });
  });

  renderShell({ initialPath: '/portfolio', fetchImpl: fetchMock });
  const user = userEvent.setup();

  const refreshButton = await screen.findByTestId(
    'toolbar-refresh-market-button',
  );
  expect(refreshButton).toBeTruthy();
  expect(refreshed).toBe(false);

  await user.click(refreshButton);

  await waitFor(() => {
    expect(refreshed).toBe(true);
  });
  expect(
    fetchMock.mock.calls.some(([input]) =>
      input.toString().includes('/api/market/quotes/refresh'),
    ),
  ).toBe(true);
});
