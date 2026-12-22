import { expect, test } from '@playwright/test';
import { installOverviewFixture } from './overview-fixture';

test('mobile navigation keeps keyboard focus inside and releases the workspace at desktop size', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/portfolio');
  const trigger = page.getByTestId('mobile-navigation-toggle');
  await trigger.click();
  const navigation = page.locator('#app-shell-navigation');
  await expect(navigation).toHaveAttribute('aria-modal', 'true');
  await expect(page.locator('.app-shell-main')).toHaveAttribute('inert', '');
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Shift+Tab');
  await expect(page.getByTestId('sidebar-nav-settings')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(
    navigation.getByRole('link', { name: /Public home|公开首页/ }),
  ).toBeFocused();
  await expect(page.getByTestId('sidebar-nav-portfolio')).toHaveAttribute(
    'aria-current',
    'page',
  );
  await page.keyboard.press('Escape');
  await expect(trigger).toBeFocused();
  await expect(page.locator('.app-shell-main')).not.toHaveAttribute('inert');
  await trigger.click();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.locator('.app-shell-main')).not.toHaveAttribute('inert');
  await expect(navigation).not.toHaveAttribute('aria-modal');
});

const desktopViewports = [
  { width: 1360, height: 900 },
  { width: 1280, height: 800 },
];

test('desktop shell defaults to labeled business groups and remains collapsible', async ({
  page,
}) => {
  for (const viewport of desktopViewports) {
    await page.setViewportSize(viewport);
    await page.goto('/portfolio');

    const sidebar = page.locator('#app-shell-navigation');
    const header = page.locator('.app-toolbar-shell');
    const statusRail = page.locator('.app-toolbar-status-rail');
    await expect(sidebar).toBeVisible();
    const wideStatusRail = viewport.width >= 1360;
    if (wideStatusRail) {
      await expect(statusRail).toBeVisible();
      await expect(page.getByTestId('compact-status-trigger')).toHaveCount(0);
    } else {
      await expect(statusRail).toBeHidden();
      await expect(page.getByTestId('compact-status-trigger')).toBeVisible();
    }
    for (const group of [
      'Investment',
      'Research & validation',
      'Execution & records',
      'System',
    ]) {
      await expect(page.getByText(group, { exact: true })).toBeVisible();
    }
    await expect(page.getByTestId('sidebar-nav-overview')).toContainText(
      'Overview',
    );
    await expect(page.getByText('Workspace toolbar')).toHaveCount(0);
    await expect(page.getByTestId('workspace-command-trigger')).toBeVisible();
    if (wideStatusRail) {
      await expect(page.locator('.app-toolbar-state')).toBeVisible();
    } else {
      await expect(page.locator('.app-toolbar-state')).toBeHidden();
    }
    if (wideStatusRail) {
      await expect(
        statusRail.getByTestId('status-pill-valuation'),
      ).toBeVisible();
      await expect(statusRail.getByTestId('status-pill-market')).toBeVisible();
    }
    await expect(
      page.getByRole('button', { name: /Refresh quotes: Market/ }),
    ).toHaveCount(0);

    const shellGeometry = await page.evaluate(() => {
      const sidebarElement = document.querySelector(
        '#app-shell-navigation',
      ) as HTMLElement;
      const headerElement = document.querySelector(
        '.app-toolbar-shell',
      ) as HTMLElement;
      const headerStyle = getComputedStyle(headerElement);
      return {
        sidebarWidth: sidebarElement.getBoundingClientRect().width,
        headerHeight: headerElement.getBoundingClientRect().height,
        headerTop: headerElement.getBoundingClientRect().top,
        headerRadius: headerStyle.borderRadius,
        backdropFilter: headerStyle.backdropFilter,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      };
    });
    expect(shellGeometry.sidebarWidth).toBeGreaterThanOrEqual(200);
    expect(shellGeometry.headerHeight).toBe(49);
    expect(shellGeometry.headerTop).toBe(0);
    expect(shellGeometry.headerRadius).toBe('0px');
    expect(shellGeometry.backdropFilter).toBe('none');
    expect(shellGeometry.documentOverflow).toBeLessThanOrEqual(0);

    await page.getByRole('button', { name: 'Close navigation' }).click();
    await expect
      .poll(async () => (await sidebar.boundingBox())?.width)
      .toBe(56);
  }
});

test('tall desktops keep the trading date and observed time beside the market session', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1728, height: 1328 });
  const stamp = '2026-12-22T02:48:00Z';
  await page.clock.setFixedTime(new Date(stamp));
  await page.addInitScript(() =>
    window.localStorage.setItem('karkinos.locale', 'zh'),
  );
  await page.route('**/api/health/readiness', (route) =>
    route.fulfill({
      json: {
        as_of: stamp,
        market_session: {
          market_date: '2026-12-22',
          status: 'open',
          is_open: true,
        },
      },
    }),
  );
  await page.goto('/overview');
  const sidebar = page.locator('#app-shell-navigation');
  const session = sidebar.getByRole('region', { name: '市场状态' });
  await expect(session.getByText('交易中')).toBeVisible();
  await expect(session.getByText('10:48')).toBeVisible();
  await expect(session.getByText('2026-12-22')).toBeVisible();
  const brand = sidebar.getByRole('link', { name: '公开首页' });
  const toolbar = page.locator('.app-toolbar-shell');
  const brandCenter = await brand.evaluate(
    (el) => el.getBoundingClientRect().top + el.clientHeight / 2,
  );
  const toolbarCenter = await toolbar.evaluate(
    (el) => el.getBoundingClientRect().top + el.clientHeight / 2,
  );
  expect(Math.abs(brandCenter - toolbarCenter)).toBeLessThanOrEqual(1);
  const context = session.getByText('盘中跟踪');
  const overview = sidebar.getByRole('link', { name: '总览' });
  await expect(context).toBeVisible();
  const contextBottom = await context.evaluate(
    (el) => el.getBoundingClientRect().bottom,
  );
  expect(contextBottom).toBeLessThan(
    await overview.evaluate((el) => el.getBoundingClientRect().top),
  );

  const navigation = sidebar.getByRole('navigation');
  const firstGroup = navigation.getByRole('group', { name: '投资工作台' });
  const nextGroup = navigation.getByRole('group', { name: '研究与验证' });
  const [first, second] = await firstGroup
    .getByRole('link')
    .evaluateAll((links) => links.map((link) => link.getBoundingClientRect()));
  const rowGap = second.top - first.bottom;
  const sectionGap =
    (await nextGroup.evaluate((el) => el.getBoundingClientRect().top)) -
    (await firstGroup.evaluate((el) => el.getBoundingClientRect().bottom));
  expect(rowGap).toBeGreaterThan(0);
  expect(sectionGap).toBeGreaterThan(rowGap);
  expect(
    await navigation.evaluate((el) => el.scrollHeight - el.clientHeight),
  ).toBe(0);
});

test('session, compact rail and mobile drawer retain the same portfolio context', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  const stamp = '2026-12-21T21:20:00+08:00';
  await page.clock.setFixedTime(new Date(stamp));
  await page.addInitScript(() =>
    window.localStorage.setItem('karkinos.locale', 'zh'),
  );
  await page.route('**/api/health/readiness', (route) =>
    route.fulfill({
      json: {
        as_of: stamp,
        market_session: {
          market_date: '2026-12-21',
          status: 'after_close',
          is_open: false,
        },
      },
    }),
  );
  await page.goto('/portfolio');
  const sidebar = page.locator('#app-shell-navigation');
  await expect(sidebar.getByText('已收盘')).toBeVisible();
  await expect(sidebar.getByText('晚间复盘')).toBeVisible();
  const navigation = sidebar.getByRole('navigation');
  await expect(navigation.getByRole('link')).toHaveCount(11);
  expect(
    await navigation.evaluate((n) => n.scrollHeight - n.clientHeight),
  ).toBe(0);
  const toggle = sidebar.getByRole('button', { name: '关闭导航' });
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(sidebar).toHaveAttribute('data-desktop-expanded', 'false');
  await expect(sidebar.getByText('已收盘')).toBeHidden();
  const active = sidebar.getByRole('link', { name: '组合', exact: true });
  await expect(active).toHaveAttribute('aria-current', 'page');
  await expect.poll(() => sidebar.evaluate((el) => el.offsetWidth)).toBe(56);
  const offset = await page
    .getByTestId('sidebar-nav-portfolio-icon')
    .evaluate((icon) => {
      const bounds = icon.getBoundingClientRect();
      const rail = icon.closest('aside')!.getBoundingClientRect();
      return Math.abs(
        bounds.left + bounds.width / 2 - rail.left - rail.width / 2,
      );
    });
  expect(offset).toBeLessThanOrEqual(1);
  await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  await expect(active).toBeFocused();
  await expect(active.getByText('组合')).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByTestId('mobile-navigation-toggle').click();
  await expect(active.getByText('组合')).toBeVisible();
  await expect(sidebar.getByText('已收盘')).toBeVisible();
  const rows = await navigation
    .getByRole('link')
    .evaluateAll((links) => links.map((link) => link.getBoundingClientRect()));
  expect(
    rows.every(
      (row, i) =>
        row.height >= 44 && (i === 0 || row.top >= rows[i - 1].bottom),
    ),
  ).toBe(true);
  await sidebar.getByRole('link', { name: '风控' }).click();
  await expect(page).toHaveURL(/\/risk$/);
  await expect(sidebar).toBeHidden();
  await expect(page.locator('.app-shell-main')).not.toHaveAttribute('inert');
});

test('laptop routes defer toolbar projections until the compact status entry opens', async ({
  page,
}) => {
  const requestedApiPaths: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname.startsWith('/api/')) {
      requestedApiPaths.push(url.pathname);
    }
  });

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/risk');
  await expect(page.getByTestId('risk-loading-workspace')).toHaveCount(0, {
    timeout: 15_000,
  });
  await expect(page.locator('.app-toolbar-status-rail')).toBeHidden();
  const compactStatus = page.getByTestId('compact-status-trigger');
  await expect(compactStatus).toBeVisible();
  await expect(compactStatus).toHaveAttribute('aria-expanded', 'false');
  expect(requestedApiPaths).not.toContain('/api/portfolio/overview');
  expect(requestedApiPaths).not.toContain('/api/market/data-health');

  await compactStatus.click();
  await expect(compactStatus).toHaveAttribute('aria-expanded', 'true');
  await expect(
    page.getByRole('dialog', { name: 'Account Status' }),
  ).toBeVisible();
  await expect
    .poll(() => requestedApiPaths.includes('/api/portfolio/overview'))
    .toBe(true);
  expect(requestedApiPaths).toContain('/api/market/data-health');

  await page.keyboard.press('Escape');
  await expect(
    page.getByRole('dialog', { name: 'Account Status' }),
  ).toHaveCount(0);

  await page.setViewportSize({ width: 1360, height: 900 });
  await expect(page.locator('.app-toolbar-status-rail')).toBeVisible();
  await expect(compactStatus).toHaveCount(0);
});

test('workspace routes start at the top and restore prior scroll on browser history', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto('/overview');
  await page.addStyleTag({
    content: '.app-route-stage { min-height: 1400px; }',
  });

  const content = page.locator('.app-shell-content');
  await expect(content).toBeVisible();
  const savedScrollTop = await content.evaluate((element) => {
    element.scrollTop = Math.min(
      320,
      element.scrollHeight - element.clientHeight,
    );
    return element.scrollTop;
  });
  expect(savedScrollTop).toBeGreaterThan(0);

  await page.getByRole('link', { name: 'Risk', exact: true }).click();
  await expect(page).toHaveURL(/\/risk$/);
  await expect
    .poll(() => content.evaluate((element) => element.scrollTop))
    .toBe(0);

  await page.goBack();
  await expect(page).toHaveURL(/\/overview$/);
  await expect
    .poll(() => content.evaluate((element) => element.scrollTop))
    .toBe(savedScrollTop);
});

test('workspace command menu navigates without adding execution authority', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/overview');
  const commandTrigger = page.getByTestId('workspace-command-trigger');
  await expect(commandTrigger).toBeVisible();
  await expect(commandTrigger).toHaveAttribute('aria-expanded', 'false');

  await page.keyboard.press('Control+k');
  const commandMenu = page.getByRole('dialog', { name: 'Go to workspace' });
  await expect(commandMenu).toBeVisible();
  const search = commandMenu.getByRole('textbox', { name: 'Search routes' });
  await expect(search).toBeFocused();
  await search.fill('risk');
  await commandMenu.getByRole('link', { name: 'Risk' }).click();

  await expect(page).toHaveURL(/\/risk$/);
  await expect(commandMenu).toHaveCount(0);
  await expect(
    page.getByRole('heading', { name: 'Risk control center' }),
  ).toBeVisible();
});

test('a delayed route chunk replaces the prior page with non-interactive pending state', async ({
  page,
}) => {
  let markOperationsChunkRequested = () => undefined;
  const operationsChunkRequested = new Promise<void>((resolve) => {
    markOperationsChunkRequested = resolve;
  });
  let releaseOperationsChunk = () => undefined;
  const operationsChunkRelease = new Promise<void>((resolve) => {
    releaseOperationsChunk = resolve;
  });

  await page.route(
    /\/assets\/operations-page-[^/]+\.js(?:\?.*)?$/,
    async (route) => {
      markOperationsChunkRequested();
      await operationsChunkRelease;
      await route.continue();
    },
  );

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/overview');
  const overviewControl = page
    .getByTestId('overview-performance-card')
    .getByRole('button')
    .first();
  await expect(overviewControl).toBeVisible({ timeout: 15_000 });

  const operationsLink = page.getByRole('link', {
    name: 'Operations',
    exact: true,
  });
  await operationsLink.evaluate((element) => (element as HTMLElement).click());
  await operationsChunkRequested;

  try {
    const pending = page.getByTestId('route-pending');
    await expect(pending).toBeVisible();
    await expect(pending).toHaveAttribute('aria-busy', 'true');
    await expect(pending.getByRole('status')).toContainText(
      'Loading Karkinos…',
    );
    await expect(overviewControl).toHaveCount(0);
    await expect(
      pending.locator('a, button, input, select, textarea, [role="button"]'),
    ).toHaveCount(0);
  } finally {
    releaseOperationsChunk();
  }

  await expect(page).toHaveURL(/\/operations$/);
  await expect(
    page.getByRole('heading', { name: 'Operations review' }),
  ).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('route-pending')).toHaveCount(0);
});

test('desktop keyboard order reaches a named command with a visible focus ring', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/settings');
  await expect(
    page.getByRole('heading', { name: 'Configuration register' }),
  ).toBeVisible();

  const focusSequence: Array<{
    name: string;
    outlineStyle: string;
    outlineWidth: number;
    testId: string | null;
  }> = [];
  for (let step = 0; step < 24; step += 1) {
    await page.keyboard.press('Tab');
    const focused = await page.evaluate(() => {
      const element = document.activeElement as HTMLElement | null;
      const style = element ? getComputedStyle(element) : null;
      return {
        name:
          element?.getAttribute('aria-label') ??
          element?.textContent?.trim().replace(/\s+/g, ' ') ??
          '',
        outlineStyle: style?.outlineStyle ?? 'none',
        outlineWidth: Number.parseFloat(style?.outlineWidth ?? '0'),
        testId: element?.getAttribute('data-testid') ?? null,
      };
    });
    focusSequence.push(focused);
    if (focused.testId === 'workspace-command-trigger') {
      break;
    }
  }

  const commandFocus = focusSequence.find(
    (entry) => entry.testId === 'workspace-command-trigger',
  );
  expect(commandFocus).toBeDefined();
  expect(commandFocus?.name).toBe('Go to a workspace route');
  expect(commandFocus?.outlineStyle).not.toBe('none');
  expect(commandFocus?.outlineWidth).toBeGreaterThanOrEqual(2);
});

test('desktop utility controls align and overview holdings avoid partial columns', async ({
  page,
}) => {
  await installOverviewFixture(page);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.addInitScript(() => {
    window.localStorage.setItem('karkinos.locale', 'zh');
  });
  await page.goto('/overview');
  await page.getByRole('button', { name: '浅色主题' }).click();
  await expect(page.getByTestId('overview-holdings-section')).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.locator('.app-toolbar-status-rail')).toBeHidden();
  await expect(page.locator('.app-toolbar-state')).toBeHidden();

  const laptopGeometry = await page.evaluate(() => {
    const holdingsSection = document.querySelector(
      '[data-testid="overview-holdings-section"]',
    ) as HTMLElement;
    const dashboardScroll = holdingsSection.querySelector(
      '[data-testid="positions-table-scroll"]',
    ) as HTMLElement | null;
    const dashboardOverflowTarget = dashboardScroll ?? holdingsSection;
    const toolbarControls = [
      document.querySelector('.app-command-trigger') as HTMLElement,
      document.querySelector('.app-theme-switcher') as HTMLElement,
      document.querySelector('.app-language-control') as HTMLElement,
    ].map((element) => element.getBoundingClientRect());
    const commandBox = toolbarControls[0];

    return {
      dashboardOverflow:
        dashboardOverflowTarget.scrollWidth -
        dashboardOverflowTarget.clientWidth,
      commandWidth: commandBox.width,
      toolbarHeights: toolbarControls.map((box) => box.height),
      toolbarCenters: toolbarControls.map((box) => box.top + box.height / 2),
    };
  });

  expect(laptopGeometry.dashboardOverflow).toBeLessThanOrEqual(0);
  expect(laptopGeometry.commandWidth).toBe(196);
  expect(laptopGeometry.toolbarHeights).toEqual([32, 32, 32]);
  expect(
    Math.max(...laptopGeometry.toolbarCenters) -
      Math.min(...laptopGeometry.toolbarCenters),
  ).toBeLessThanOrEqual(1);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/portfolio');
  await expect(page.locator('.app-toolbar-status-rail')).toBeVisible();
  await expect(page.getByTestId('status-pill-valuation')).not.toHaveAttribute(
    'aria-label',
    /检查中/,
  );
  await expect(page.getByTestId('status-pill-market')).not.toHaveAttribute(
    'aria-label',
    /检查中/,
  );

  const wideGeometry = await page.evaluate(() => {
    const valuation = document.querySelector(
      '[data-testid="status-pill-valuation"]',
    ) as HTMLElement;
    const market = document.querySelector(
      '[data-testid="status-pill-market"]',
    ) as HTMLElement;
    const value = valuation.querySelector(
      '[data-status-chip-part="value"]',
    ) as HTMLElement;
    const meta = valuation.querySelector(
      '[data-status-chip-part="meta"]',
    ) as HTMLElement;
    const command = document.querySelector(
      '.app-command-trigger',
    ) as HTMLElement;
    return {
      statusValueWidth: value.getBoundingClientRect().width,
      statusValueClipped: value.scrollWidth > value.clientWidth,
      statusMetaDisplay: getComputedStyle(meta).display,
      marketAccessibleName: market.getAttribute('aria-label'),
      marketCommandGap:
        command.getBoundingClientRect().left -
        market.getBoundingClientRect().right,
      commandWidth: command.getBoundingClientRect().width,
    };
  });

  expect(wideGeometry.statusValueWidth).toBeGreaterThan(0);
  expect(wideGeometry.statusValueClipped).toBe(false);
  expect(wideGeometry.statusMetaDisplay).not.toBe('none');
  expect(wideGeometry.marketAccessibleName).not.toContain('检查中');
  expect(wideGeometry.marketCommandGap).toBeGreaterThanOrEqual(12);
  expect(wideGeometry.commandWidth).toBe(240);

  const valuationStatus = page.getByTestId('status-pill-valuation');
  await valuationStatus.hover();
  await expect(page.getByText('查看估值详情', { exact: true })).toBeVisible();
  await valuationStatus.focus();
  await expect(valuationStatus).toBeFocused();
  await valuationStatus.click();
  const valuationDialog = page.getByRole('dialog', { name: '净值' });
  await expect(valuationDialog).toBeVisible();
  await expect(page.getByText('查看估值详情', { exact: true })).toHaveCount(0);
  await expect
    .poll(() =>
      valuationStatus.evaluate((element) => {
        const statusShell = element.closest('.app-status-chip') as HTMLElement;
        const toolbar = element.closest('.app-toolbar-shell') as HTMLElement;
        return {
          dividerMatches:
            getComputedStyle(statusShell).borderRightColor ===
            getComputedStyle(toolbar).borderBottomColor,
        };
      }),
    )
    .toEqual({ dividerMatches: true });

  const overlayGeometry = await page.evaluate(() => {
    const content = document.querySelector('.app-shell-content') as HTMLElement;
    const header = document.querySelector('.app-toolbar-shell') as HTMLElement;
    const trigger = document.querySelector(
      '[data-testid="status-pill-valuation"]',
    ) as HTMLElement;
    const popover = document.querySelector(
      '.app-status-popover-root',
    ) as HTMLElement;
    const contentBox = content.getBoundingClientRect();
    const headerBox = header.getBoundingClientRect();
    const triggerBox = trigger.getBoundingClientRect();
    const popoverBox = popover.getBoundingClientRect();
    return {
      contentTop: contentBox.top,
      contentBottom: contentBox.bottom,
      headerBottom: headerBox.bottom,
      popoverTop: popoverBox.top,
      popoverLeft: popoverBox.left,
      popoverRight: popoverBox.right,
      triggerLeft: triggerBox.left,
      triggerBottom: triggerBox.bottom,
      viewportHeight: window.innerHeight,
      viewportWidth: window.innerWidth,
    };
  });
  expect(
    Math.abs(overlayGeometry.headerBottom - overlayGeometry.contentTop),
  ).toBeLessThanOrEqual(1);
  expect(
    Math.abs(overlayGeometry.viewportHeight - overlayGeometry.contentBottom),
  ).toBeLessThanOrEqual(1);
  expect(
    overlayGeometry.popoverTop - overlayGeometry.triggerBottom,
  ).toBeGreaterThanOrEqual(8);
  expect(
    overlayGeometry.viewportWidth - overlayGeometry.popoverRight,
  ).toBeGreaterThanOrEqual(12);
  expect(
    Math.abs(overlayGeometry.popoverLeft - overlayGeometry.triggerLeft),
  ).toBeLessThanOrEqual(1);

  await page.keyboard.press('Escape');
  await expect(valuationDialog).toHaveCount(0);
  await expect(valuationStatus).toBeFocused();

  await valuationStatus.click();
  await expect(valuationDialog).toBeVisible();
  const contentBounds = (await page
    .locator('.app-shell-content')
    .boundingBox())!;
  await page.mouse.click(
    contentBounds.x + 16,
    contentBounds.y + contentBounds.height - 16,
  );
  await expect(valuationDialog).toHaveCount(0);

  const marketStatus = page.getByTestId('status-pill-market');
  await marketStatus.click();
  const marketDialog = page.getByRole('dialog', { name: '行情' });
  await expect(marketDialog).toBeVisible();
  await expect(
    marketDialog.getByText('上次状态检查', { exact: true }),
  ).toBeVisible();
  const marketOverlayGeometry = await marketDialog.evaluate((dialog) => {
    const trigger = document.querySelector(
      '[data-testid="status-pill-market"]',
    ) as HTMLElement;
    const popover = dialog.closest('.app-status-popover-root') as HTMLElement;
    const triggerBox = trigger.getBoundingClientRect();
    const popoverBox = popover.getBoundingClientRect();
    return {
      popoverLeft: popoverBox.left,
      triggerLeft: triggerBox.left,
    };
  });
  expect(
    Math.abs(
      marketOverlayGeometry.popoverLeft - marketOverlayGeometry.triggerLeft,
    ),
  ).toBeLessThanOrEqual(1);

  await page.keyboard.press('Escape');
  await expect(
    valuationStatus.locator('[data-status-chip-part="meta"]'),
  ).toBeVisible();
});

test('wide financial canvases use large displays without excessive gutters', async ({
  page,
}) => {
  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 2560, height: 1440 },
  ]) {
    await page.setViewportSize(viewport);
    for (const path of ['/overview', '/portfolio']) {
      await page.goto(path);
      await expect(page.locator('h1').first(), path).toBeVisible({
        timeout: 15_000,
      });
      await expect(page.locator('.app-workbench-route'), path).toBeVisible({
        timeout: 15_000,
      });
      const geometry = await page.evaluate(() => {
        const canvas = document.querySelector(
          '.app-shell-canvas',
        ) as HTMLElement;
        const route = document.querySelector(
          '.app-workbench-route',
        ) as HTMLElement;
        const heading = route.querySelector('h1') as HTMLElement;
        const canvasBox = canvas.getBoundingClientRect();
        const routeBox = route.getBoundingClientRect();
        const headingBox = heading.getBoundingClientRect();
        return {
          canvasWidth: canvasBox.width,
          leftGutter: routeBox.left - canvasBox.left,
          rightGutter: canvasBox.right - routeBox.right,
          routeWidth: routeBox.width,
          headingTop: headingBox.top,
        };
      });
      expect(geometry.routeWidth, `${path} ${viewport.width}`).toBeGreaterThan(
        viewport.width >= 2560 ? 1900 : 1550,
      );
      expect(geometry.routeWidth).toBeLessThanOrEqual(2320.5);
      expect(
        Math.abs(geometry.leftGutter - geometry.rightGutter),
        `${path} ${viewport.width}`,
      ).toBeLessThanOrEqual(1);
      expect(geometry.leftGutter, `${path} ${viewport.width}`).toBeLessThan(
        viewport.width >= 2560 ? 170 : 32,
      );
      expect(geometry.headingTop, `${path} ${viewport.width}`).toBeLessThan(92);
    }
  }
});

test('shell remains local-overflow safe in Latte and Mocha across tablet and mobile', async ({
  page,
}) => {
  test.setTimeout(60_000);
  for (const theme of ['light', 'dark']) {
    for (const viewport of [
      { width: 1024, height: 768 },
      { width: 768, height: 1024 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(viewport);
      await page.goto('/overview');
      const themeName = theme === 'light' ? 'Light theme' : 'Dark theme';
      if (viewport.width < 640) {
        await page.getByTestId('mobile-preferences-toggle').click();
        const themeButton = page
          .getByRole('dialog', { name: 'Theme · Language' })
          .getByRole('button', { name: themeName });
        expect(
          Math.round((await themeButton.boundingBox())?.height ?? 0),
        ).toBeGreaterThanOrEqual(44);
        await themeButton.click();
      } else {
        await page.getByRole('button', { name: themeName }).click();
      }

      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      const toggle = page.getByTestId('mobile-navigation-toggle');
      const primaryNavigation = page.getByRole('navigation', {
        name: 'Primary navigation',
      });
      await expect(toggle).toBeVisible();
      await expect(primaryNavigation).toBeVisible();
      await expect(
        primaryNavigation.getByRole('link', { name: 'Overview' }),
      ).toBeVisible();
      await expect(
        primaryNavigation.getByRole('link', { name: 'Portfolio' }),
      ).toBeVisible();
      await expect(
        primaryNavigation.getByRole('link', { name: 'Decision' }),
      ).toBeVisible();
      await expect(page.locator('#app-shell-navigation')).not.toBeInViewport();
      await expect(
        page.getByRole('navigation', { name: 'Navigation', exact: true }),
      ).toBeHidden();
      await toggle.click();
      await expect(
        page.getByRole('navigation', { name: 'Navigation', exact: true }),
      ).toBeVisible();
      await expect(page.getByTestId('sidebar-nav-overview')).toContainText(
        'Overview',
      );

      const documentOverflow = await page.evaluate(
        () =>
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      );
      expect(documentOverflow).toBeLessThanOrEqual(0);

      await page
        .locator('#app-shell-navigation')
        .getByRole('button', { name: 'Close navigation', exact: true })
        .click();
      await expect(
        page.getByRole('navigation', { name: 'Navigation', exact: true }),
      ).toBeHidden();
      await expect(toggle).toBeFocused();
    }
  }
});
