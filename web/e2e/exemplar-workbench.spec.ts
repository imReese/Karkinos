import { expect, test, type Page, type Route } from '@playwright/test';
import {
  installOverviewFixture,
  overviewFixture,
  overviewTradingPlanFixture,
} from './overview-fixture';
import {
  candidateSourceReport,
  researchStatus,
} from '../test-fixtures/shadow-observations';

const overviewAcceptanceViewports = [
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
  { width: 834, height: 1112 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
] as const;

const workbenchRoutePaths = [
  '/overview',
  '/portfolio',
  '/activity',
  '/risk',
  '/account-truth',
  '/decision',
  '/operations',
  '/market',
  '/trading',
  '/backtest',
  '/ai-research',
  '/settings',
] as const;

const certificationRoutePaths = [
  '/',
  ...workbenchRoutePaths,
  '/portfolio/TEST-MISSING',
] as const;

async function selectMobileTheme(page: Page, theme: 'light' | 'dark') {
  await page.getByTestId('mobile-preferences-toggle').click();
  const preferences = page.getByRole('dialog', {
    name: /Theme · Language|主题 · 语言/,
  });
  await preferences
    .getByRole('button', {
      name: theme === 'light' ? /Light theme|浅色主题/ : /Dark theme|深色主题/,
    })
    .click();
  await expect(preferences).toBeHidden();
}

test.beforeEach(async ({ page }) => {
  await page.route('**/api/market/kline/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: '[]',
    });
  });
});

test('decision loading keeps the final evidence hierarchy across laptop and mobile themes', async ({
  page,
}, testInfo) => {
  test.setTimeout(60_000);
  let releaseTodayRequest = () => undefined;
  let todayRequestGate = Promise.resolve();

  await page.route('**/api/decision/today?include_plan=true', async (route) => {
    await todayRequestGate;
    await route.continue();
  });

  for (const target of [
    { height: 720, locale: 'en', theme: 'light', width: 1280 },
    { height: 844, locale: 'zh', theme: 'dark', width: 390 },
  ] as const) {
    todayRequestGate = new Promise<void>((resolve) => {
      releaseTodayRequest = resolve;
    });
    await page.setViewportSize({ width: target.width, height: target.height });
    await page.goto('/decision');

    if (target.width < 720) {
      await selectMobileTheme(page, target.theme);
      if (target.locale === 'zh') {
        await page.getByTestId('mobile-preferences-toggle').click();
        const preferences = page.getByRole('dialog', {
          name: /Theme · Language|主题 · 语言/,
        });
        await preferences.getByRole('button', { name: '中文' }).click();
        await expect(preferences).toBeHidden();
      }
    } else {
      await page
        .getByRole('button', {
          name:
            target.theme === 'light'
              ? /Light theme|浅色主题/
              : /Dark theme|深色主题/,
        })
        .click();
    }
    await page.waitForTimeout(250);

    const loadingWorkspace = page.getByTestId('decision-loading-workspace');
    await expect(loadingWorkspace).toBeVisible();
    await expect(loadingWorkspace).toHaveAttribute('aria-busy', 'true');
    await expect(
      page.getByRole('heading', {
        name: /^(Decision platform|决策平台)$/,
      }),
    ).toBeVisible();
    await expect(page.getByTestId('decision-loading-metrics')).toBeVisible();
    await expect(page.getByTestId('decision-loading-gates')).toBeVisible();
    await expect(
      page.getByTestId('decision-loading-gate-rows').locator(':scope > *'),
    ).toHaveCount(5);
    await expect(page.getByTestId('decision-loading-plan')).toBeVisible();
    await expect(
      page.locator('[data-workbench-primitive="evidence-loading-layout"]'),
    ).toHaveCount(0);

    const geometry = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      const metrics = document.querySelector(
        '[data-testid="decision-loading-metrics"]',
      ) as HTMLElement;
      const gates = document.querySelector(
        '[data-testid="decision-loading-gates"]',
      ) as HTMLElement;
      return {
        contentOverflow: content.scrollWidth - content.clientWidth,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        gatesTop: Math.round(gates.getBoundingClientRect().top),
        metricsTop: Math.round(metrics.getBoundingClientRect().top),
      };
    });
    expect(
      geometry.documentOverflow,
      `${target.width} document`,
    ).toBeLessThanOrEqual(0);
    expect(
      geometry.contentOverflow,
      `${target.width} content`,
    ).toBeLessThanOrEqual(0);
    expect(geometry.metricsTop, `${target.width} metrics`).toBeLessThan(420);
    expect(geometry.gatesTop, `${target.width} gates`).toBeLessThan(620);

    const screenshotName = `decision-loading-${target.width}x${target.height}-${target.theme}-${target.locale}.png`;
    const screenshotPath = testInfo.outputPath(screenshotName);
    await page.screenshot({ path: screenshotPath });
    await testInfo.attach(screenshotName, {
      path: screenshotPath,
      contentType: 'image/png',
    });

    releaseTodayRequest();
    await expect(loadingWorkspace).toBeHidden({ timeout: 15_000 });
  }
});

test('activity loading preserves the ledger hierarchy across desktop, tablet, and mobile', async ({
  page,
}, testInfo) => {
  test.setTimeout(60_000);
  let releaseActivityRequests = () => undefined;
  let activityRequestGate = Promise.resolve();

  for (const endpoint of [
    '**/api/ledger/entries**',
    '**/api/portfolio/pending-fund-orders',
  ]) {
    await page.route(endpoint, async (route) => {
      await activityRequestGate;
      await route.continue();
    });
  }

  for (const target of [
    { height: 720, locale: 'zh', theme: 'light', width: 1280 },
    { height: 1112, locale: 'en', theme: 'dark', width: 834 },
    { height: 844, locale: 'zh', theme: 'dark', width: 390 },
  ] as const) {
    activityRequestGate = new Promise<void>((resolve) => {
      releaseActivityRequests = resolve;
    });
    await page.setViewportSize({ width: target.width, height: target.height });
    await page.goto('/activity');
    await page.evaluate(({ locale, theme }) => {
      window.localStorage.setItem('karkinos.locale', locale);
      window.localStorage.setItem('karkinos.theme', theme);
    }, target);
    await page.reload();

    const history = page.getByTestId('activity-history-loading');
    const pending = page.getByTestId('pending-fund-orders-loading');
    await expect(history).toBeVisible();
    await expect(history).toHaveAttribute('aria-busy', 'true');
    await expect(pending).toHaveAttribute('aria-busy', 'true');
    await expect(
      page.getByTestId('activity-history-loading-rows').locator(':scope > *'),
    ).toHaveCount(4);
    await expect(
      page
        .getByTestId('pending-fund-orders-loading-rows')
        .locator(':scope > *'),
    ).toHaveCount(2);
    await expect(history).not.toContainText(/[¥$€£]|\b0 entries\b|0 条/u);
    await expect(pending).not.toContainText(/[¥$€£]|\b0 entries\b|0 条/u);

    const geometry = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      const history = document.querySelector(
        '[data-testid="activity-history-loading"]',
      ) as HTMLElement;
      const loadingRows = document.querySelector(
        '[data-testid="activity-history-loading-rows"]',
      ) as HTMLElement;
      return {
        contentOverflow: content.scrollWidth - content.clientWidth,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        historyTop: Math.round(history.getBoundingClientRect().top),
        rowsTop: Math.round(loadingRows.getBoundingClientRect().top),
        viewportHeight: window.innerHeight,
      };
    });
    expect(
      geometry.documentOverflow,
      `${target.width} document`,
    ).toBeLessThanOrEqual(0);
    expect(
      geometry.contentOverflow,
      `${target.width} content`,
    ).toBeLessThanOrEqual(0);
    expect(geometry.historyTop, `${target.width} history`).toBeLessThan(520);
    expect(geometry.rowsTop, `${target.width} rows`).toBeLessThan(
      geometry.viewportHeight,
    );

    const screenshotName = `activity-loading-${target.width}x${target.height}-${target.theme}-${target.locale}.png`;
    const screenshotPath = testInfo.outputPath(screenshotName);
    await page.screenshot({ path: screenshotPath });
    await testInfo.attach(screenshotName, {
      path: screenshotPath,
      contentType: 'image/png',
    });

    releaseActivityRequests();
    await expect(history).toBeHidden({ timeout: 15_000 });
  }
});

test('activity defers its drawer-only position projection until entry tools open', async ({
  page,
}) => {
  let positionRequestCount = 0;
  let releasePositionRequest = () => {};
  const positionRequestHeld = new Promise<void>((resolve) => {
    releasePositionRequest = resolve;
  });

  await page.route('**/api/portfolio/positions', async (route) => {
    positionRequestCount += 1;
    await positionRequestHeld;
    await route.continue();
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/activity');

  await expect(page.getByTestId('activity-history-loading')).toBeHidden({
    timeout: 15_000,
  });
  await page.waitForTimeout(250);
  expect(positionRequestCount).toBe(0);

  await page.getByRole('button', { name: /New entry|新增流水/ }).click();
  await expect(
    page.getByRole('dialog', { name: /New entry|新增流水/ }),
  ).toBeVisible();
  await expect.poll(() => positionRequestCount).toBe(1);

  releasePositionRequest();
});

test('narrow screens keep risk reasons, draft evidence and holding tabs in view', async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto('/risk');
  const table = page.getByTestId('risk-threshold-table');
  await expect(table).toBeVisible();
  const row = table.locator('tbody tr').first();
  const reason = row.locator('td').last();
  await expect(reason).toBeVisible();
  const metricBounds = await row.locator('th').boundingBox();
  const reasonBounds = await reason.boundingBox();
  expect(reasonBounds!.y).toBeGreaterThanOrEqual(
    metricBounds!.y + metricBounds!.height,
  );
  expect(reasonBounds!.x + reasonBounds!.width).toBeLessThanOrEqual(320);

  await page.goto('/backtest');
  await page.locator('#backtest-tab-setup').click();
  const strip = page.locator('.app-backtest-context-strip');
  await expect(strip.locator('dd')).toHaveCount(4);
  expect(await strip.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
  const values = await strip
    .locator('dd')
    .evaluateAll((items) => items.map((el) => el.getBoundingClientRect()));
  expect(
    values.every(
      (rect) => rect.width > 0 && rect.left >= 0 && rect.right <= 320,
    ),
  ).toBe(true);

  await page.route('**/api/portfolio', (route) =>
    route.fulfill({ json: overviewFixture().snapshot }),
  );
  await page.goto('/portfolio/fixture-stock');
  const tabs = page.getByTestId('holding-detail-tabs');
  await expect(tabs.getByRole('tab')).toHaveCount(3);
  expect(await tabs.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
  await tabs.getByRole('tab').last().click();
  await expect(tabs.getByRole('tab').last()).toHaveAttribute(
    'aria-selected',
    'true',
  );
});

test('all workbench routes keep mobile interaction targets at least 44px', async ({
  page,
}) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 390, height: 844 });

  for (const path of workbenchRoutePaths) {
    await page.goto(path);
    const route = page.locator('.app-shell-content');
    await expect(route, path).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('h1').first(), path).toBeVisible({
      timeout: 15_000,
    });

    const undersizedTargets = await route.evaluate((element) => {
      const selector = [
        'button',
        '[role="button"]',
        'a[href]',
        'select',
        'summary',
        'textarea',
        'input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):not([type="hidden"])',
      ].join(',');

      return Array.from(element.querySelectorAll<HTMLElement>(selector))
        .filter((target) => {
          const style = getComputedStyle(target);
          const bounds = target.getBoundingClientRect();
          return (
            style.display !== 'none' &&
            style.visibility !== 'hidden' &&
            bounds.width > 0 &&
            bounds.height > 0
          );
        })
        .map((target) => {
          const bounds = target.getBoundingClientRect();
          return {
            height: Math.round(bounds.height * 10) / 10,
            label:
              target.getAttribute('aria-label') ??
              target.textContent?.trim().replace(/\s+/g, ' ').slice(0, 80) ??
              target.tagName.toLowerCase(),
            tag: target.tagName.toLowerCase(),
            width: Math.round(bounds.width * 10) / 10,
          };
        })
        .filter((target) => target.height < 44 || target.width < 44);
    });

    expect(undersizedTargets, path).toEqual([]);
    const overflow = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      return {
        content: content.scrollWidth - content.clientWidth,
        document:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      };
    });
    expect(overflow.document, path).toBeLessThanOrEqual(0);
    expect(overflow.content, path).toBeLessThanOrEqual(0);
  }
});

test('all route identities remain visible at a 200 percent layout-zoom equivalent', async ({
  page,
}) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 720, height: 450 });

  for (const path of certificationRoutePaths) {
    await page.goto(path);
    const heading = page.locator('h1').first();
    await expect(heading, path).toBeVisible({ timeout: 15_000 });

    const geometry = await page.evaluate(() => {
      const heading = document.querySelector('h1') as HTMLElement;
      const main = document.querySelector('main') as HTMLElement;
      const headingBounds = heading.getBoundingClientRect();
      return {
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        headingBottom: headingBounds.bottom,
        headingTop: headingBounds.top,
        mainOverflow: main.scrollWidth - main.clientWidth,
      };
    });

    expect(geometry.documentOverflow, path).toBeLessThanOrEqual(0);
    expect(geometry.mainOverflow, path).toBeLessThanOrEqual(0);
    expect(geometry.headingTop, path).toBeGreaterThanOrEqual(0);
    expect(geometry.headingBottom, path).toBeLessThanOrEqual(450);
  }
});

test('exemplar pages keep one evidence-first desktop reading path', async ({
  page,
}) => {
  test.setTimeout(60_000);
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.goto('/overview');
  const overviewPrimary = page.getByTestId('overview-financial-canvas');
  const overviewHoldings = page.getByTestId('overview-holdings-section');
  const overviewPerformance = page.getByTestId('overview-performance-card');
  const overviewAllocationRisk = page.getByTestId('overview-allocation-risk');
  const overviewResearchActions = page.getByTestId('overview-research-actions');
  await expect(overviewPrimary).toBeVisible({ timeout: 15_000 });
  if (await overviewPrimary.getByTestId('overview-today-digest').count()) {
    await expect(
      overviewPrimary.getByTestId('overview-today-digest'),
    ).toBeVisible();
  }
  await expect(overviewHoldings).toBeVisible();
  const overviewPerformanceBox = (await overviewPerformance.boundingBox())!;
  const overviewHoldingsBox = (await overviewHoldings.boundingBox())!;
  const overviewAllocationRiskBox =
    (await overviewAllocationRisk.boundingBox())!;
  const overviewResearchActionsBox = (await overviewResearchActions.count())
    ? await overviewResearchActions.boundingBox()
    : null;
  expect(overviewPerformanceBox.y).toBeLessThan(overviewHoldingsBox.y);
  expect(overviewHoldingsBox.y).toBeLessThan(overviewAllocationRiskBox.y);
  if (overviewResearchActionsBox) {
    expect(overviewHoldingsBox.y).toBeLessThan(overviewResearchActionsBox.y);
    expect(overviewResearchActionsBox.y).toBeLessThan(
      overviewAllocationRiskBox.y,
    );
  }
  expect(
    Math.abs(overviewPerformanceBox.x - overviewHoldingsBox.x),
  ).toBeLessThan(8);
  expect(
    Math.abs(overviewHoldingsBox.x - overviewAllocationRiskBox.x),
  ).toBeLessThan(8);

  await page.goto('/risk');
  const blockingRegister = page.getByTestId('risk-blocking-register');
  const thresholdTable = page.getByTestId('risk-threshold-table');
  const controlledActions = page.getByTestId(
    'risk-controlled-action-disclosure',
  );
  const analysisDisclosure = page.getByTestId('risk-analysis-disclosure');
  const riskHistory = page.getByTestId('risk-history-disclosure');
  await expect(blockingRegister).toBeVisible({ timeout: 30_000 });
  const blockingRegisterBox = (await blockingRegister.boundingBox())!;
  await expect(thresholdTable).toBeVisible();
  expect((await thresholdTable.boundingBox())!.y).toBeGreaterThan(
    blockingRegisterBox.y + blockingRegisterBox.height,
  );
  await expect(controlledActions).not.toHaveAttribute('open', '');
  await expect(page.getByTestId('risk-trading-control-grid')).toBeHidden();
  await controlledActions.locator(':scope > summary').click();
  await expect(page.getByTestId('risk-trading-control-grid')).toBeVisible();
  await expect(page.getByTestId('order-approval-panel')).toHaveCount(0);
  await expect(analysisDisclosure).not.toHaveAttribute('open', '');
  await expect(page.getByTestId('risk-analysis-overview')).toBeHidden();
  await analysisDisclosure.locator('summary').click();
  await expect(analysisDisclosure).toHaveAttribute('open', '');
  await expect(page.getByTestId('risk-analysis-overview')).toBeVisible();
  await expect(riskHistory).not.toHaveAttribute('open', '');
  await expect(page.getByTestId('risk-recent-impact-list')).toBeHidden();
  const historySummary = riskHistory.locator('summary');
  await expect(historySummary).toBeVisible();
  await historySummary.click();
  await expect(riskHistory).toHaveAttribute('open', '');
  const recentImpactList = page.getByTestId('risk-recent-impact-list');
  const impactTimeline = page.getByTestId('risk-impact-timeline-scroll');
  await page.getByRole('tab', { name: /Recent impact events/ }).click();
  if ((await recentImpactList.count()) > 0) {
    await expect(recentImpactList).toBeVisible();
  }
  await expect(impactTimeline).toHaveCount(0);
  if ((await recentImpactList.count()) > 0) {
    expect(
      await recentImpactList.evaluate(
        (node) => getComputedStyle(node).overflowY,
      ),
    ).toBe('visible');
  }
  await page.getByRole('tab', { name: /Timeline attribution/ }).click();
  await expect(recentImpactList).toHaveCount(0);
  await expect(impactTimeline).toBeVisible({ timeout: 30_000 });
  expect(
    await impactTimeline.evaluate((node) => getComputedStyle(node).overflowY),
  ).toBe('visible');

  await page.goto('/backtest');
  const primaryResearch = page.getByTestId('backtest-primary-workbench');
  const tabs = page.getByTestId('backtest-mobile-workspace-tabs');
  await expect(primaryResearch).toBeVisible();
  await expect(tabs).toBeVisible();
  await tabs
    .getByRole('tab', { name: /Results and evidence|结果与证据/ })
    .click();
  await expect(page.getByTestId('backtest-result-panel')).toBeVisible();
  await expect(page.getByTestId('backtest-run-setup-disclosure')).toBeHidden();
  await tabs.getByRole('tab', { name: /New backtest|新建回测/ }).click();
  await expect(page.getByTestId('backtest-parameter-panel')).toBeVisible();
  await expect(page.getByTestId('backtest-result-panel')).toBeHidden();
  await expect(
    page.getByTestId('backtest-strategy-detail-disclosure'),
  ).not.toHaveAttribute('open', '');
});

test('overview prioritizes account value, performance, holdings and risk across all viewports', async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await installOverviewFixture(page);
  await page.setViewportSize(overviewAcceptanceViewports[0]);
  await page.goto('/overview');
  await expect(page.getByTestId('overview-summary')).toBeVisible();

  for (const viewport of overviewAcceptanceViewports) {
    await page.setViewportSize(viewport);
    // Read every boundary in the same layout pass after the responsive chart resizes.
    const {
      summary,
      performance,
      holdings,
      allocationRisk,
      recommendation,
      overflow,
    } = await page.evaluate(async () => {
      await document.fonts.ready;
      await new Promise<void>((resolve) =>
        requestAnimationFrame(() => resolve()),
      );
      const box = (id: string) => {
        const rect = document
          .querySelector(`[data-testid="${id}"]`)
          ?.getBoundingClientRect();
        if (!rect?.width || !rect.height)
          throw new Error(`Missing visible overview element ${id}`);
        return { x: rect.x, y: rect.y, height: rect.height };
      };
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      return {
        summary: box('overview-summary'),
        performance: box('overview-performance-card'),
        holdings: box('overview-holdings-section'),
        allocationRisk: box('overview-allocation-risk'),
        recommendation: box('overview-strategy-recommendation'),
        overflow: {
          document:
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
          content: content.scrollWidth - content.clientWidth,
        },
      };
    });
    expect(overflow, JSON.stringify(viewport)).toEqual({
      document: 0,
      content: 0,
    });
    expect(performance.y).toBeGreaterThanOrEqual(summary.y + summary.height);
    expect(holdings.y).toBeGreaterThanOrEqual(
      performance.y + performance.height,
    );
    expect(allocationRisk.y).toBeGreaterThanOrEqual(
      holdings.y + holdings.height,
    );
    expect(recommendation.y).toBeGreaterThanOrEqual(performance.y);
    expect(recommendation.y).toBeLessThanOrEqual(
      performance.y + performance.height,
    );
    expect(
      Math.abs(performance.x - holdings.x),
      JSON.stringify(viewport),
    ).toBeLessThan(8);
    expect(
      Math.abs(holdings.x - allocationRisk.x),
      JSON.stringify(viewport),
    ).toBeLessThan(8);
    await expect(page.getByTestId('overview-today-digest')).toHaveCount(0);
    await expect(page.getByTestId('overview-research-actions')).toHaveCount(0);
    await expect(page.getByTestId('overview-data-status')).toHaveCount(0);
    await expect(page.getByTestId('overview-data-trust')).toHaveCount(0);
    await expect(page.getByTestId('overview-today-queue')).toHaveCount(0);
    await expect(page.getByTestId('overview-value-curve-basis')).toContainText(
      'not a cash-flow-adjusted investment return',
    );
  }
});

test('tablet evidence copy and kill-switch controls use the available width', async ({
  page,
}) => {
  await page.setViewportSize({ width: 834, height: 1112 });
  await page.goto('/trading');

  const killSwitch = page.getByTestId('kill-switch-panel');
  await expect(killSwitch).toHaveAttribute(
    'data-kill-switch-state',
    'inactive',
  );
  const summary = killSwitch.locator('summary');
  await summary.press('Enter');
  await expect(killSwitch).toHaveAttribute('open', '');

  const controlledZone = killSwitch.locator(
    '[data-workbench-primitive="controlled-action-zone"]',
  );
  const controls = killSwitch.getByTestId('kill-switch-controls');
  await expect(controlledZone).toBeVisible();
  await expect(controls).toBeVisible();

  const geometry = await page.evaluate(() => {
    const content = document.querySelector('.app-shell-content') as HTMLElement;
    const zone = document.querySelector(
      '[data-testid="kill-switch-panel"] [data-workbench-primitive="controlled-action-zone"]',
    ) as HTMLElement;
    const controls = document.querySelector(
      '[data-testid="kill-switch-controls"]',
    ) as HTMLElement;
    const zoneBounds = zone.getBoundingClientRect();
    const controlBounds = controls.getBoundingClientRect();
    return {
      contentOverflow: content.scrollWidth - content.clientWidth,
      controlsContained:
        controlBounds.left >= zoneBounds.left - 1 &&
        controlBounds.right <= zoneBounds.right + 1,
      controlsOverflow: controls.scrollWidth - controls.clientWidth,
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      zoneOverflow: zone.scrollWidth - zone.clientWidth,
    };
  });

  expect(geometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(geometry.contentOverflow).toBeLessThanOrEqual(0);
  expect(geometry.zoneOverflow).toBeLessThanOrEqual(0);
  expect(geometry.controlsOverflow).toBeLessThanOrEqual(0);
  expect(geometry.controlsContained).toBe(true);

  await summary.press('Enter');
  await expect(killSwitch).not.toHaveAttribute('open', '');
});

test('backtest keeps saved results primary and preserves drafts across its three workspaces at every viewport', async ({
  page,
}) => {
  test.setTimeout(60_000);
  await page.setViewportSize(overviewAcceptanceViewports[0]);
  const writes: string[] = [];
  page.on('request', (request) => {
    if (
      new URL(request.url()).pathname.startsWith('/api/') &&
      request.method() !== 'GET'
    )
      writes.push(request.url());
  });
  const resultsResponse = page.waitForResponse(
    (response) =>
      response.request().method() === 'GET' &&
      response.url().endsWith('/api/backtest/results'),
  );
  await page.goto('/backtest');
  const response = await resultsResponse;
  expect(response.ok()).toBe(true);
  const savedResults = (await response.json()) as unknown;
  const hasSavedResults =
    Array.isArray(savedResults) && savedResults.length > 0;
  const tabs = page.getByTestId('backtest-mobile-workspace-tabs');
  await expect(tabs).toHaveAttribute(
    'data-workspace-view',
    hasSavedResults ? 'results' : 'setup',
  );

  for (const viewport of overviewAcceptanceViewports) {
    await page.setViewportSize(viewport);
    await expect(tabs).toBeVisible();
    await tabs
      .getByRole('tab', { name: /Results and evidence|结果与证据/ })
      .click();
    const resultPanel = page.getByTestId('backtest-result-panel');
    const setupPanel = page.getByTestId('backtest-run-setup-disclosure');
    await expect(resultPanel).toBeVisible();
    await expect(setupPanel).toBeHidden();
    let identity = '';
    if (hasSavedResults) {
      const context = page.getByTestId('backtest-selected-report-context');
      await expect(context).toBeVisible();
      identity = await context.getByRole('heading').innerText();
      const financialResults = page.getByTestId('backtest-financial-results');
      await expect(financialResults).toBeVisible();
      const primaryMetrics = financialResults
        .locator('[data-backtest-report-section="metrics"]')
        .first();
      await expect(primaryMetrics).toBeVisible();
      await expect(primaryMetrics.locator('dt')).toHaveCount(4);
      const chart = financialResults.getByRole('heading', {
        name: /Equity and drawdown|净值与回撤/,
      });
      await expect(chart).toBeVisible();
      const contextBox = (await context.boundingBox())!;
      const metricsBox = (await primaryMetrics.boundingBox())!;
      const chartBox = (await chart.boundingBox())!;
      expect(contextBox.y, JSON.stringify(viewport)).toBeLessThan(metricsBox.y);
      expect(metricsBox.y, JSON.stringify(viewport)).toBeLessThan(chartBox.y);
      const metrics = financialResults.locator(
        '.app-backtest-evidence-strip .app-metric-strip-item > .truncate',
      );
      expect(await metrics.count()).toBeGreaterThan(0);
      expect(
        await metrics.evaluateAll((elements) =>
          elements.every((element) => {
            const style = getComputedStyle(element);
            return (
              style.whiteSpace === 'normal' && style.overflow === 'visible'
            );
          }),
        ),
      ).toBe(true);
      await expect(page.getByTestId('backtest-forward-workspace')).toBeHidden();
    }
    await tabs.getByRole('tab', { name: /New backtest|新建回测/ }).click();
    await expect(setupPanel).toBeVisible();
    await expect(resultPanel).toBeHidden();
    const symbol = setupPanel.getByLabel(/^(Symbol|标的代码)$/);
    await symbol.fill('600000');
    await tabs
      .getByRole('tab', { name: /Results and evidence|结果与证据/ })
      .click();
    if (hasSavedResults)
      await expect(
        page
          .getByTestId('backtest-selected-report-context')
          .getByRole('heading'),
      ).toHaveText(identity);
    await tabs.getByRole('tab', { name: /New backtest|新建回测/ }).click();
    await expect(symbol).toHaveValue('600000');
    await tabs
      .getByRole('tab', { name: /Forward observation|前向观察/ })
      .click();
    await expect(resultPanel).toBeVisible();
    await expect(setupPanel).toBeHidden();
    if (hasSavedResults) {
      await expect(
        page.getByTestId('research-observations-panel'),
      ).toBeVisible();
      await expect(page.getByTestId('backtest-financial-results')).toBeHidden();
      await expect(
        page
          .getByTestId('backtest-selected-report-context')
          .getByRole('heading'),
      ).toHaveText(identity);
    }
    await tabs
      .getByRole('tab', { name: /Results and evidence|结果与证据/ })
      .click();
    expect(
      await page.evaluate(
        () =>
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      ),
      JSON.stringify(viewport),
    ).toBeLessThanOrEqual(1);
  }
  expect(writes).toEqual([]);
});

test('AI research keeps candidates and saved evidence ahead of task drafts across all acceptance viewports', async ({
  page,
}) => {
  test.setTimeout(60_000);
  await page.setViewportSize(overviewAcceptanceViewports[0]);
  const status = researchStatus(false);
  status.candidates = [0, 1].map((index) => ({
    ...status.candidates[0],
    candidate_id: `synthetic-layout-candidate-${index + 1}`,
    candidate_result_id: 8 + index,
    updated_at: `2026-09-16T08:0${index}:00Z`,
    comparison: {
      ...status.candidates[0].comparison,
      economic_hypothesis: `Synthetic candidate hypothesis ${index + 1}`,
    },
  }));
  await page.route('**/api/ai/strategy-research/shadow-automation', (route) =>
    route.fulfill({ json: status }),
  );
  for (const id of [8, 9]) {
    await page.route(`**/api/backtest/results/${id}`, (route) =>
      route.fulfill({ json: candidateSourceReport(id) }),
    );
  }
  await page.route('**/api/research-observations?**', (route) =>
    route.fulfill({ json: [] }),
  );
  const writes: string[] = [];
  page.on('request', (request) => {
    if (
      new URL(request.url()).pathname.startsWith('/api/') &&
      request.method() !== 'GET'
    )
      writes.push(`${request.method()} ${request.url()}`);
  });
  await page.goto('/ai-research');
  const queue = page.locator(
    'section[aria-labelledby="ai-research-queue-title"]',
  );
  const composer = page.locator(
    'form[aria-labelledby="ai-research-composer-title"]',
  );
  const primaryCanvas = page.getByTestId('ai-research-primary-canvas');
  const contextMetrics = page.getByTestId('ai-research-context-metrics');
  const contextSummary = contextMetrics.locator(':scope > summary');
  const workspaceHeader = page.locator(
    '[data-workbench-primitive="workspace-header"]',
  );
  const queueTitle = page.getByRole('heading', {
    name: 'Research task queue',
    exact: true,
  });
  const boundaryBadges = page.locator('.app-ai-research-boundary-badges');
  const candidateWorkspace = page.getByTestId('shadow-research-panel');
  const candidateSelector = page.getByRole('combobox', {
    name: 'Current research candidates',
  });
  const candidateInspector = page.getByTestId(
    'shadow-research-candidate-inspector',
  );
  const collapseWorkspace = page.getByRole('button', {
    name: 'Collapse research workspace',
    exact: true,
  });
  const openStrategyLab = page.getByRole('link', {
    name: /Open Strategy (Lab|Backtest)/,
  });
  await expect(queue).toBeVisible({ timeout: 15_000 });
  await expect(candidateSelector.locator('option')).toHaveCount(2);
  await expect(candidateInspector).toHaveCount(1);
  await expect(composer).toHaveCount(0);
  await collapseWorkspace.focus();
  await expect(collapseWorkspace).toBeFocused();
  await expect(collapseWorkspace).toHaveAttribute('aria-expanded', 'true');
  await page.keyboard.press('Enter');
  const openWorkspace = page.getByRole('button', {
    name: 'Open research tasks',
    exact: true,
  });
  await expect(openWorkspace).toBeFocused();
  await expect(openWorkspace).toHaveAttribute('aria-expanded', 'false');
  await page.keyboard.press('Enter');
  await expect(collapseWorkspace).toBeVisible();
  await expect(collapseWorkspace).toHaveAttribute('aria-expanded', 'true');

  for (const viewport of overviewAcceptanceViewports) {
    await page.setViewportSize(viewport);
    const selectedIndex = overviewAcceptanceViewports.indexOf(viewport) % 2;
    const selectedCandidate = status.candidates[selectedIndex];
    await candidateSelector.selectOption(selectedCandidate.candidate_id);
    await expect(candidateSelector).toHaveValue(selectedCandidate.candidate_id);
    await expect(candidateInspector).toHaveCount(1);
    await expect(page.getByTestId('shadow-research-candidate')).toHaveCount(1);
    await expect(
      candidateInspector.getByRole('heading', {
        name: selectedCandidate.comparison.economic_hypothesis,
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      candidateInspector.getByLabel('Source report metrics'),
    ).toBeVisible();
    const versions = page.getByTestId('strategy-evolution-lineage');
    const rows = versions.getByRole('button');
    await expect(rows).toHaveCount(status.candidates.length);
    await expect(
      versions.getByRole('button', { pressed: true }),
    ).toHaveAccessibleName(
      new RegExp(`#${selectedCandidate.candidate_result_id}\\b`),
    );
    expect(
      await rows.evaluateAll((buttons) =>
        buttons.every((button, index) => {
          const rect = button.getBoundingClientRect();
          const cells = Array.from(button.children, (cell) =>
            cell.getBoundingClientRect(),
          );
          return (
            rect.height >= 44 &&
            button.scrollWidth <= button.clientWidth + 1 &&
            (index === 0 ||
              rect.top >= buttons[index - 1].getBoundingClientRect().bottom) &&
            cells.every((cell, i) => i === 0 || cell.left >= cells[i - 1].right)
          );
        }),
      ),
      `candidate metrics and rows stay separate at ${viewport.width}px`,
    ).toBe(true);
    for (const label of ['Total return', 'Sharpe', 'Max drawdown']) {
      await expect(
        candidateInspector
          .getByLabel('Source report metrics')
          .getByText(label, { exact: true }),
      ).toBeVisible();
    }
    await expect(
      candidateInspector.getByRole('link', {
        name: new RegExp(
          `Source report #${selectedCandidate.candidate_result_id}`,
        ),
      }),
    ).toHaveAttribute(
      'href',
      `/backtest?id=${selectedCandidate.candidate_result_id}`,
    );
    await expect(candidateInspector).toContainText(
      'Account recommendation and trading permissions are separate.',
    );
    await expect(
      candidateInspector.getByRole('button', {
        name: 'Approve for paper/shadow only',
        exact: true,
      }),
    ).toHaveCount(0);

    const sourceDisclosure = candidateInspector.getByTestId(
      'research-source-disclosure',
    );
    const sourceSummary = sourceDisclosure.locator(':scope > summary');
    await expect(sourceDisclosure).not.toHaveAttribute('open', '');
    await sourceSummary.focus();
    await sourceSummary.press('Enter');
    await expect(sourceDisclosure).toHaveAttribute('open', '');
    await expect(
      sourceDisclosure.getByTestId('research-candidate-definition'),
    ).toContainText('Strategy source and validation scope');
    await sourceSummary.press('Enter');
    await expect(sourceDisclosure).not.toHaveAttribute('open', '');

    const methodSummary = candidateInspector.locator('summary').filter({
      hasText: /^Simulation method and authority boundaries$/,
    });
    const methodDisclosure = methodSummary.locator('..');
    await expect(methodDisclosure).not.toHaveAttribute('open', '');
    await methodSummary.focus();
    await methodSummary.press('Enter');
    await expect(methodDisclosure).toHaveAttribute('open', '');
    await expect(methodDisclosure).toContainText(
      'Freeze the saved candidate, create its independent paper book',
    );
    await methodSummary.press('Enter');
    await expect(methodDisclosure).not.toHaveAttribute('open', '');

    await page.evaluate(() => {
      window.scrollTo(0, 0);
      document.querySelector('.app-shell-content')?.scrollTo(0, 0);
    });
    const primaryCanvasBox = (await primaryCanvas.boundingBox())!;
    const contextMetricsBox = (await contextMetrics.boundingBox())!;
    const evidenceToCanvasGap =
      contextMetricsBox.y - (primaryCanvasBox.y + primaryCanvasBox.height);
    expect(
      evidenceToCanvasGap,
      JSON.stringify(viewport),
    ).toBeGreaterThanOrEqual(16);
    expect(evidenceToCanvasGap, JSON.stringify(viewport)).toBeLessThanOrEqual(
      32,
    );
    expect(
      Math.abs(contextMetricsBox.x - primaryCanvasBox.x),
      JSON.stringify(viewport),
    ).toBeLessThanOrEqual(1);
    expect(
      Math.abs(contextMetricsBox.width - primaryCanvasBox.width),
      JSON.stringify(viewport),
    ).toBeLessThanOrEqual(1);
    await expect(contextMetrics).not.toHaveAttribute('open', '');
    expect(
      (await candidateWorkspace.boundingBox())!.y,
      JSON.stringify(viewport),
    ).toBeLessThan(viewport.height);
    const openComposer = page.getByRole('button', {
      name: 'Draft research task',
      exact: true,
    });
    await expect(openComposer).toHaveAttribute('aria-expanded', 'false');
    const boundaryBadgesBox = (await boundaryBadges.boundingBox())!;
    const collapseWorkspaceBox = (await collapseWorkspace.boundingBox())!;
    const openComposerBox = (await openComposer.boundingBox())!;
    const openStrategyLabBox = (await openStrategyLab.boundingBox())!;
    const queueTitleBox = (await queueTitle.boundingBox())!;
    const workspaceHeaderBox = (await workspaceHeader.boundingBox())!;

    expect(
      openStrategyLabBox.x,
      `header action ${JSON.stringify(viewport)}`,
    ).toBeGreaterThanOrEqual(workspaceHeaderBox.x);
    expect(
      openStrategyLabBox.x + openStrategyLabBox.width,
      `header action stays within the workspace ${JSON.stringify(viewport)}`,
    ).toBeLessThanOrEqual(workspaceHeaderBox.x + workspaceHeaderBox.width);
    expect(
      boundaryBadgesBox.x,
      `workspace control ${JSON.stringify(viewport)}`,
    ).toBeGreaterThanOrEqual(primaryCanvasBox.x);
    expect(
      collapseWorkspaceBox.x >= boundaryBadgesBox.x + boundaryBadgesBox.width ||
        collapseWorkspaceBox.y >=
          boundaryBadgesBox.y + boundaryBadgesBox.height,
      `workspace controls do not overlap ${JSON.stringify(viewport)}`,
    ).toBe(true);
    expect(
      collapseWorkspaceBox.x + collapseWorkspaceBox.width,
      `workspace controls stay in their pane ${JSON.stringify(viewport)}`,
    ).toBeLessThanOrEqual(primaryCanvasBox.x + primaryCanvasBox.width);
    expect(
      openComposerBox.x,
      `queue action ${JSON.stringify(viewport)}`,
    ).toBeGreaterThanOrEqual(primaryCanvasBox.x);
    expect(
      openComposerBox.x + openComposerBox.width,
      `queue action ${JSON.stringify(viewport)}`,
    ).toBeLessThanOrEqual(primaryCanvasBox.x + primaryCanvasBox.width);
    expect(
      openComposerBox.x >= queueTitleBox.x + queueTitleBox.width ||
        openComposerBox.y >= queueTitleBox.y + queueTitleBox.height,
      `queue action does not overlap its title ${JSON.stringify(viewport)}`,
    ).toBe(true);
    for (const [name, target] of Object.entries({
      openComposer,
      collapseWorkspace,
      openStrategyLab,
      candidateSelector,
      sourceSummary,
      methodSummary,
      contextSummary,
    })) {
      expect(
        Math.round((await target.boundingBox())!.height),
        `${name} ${JSON.stringify(viewport)}`,
      ).toBeGreaterThanOrEqual(44);
    }
    await openComposer.click();
    await expect(composer).toBeVisible();

    const queueBox = (await queue.boundingBox())!;
    const composerBox = (await composer.boundingBox())!;
    const geometry = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      return {
        contentOverflow: content.scrollWidth - content.clientWidth,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      };
    });

    expect(geometry.documentOverflow, JSON.stringify(viewport)).toBe(0);
    expect(geometry.contentOverflow, JSON.stringify(viewport)).toBe(0);
    expect(
      await candidateWorkspace.evaluate((candidate) => {
        const tasks = document.querySelector(
          'section[aria-labelledby="ai-research-queue-title"]',
        )!;
        return Boolean(
          candidate.compareDocumentPosition(tasks) &
          Node.DOCUMENT_POSITION_FOLLOWING,
        );
      }),
      'saved candidate evidence precedes task drafting',
    ).toBe(true);
    if (viewport.width >= 1280) {
      expect(queueBox.x, JSON.stringify(viewport)).toBeLessThan(composerBox.x);
    } else {
      expect(queueBox.y, JSON.stringify(viewport)).toBeLessThan(composerBox.y);
    }

    await page
      .getByRole('button', { name: 'Close task draft', exact: true })
      .click();
    await expect(composer).toHaveCount(0);
    await contextSummary.focus();
    await contextSummary.press('Enter');
    await expect(contextMetrics).toHaveAttribute('open', '');
    await expect(contextMetrics).toContainText('Backtest context');
    await expect(contextMetrics).toContainText('Strategy context');
    await contextSummary.press('Enter');
    await expect(contextMetrics).not.toHaveAttribute('open', '');
  }
  expect(writes).toEqual([]);
});

test('activity keeps immutable history in the first reading path across all acceptance viewports', async ({
  page,
}) => {
  test.setTimeout(60_000);
  await page.setViewportSize(overviewAcceptanceViewports[0]);
  const entriesResponse = page.waitForResponse(
    (response) =>
      response.request().method() === 'GET' &&
      new URL(response.url()).pathname === '/api/ledger/entries',
  );
  await page.goto('/activity');
  const response = await entriesResponse;
  expect(response.ok()).toBe(true);
  const entries = (await response.json()) as unknown;
  const hasEntries = Array.isArray(entries) && entries.length > 0;
  const historySurface = page.locator(
    '[data-activity-surface="audit-history"]',
  );
  const historyRegion = page.getByRole('region', {
    name: /Recent entries|最近流水/,
    exact: true,
  });
  const historyTableScroll = page.getByTestId('activity-history-table-scroll');
  const historyTable = page.getByTestId('activity-history-table');
  const historyRows = page.getByTestId('activity-history-rows').locator('tr');
  const showMore = page.getByTestId('activity-history-show-more');
  const emptyState = page.getByTestId('activity-history-empty');
  await expect(historySurface).toBeVisible({ timeout: 15_000 });
  if (hasEntries) {
    await expect(historyRegion).toBeVisible();
    await expect(emptyState).toHaveCount(0);
  } else {
    await expect(emptyState).toBeVisible();
    await expect(historyRegion).toHaveCount(0);
  }

  for (const viewport of overviewAcceptanceViewports) {
    await page.setViewportSize(viewport);
    const geometry = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      const categoryFilter = document.querySelector(
        '[aria-label="Ledger category filter"], [aria-label="流水分类筛选"]',
      ) as HTMLElement | null;
      const historySurface = document.querySelector(
        '[data-activity-surface="audit-history"]',
      ) as HTMLElement;
      const region = document.querySelector(
        '[data-activity-surface="audit-history"] [role="region"][aria-label="Recent entries"], [data-activity-surface="audit-history"] [role="region"][aria-label="最近流水"]',
      ) as HTMLElement | null;
      const tableScroll = document.querySelector(
        '[data-testid="activity-history-table-scroll"]',
      ) as HTMLElement | null;
      const table = tableScroll?.querySelector('table') ?? null;
      const notes = Array.from(
        document.querySelectorAll('[data-testid="activity-note"]'),
      ) as HTMLElement[];
      const emptyState = document.querySelector(
        '[data-testid="activity-history-empty"]',
      ) as HTMLElement | null;
      return {
        categoryFilterHeight:
          categoryFilter?.getBoundingClientRect().height ?? null,
        categoryFilterOverflow:
          categoryFilter === null
            ? null
            : categoryFilter.scrollWidth - categoryFilter.clientWidth,
        contentOverflow: content.scrollWidth - content.clientWidth,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        emptyStateTop: emptyState?.getBoundingClientRect().top ?? null,
        historyLocalOverflow:
          region === null ? null : region.scrollWidth - region.clientWidth,
        historyVerticalOverflow:
          region === null ? null : region.scrollHeight - region.clientHeight,
        historySurfaceTop: historySurface.getBoundingClientRect().top,
        tableScrollDisplay:
          tableScroll === null ? null : getComputedStyle(tableScroll).display,
        tableScrollHorizontalOverflow:
          tableScroll === null
            ? null
            : tableScroll.scrollWidth - tableScroll.clientWidth,
        tableScrollVerticalOverflow:
          tableScroll === null
            ? null
            : tableScroll.scrollHeight - tableScroll.clientHeight,
        tableTop: table?.getBoundingClientRect().top ?? null,
        truncatedNoteCount: notes.filter(
          (note) =>
            Number.parseInt(getComputedStyle(note).webkitLineClamp, 10) > 0,
        ).length,
      };
    });

    expect(geometry.documentOverflow, JSON.stringify(viewport)).toBe(0);
    expect(geometry.contentOverflow, JSON.stringify(viewport)).toBe(0);
    expect(geometry.historySurfaceTop, JSON.stringify(viewport)).toBeLessThan(
      viewport.height,
    );
    if (hasEntries) {
      expect(
        Math.round(geometry.categoryFilterHeight ?? Number.POSITIVE_INFINITY),
        JSON.stringify(viewport),
      ).toBeLessThanOrEqual(48);
      expect(
        geometry.tableTop ?? Number.POSITIVE_INFINITY,
        JSON.stringify(viewport),
      ).toBeLessThan(viewport.width < 640 ? viewport.height * 0.9 : 700);
      expect(geometry.historyLocalOverflow ?? 0, JSON.stringify(viewport)).toBe(
        0,
      );
      expect(
        geometry.historyVerticalOverflow ?? 0,
        JSON.stringify(viewport),
      ).toBe(0);
      expect(
        geometry.tableScrollVerticalOverflow ?? 0,
        JSON.stringify(viewport),
      ).toBe(0);
      expect(geometry.truncatedNoteCount, JSON.stringify(viewport)).toBe(0);
      if (viewport.width < 640) {
        expect(
          geometry.categoryFilterOverflow ?? 0,
          JSON.stringify(viewport),
        ).toBeGreaterThan(0);
        expect(
          geometry.tableScrollHorizontalOverflow ?? 0,
          JSON.stringify(viewport),
        ).toBe(0);
      }
      expect(geometry.tableScrollDisplay, JSON.stringify(viewport)).not.toBe(
        'none',
      );
      await expect(historyTable).toBeVisible();
      const initialVisibleCount = Math.min(
        Array.isArray(entries) ? entries.length : 0,
        8,
      );
      await expect(historyRows).toHaveCount(initialVisibleCount);
      if (Array.isArray(entries) && entries.length > 8) {
        await expect(showMore).toBeVisible();
        expect(
          Math.round((await showMore.boundingBox())!.height),
          JSON.stringify(viewport),
        ).toBeGreaterThanOrEqual(44);
      }
    } else {
      expect(geometry.emptyStateTop, JSON.stringify(viewport)).not.toBeNull();
      expect(
        geometry.emptyStateTop ?? Number.POSITIVE_INFINITY,
        JSON.stringify(viewport),
      ).toBeLessThan(viewport.height);
    }
  }

  if (Array.isArray(entries) && entries.length > 8) {
    await showMore.click();
    const expandedVisibleCount = Math.min(entries.length, 16);
    await expect(historyRows).toHaveCount(expandedVisibleCount);
  }
});

test('portfolio keeps filtering ordered above a compact holdings projection', async ({
  page,
}) => {
  await installOverviewFixture(page);
  await page.route('**/api/portfolio', (route) =>
    route.fulfill({ json: overviewFixture().snapshot }),
  );
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/portfolio');

  const filterBar = page.locator('[data-workbench-primitive="filter-bar"]');
  await expect(page.getByTestId('portfolio-summary-strip')).toBeVisible();
  await expect(filterBar).toBeVisible();
  await expect(filterBar.getByRole('textbox')).toBeVisible();
  await expect(filterBar.getByRole('combobox')).toHaveCount(2);
  const moreFilters = filterBar.getByRole('button', {
    name: 'More filters',
    exact: true,
  });
  await expect(moreFilters).toHaveAttribute('aria-expanded', 'false');
  await moreFilters.click();
  await expect(filterBar.getByRole('combobox')).toHaveCount(4);
  const hideFilters = filterBar.getByRole('button', {
    name: /^Hide filters(?: · \d+ active filters?)?$/,
  });
  await expect(hideFilters).toHaveAttribute('aria-expanded', 'true');
  const quoteFilter = filterBar.getByRole('combobox', {
    name: 'Quote state',
    exact: true,
  });
  await quoteFilter.selectOption('healthy');
  await expect(hideFilters).toHaveAccessibleName(
    'Hide filters · 1 active filter',
  );
  await hideFilters.click();
  await expect(filterBar.getByRole('combobox')).toHaveCount(2);
  const activeFilters = filterBar.getByRole('button', {
    name: 'More filters · 1 active filter',
    exact: true,
  });
  await expect(activeFilters).toHaveAttribute('aria-expanded', 'false');
  await activeFilters.click();
  await expect(quoteFilter).toHaveValue('healthy');
  await quoteFilter.selectOption('all');

  const firstTableCell = page
    .locator('.app-positions-table .app-data-table th')
    .first();
  if ((await firstTableCell.count()) > 0) {
    expect(
      await firstTableCell.evaluate(
        (element) => getComputedStyle(element).position,
      ),
    ).toBe('sticky');
  }

  const geometry = await page.evaluate(() => {
    const content = document.querySelector('.app-shell-content') as HTMLElement;
    const tableShell = document.querySelector(
      '.app-positions-table [data-testid="positions-table-scroll"]',
    ) as HTMLElement | null;
    const liveHoldings = document.querySelector(
      '[data-testid="live-holdings-board"]',
    ) as HTMLElement | null;
    const tableHeaders = Array.from(
      document.querySelectorAll('[data-testid="positions-table-desktop"] th'),
    ).map((header) => header.textContent?.trim());
    return {
      contentOverflow: content.scrollWidth - content.clientWidth,
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      tableOverflow: tableShell
        ? tableShell.scrollWidth - tableShell.clientWidth
        : 0,
      liveHoldingsOverflow: liveHoldings
        ? liveHoldings.scrollWidth - liveHoldings.clientWidth
        : 0,
      tableHeaders,
    };
  });
  expect(geometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(geometry.contentOverflow).toBeLessThanOrEqual(0);
  expect(geometry.tableOverflow).toBeGreaterThanOrEqual(0);
  expect(geometry.liveHoldingsOverflow).toBeLessThanOrEqual(0);
  if (geometry.tableHeaders.length > 0) {
    expect(geometry.tableHeaders.slice(0, 7)).toEqual([
      'Symbol',
      'Market Value',
      'Weight',
      'Day’s P&L%¥',
      'Floating P&L%¥',
      'Realized PnL',
      'Quote State',
    ]);
  }
});

test('empty portfolio offers first activity before secondary analysis', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/portfolio');
  const holdings = page.getByTestId('portfolio-current-holdings');
  await expect(
    holdings.getByRole('link', { name: 'Record first activity' }),
  ).toHaveAttribute('href', '/activity');
  await expect(
    holdings.locator('[data-workbench-primitive="filter-bar"]'),
  ).toHaveCount(0);
  await expect(page.getByTestId('portfolio-analysis')).not.toHaveAttribute(
    'open',
  );
  await expect(page.getByTestId('portfolio-history')).not.toHaveAttribute(
    'open',
  );
});

test('portfolio initial load preserves the holdings hierarchy without fabricated values', async ({
  page,
}) => {
  let duplicatePositionsRequestCount = 0;
  const analysisRequestCount = {
    cockpit: 0,
    liveHoldings: 0,
    strategyContribution: 0,
  };
  let releasePrimaryResponses = () => {};
  const primaryResponsesHeld = new Promise<void>((resolve) => {
    releasePrimaryResponses = resolve;
  });
  const holdPrimaryResponse = async (route: Route) => {
    const response = await route.fetch();
    await primaryResponsesHeld;
    await route.fulfill({ response });
  };

  await page.route('**/api/portfolio/positions', async (route) => {
    duplicatePositionsRequestCount += 1;
    await route.abort();
  });
  page.on('request', (request) => {
    const pathname = new URL(request.url()).pathname;
    if (pathname === '/api/portfolio/cockpit') {
      analysisRequestCount.cockpit += 1;
    } else if (pathname === '/api/portfolio/live-holdings') {
      analysisRequestCount.liveHoldings += 1;
    } else if (pathname === '/api/account-strategy/contribution') {
      analysisRequestCount.strategyContribution += 1;
    }
  });
  await page.route('**/api/portfolio', holdPrimaryResponse);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/portfolio');

  const loadingSummary = page.getByTestId('portfolio-loading-summary');
  const loadingHoldings = page.getByTestId(
    'portfolio-loading-current-holdings',
  );
  const loadingFilters = page.getByTestId('portfolio-loading-filters');
  const loadingRows = page.getByTestId('portfolio-loading-rows');

  await expect(loadingSummary).toBeVisible();
  await expect(loadingSummary.locator(':scope > *')).toHaveCount(6);
  await expect(
    loadingHoldings.getByRole('heading', { level: 2 }),
  ).toBeVisible();
  await expect(loadingFilters).toBeVisible();
  await expect(loadingRows.locator(':scope > *')).toHaveCount(4);
  await expect(loadingSummary).not.toContainText(/[¥$€£]|\d+[,.]\d{2}/);
  await expect(loadingRows).toHaveText('');
  expect(analysisRequestCount).toEqual({
    cockpit: 0,
    liveHoldings: 0,
    strategyContribution: 0,
  });

  const loadingGeometry = await page.evaluate(() => {
    const summary = document.querySelector(
      '[data-testid="portfolio-loading-summary"]',
    )!;
    const holdings = document.querySelector(
      '[data-testid="portfolio-loading-current-holdings"]',
    )!;
    return {
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      summaryBottom: summary.getBoundingClientRect().bottom,
      holdingsTop: holdings.getBoundingClientRect().top,
    };
  });
  expect(loadingGeometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(loadingGeometry.holdingsTop).toBeGreaterThanOrEqual(
    loadingGeometry.summaryBottom,
  );

  releasePrimaryResponses();
  await expect(page.getByTestId('portfolio-summary-strip')).toBeVisible();
  await expect(page.getByTestId('portfolio-current-holdings')).toBeVisible();
  expect(duplicatePositionsRequestCount).toBe(0);
  await expect.poll(() => analysisRequestCount.liveHoldings).toBe(1);
  expect(analysisRequestCount.cockpit).toBe(0);
  expect(analysisRequestCount.strategyContribution).toBe(0);

  await page.getByTestId('portfolio-analysis').locator('summary').click();
  await page.getByRole('button', { name: /Strategy|策略/ }).click();
  await expect.poll(() => analysisRequestCount.cockpit).toBe(1);
  await expect.poll(() => analysisRequestCount.strategyContribution).toBe(1);
  expect(analysisRequestCount.liveHoldings).toBe(1);
});

test('desktop overview shares its account read with the toolbar and consumes the reviewed plan', async ({
  page,
}) => {
  await installOverviewFixture(page);
  const state = overviewFixture();
  const session = {
    ...state.overview.market_session,
    status: 'open',
    market_date: overviewTradingPlanFixture.plan_date,
  };
  const requests: string[] = [];
  page.on('request', (request) =>
    requests.push(new URL(request.url()).pathname),
  );
  await page.route(/\/api\/portfolio\/state\?include_plan=true$/, (route) =>
    route.fulfill({
      json: {
        ...state,
        overview: { ...state.overview, market_session: session },
        summary: {
          ...state.summary,
          daily_operations: { default_execution_mode: 'manual_confirmation' },
        },
        trading_plan: overviewTradingPlanFixture,
      },
    }),
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/overview');
  await expect(page.getByTestId('overview-total-value')).toContainText(
    '100,500.00',
  );
  await expect(
    page.getByTestId('overview-recommendation-evidence'),
  ).toBeVisible();
  await expect(page.getByTestId('status-pill-valuation')).toBeVisible();
  expect(
    requests.filter((path) => path === '/api/portfolio/state'),
  ).toHaveLength(1);
  expect(requests).not.toContain('/api/portfolio/overview');
  expect(requests).not.toContain('/api/decision/trading-plan');
});

test('overview loads one account projection before history without fabricated financial values', async ({
  page,
}) => {
  const requestedPaths: string[] = [];
  let releaseAccount = () => {};
  const held = new Promise<void>((resolve) => {
    releaseAccount = resolve;
  });
  await installOverviewFixture(page);
  await page.route(
    /\/api\/portfolio\/state(?:\?include_plan=true)?$/,
    async (route) => {
      await held;
      await route.fulfill({ json: overviewFixture() });
    },
  );
  page.on('request', (request) => {
    requestedPaths.push(new URL(request.url()).pathname);
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/overview');
  const loading = page.getByTestId('overview-loading-workspace');
  await expect(loading).toBeVisible();
  await expect(page.getByTestId('overview-financial-canvas')).not.toContainText(
    /[¥$€£]|\d+[,\.]\d{2}/,
  );
  await expect(page.getByTestId('overview-summary')).toHaveCount(0);
  for (const path of [
    '/api/portfolio/equity-curve/series',
    '/api/decision/trading-plan',
  ]) {
    expect(requestedPaths).not.toContain(path);
  }
  releaseAccount();
  await expect(page.getByTestId('overview-total-value')).toContainText(
    '100,500.00',
  );
  await expect
    .poll(() => requestedPaths.includes('/api/portfolio/equity-curve/series'))
    .toBe(true);
  await expect
    .poll(() => requestedPaths.includes('/api/decision/trading-plan'))
    .toBe(true);
  for (const path of [
    '/api/portfolio/overview',
    '/api/portfolio',
    '/api/portfolio/explainability',
    '/api/operations/today',
    '/api/decision/today',
  ]) {
    expect(requestedPaths).not.toContain(path);
  }
});

for (const width of [1440, 390]) {
  test(`overview keeps the morning record in place during account loading at ${width}px`, async ({
    page,
  }) => {
    const day = '2026-09-11';
    const state = overviewFixture();
    const { promise, resolve } = Promise.withResolvers<void>();
    await installOverviewFixture(page);
    await page.route(
      /\/api\/portfolio\/state(?:\?include_plan=true)?$/,
      async (route) => {
        await promise;
        const session = {
          ...state.overview.market_session,
          market_date: day,
          status: 'open',
        };
        await route.fulfill({
          json: {
            ...state,
            overview: { ...state.overview, market_session: session },
          },
        });
      },
    );
    const publication = { read_only: true, authorizes_execution: false };
    await page.route('**/api/decision/ticket-review', (route) =>
      route.fulfill({
        json: {
          ...publication,
          decision_date: day,
          generation: {
            run_date: day,
            status: 'completed_with_candidates',
            scan_run_id: 'fixture-scan',
          },
          ticket_review: {
            ...publication,
            day,
            scan_run_id: 'fixture-scan',
            published_at: day + 'T09:37:24+08:00',
            notification_status: 'unverified',
            entries: [
              {
                symbol: '600001',
                action_id: 11,
                strategy_id: 'fixture',
                side: 'sell',
                reference_date: '2026-09-10',
                reference_close: 20.1,
                limit_price: '20.50',
                limit_quote_at: day + 'T09:36:02+08:00',
                actual: { status: 'no_linked_record' },
              },
            ],
          },
        },
      }),
    );
    await page.setViewportSize({ width, height: 844 });
    await page.goto('/overview');
    const panel = page.getByTestId('overview-performance-card');
    const record = panel.getByTestId('morning-ticket-review');
    await expect(page.getByTestId('overview-loading-workspace')).toBeVisible();
    await expect(record).toBeInViewport();
    await expect(record).toContainText('20.50');
    await expect(panel.locator('a[href="/trading"]')).toHaveCount(0);
    const evidence = panel.locator('a[href="/decision"]');
    await evidence.focus();
    const anchor = await page
      .getByTestId('overview-published-tickets')
      .boundingBox();
    resolve();
    await expect(page.getByTestId('overview-summary')).toBeVisible();
    await expect(
      panel.getByTestId('overview-recommendation-evidence'),
    ).toBeAttached();
    await expect(record).toBeInViewport();
    await expect(evidence).toBeFocused();
    const loaded = await panel
      .getByTestId('overview-strategy-recommendation')
      .boundingBox();
    expect(Math.abs(loaded!.x - anchor!.x)).toBeLessThan(2);
    expect(Math.abs(loaded!.y - anchor!.y)).toBeLessThan(24);
  });
}

test('overview preserves usable account values when performance history fails', async ({
  page,
}) => {
  await installOverviewFixture(page);
  await page.route('**/api/portfolio/equity-curve/series**', (route) =>
    route.fulfill({ status: 503, body: 'sanitized-history-unavailable' }),
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/overview');
  await expect(page.getByTestId('overview-total-value')).toContainText(
    '100,500.00',
  );
  await expect(page.getByTestId('overview-data-status')).toHaveCount(0);
  await expect(
    page
      .getByTestId('overview-performance-card')
      .getByRole('button', { name: /Retry/ }),
  ).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId('overview-holdings-section')).toBeVisible();
  expect(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
    ),
  ).toBe(0);
});

test('risk initial load preserves priorities, metrics, and controlled-action hierarchy', async ({
  page,
}) => {
  let duplicateRiskSummaryRequestCount = 0;
  let releaseStateResponse = () => {};
  let releaseWorkspaceResponse = () => {};
  const stateResponseHeld = new Promise<void>((resolve) => {
    releaseStateResponse = resolve;
  });
  const workspaceResponseHeld = new Promise<void>((resolve) => {
    releaseWorkspaceResponse = resolve;
  });
  const holdPrimaryResponse = async (
    route: Route,
    responseHeld: Promise<void>,
  ) => {
    const response = await route.fetch();
    await responseHeld;
    await route.fulfill({ response });
  };

  await page.route('**/api/portfolio/risk-summary', async (route) => {
    duplicateRiskSummaryRequestCount += 1;
    await route.abort();
  });
  await page.route(
    /\/api\/portfolio\/state(?:\?include_plan=true)?$/,
    (route) => holdPrimaryResponse(route, stateResponseHeld),
  );
  await page.route('**/api/portfolio/risk-workspace', (route) =>
    holdPrimaryResponse(route, workspaceResponseHeld),
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/risk');

  const loadingWorkspace = page.getByTestId('risk-loading-workspace');
  const priorities = page.getByTestId('risk-loading-blocking-register');
  const metrics = page.getByTestId('risk-loading-metrics');
  const controlledAction = page.getByTestId('risk-loading-controlled-action');

  await expect(loadingWorkspace).toBeVisible();
  await expect(
    page.getByRole('heading', { name: 'Risk control center' }),
  ).toHaveCount(1);
  await expect(
    loadingWorkspace.getByRole('heading', {
      level: 2,
      name: 'Checking risk evidence',
      exact: true,
    }),
  ).toBeVisible();
  await expect(
    priorities.getByRole('heading', {
      level: 2,
      name: 'Active risk priorities',
      exact: true,
    }),
  ).toBeVisible();
  await expect(
    metrics.getByRole('heading', {
      level: 2,
      name: 'Risk metrics',
      exact: true,
    }),
  ).toBeVisible();
  await expect(
    controlledAction.getByRole('heading', {
      level: 2,
      name: 'Controlled action',
      exact: true,
    }),
  ).toBeVisible();
  await expect(page.getByTestId('risk-loading-exceptions')).toHaveCount(0);
  await expect(
    priorities.getByText('Loading', { exact: true }).first(),
  ).toBeVisible();
  await expect(
    metrics.getByLabel('Risk metrics · Loading', { exact: true }),
  ).toBeVisible();
  await expect(metrics).not.toContainText(/[¥$€£]|\d+[,.]\d{2}/);

  const loadingGeometry = await page.evaluate(() => {
    const priorities = document.querySelector(
      '[data-testid="risk-loading-blocking-register"]',
    )!;
    const metrics = document.querySelector(
      '[data-testid="risk-loading-metrics"]',
    )!;
    const controlledAction = document.querySelector(
      '[data-testid="risk-loading-controlled-action"]',
    )!;
    return {
      controlledActionTop: controlledAction.getBoundingClientRect().top,
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      metricsBottom: metrics.getBoundingClientRect().bottom,
      metricsTop: metrics.getBoundingClientRect().top,
      prioritiesTop: priorities.getBoundingClientRect().top,
    };
  });
  expect(loadingGeometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(loadingGeometry.metricsTop).toBeGreaterThan(
    loadingGeometry.prioritiesTop,
  );
  expect(loadingGeometry.controlledActionTop).toBeGreaterThanOrEqual(
    loadingGeometry.metricsBottom,
  );

  releaseStateResponse();
  const liveExceptions = page.getByTestId('risk-loading-live-exceptions');
  const partialWorkspace = page.getByTestId('risk-partial-workspace');
  await expect(partialWorkspace).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('risk-loading-workspace')).toHaveCount(0);
  await expect(
    partialWorkspace.getByRole('heading', {
      name: 'Checking risk evidence',
    }),
  ).toHaveCount(0);
  await expect(priorities).toHaveAttribute('aria-busy', 'false');
  await expect(metrics).toHaveAttribute('aria-busy', 'true');
  await expect(controlledAction).toHaveAttribute('aria-busy', 'true');
  await expect(liveExceptions).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('risk-loading-exceptions')).toHaveCount(0);
  await expect(page.getByTestId('risk-loading-live-metrics')).toHaveCount(0);

  const partialGeometry = await page.evaluate(() => {
    const liveExceptions = document.querySelector(
      '[data-testid="risk-loading-live-exceptions"]',
    )!;
    const metrics = document.querySelector(
      '[data-testid="risk-loading-metrics"]',
    )!;
    return {
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      exceptionTop: liveExceptions.getBoundingClientRect().top,
      metricsTop: metrics.getBoundingClientRect().top,
    };
  });
  expect(partialGeometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(partialGeometry.metricsTop).toBeGreaterThan(
    partialGeometry.exceptionTop,
  );

  await page.setViewportSize({ width: 834, height: 1112 });
  const tabletPartialGeometry = await page.evaluate(() => {
    const liveExceptions = document.querySelector(
      '[data-testid="risk-loading-live-exceptions"]',
    )!;
    const metrics = document.querySelector(
      '[data-testid="risk-loading-metrics"]',
    )!;
    return {
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      exceptionTop: liveExceptions.getBoundingClientRect().top,
      metricsTop: metrics.getBoundingClientRect().top,
    };
  });
  expect(tabletPartialGeometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(tabletPartialGeometry.metricsTop).toBeGreaterThan(
    tabletPartialGeometry.exceptionTop,
  );

  await page.setViewportSize({ width: 1280, height: 720 });
  const desktopPartialGeometry = await page.evaluate(() => {
    const liveExceptions = document
      .querySelector('[data-testid="risk-loading-live-exceptions"]')!
      .getBoundingClientRect();
    const metrics = document
      .querySelector('[data-testid="risk-loading-metrics"]')!
      .getBoundingClientRect();
    return {
      documentOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      exceptionRight: liveExceptions.right,
      exceptionTop: liveExceptions.top,
      metricsLeft: metrics.left,
      metricsTop: metrics.top,
    };
  });
  expect(desktopPartialGeometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(desktopPartialGeometry.metricsLeft).toBeGreaterThanOrEqual(
    desktopPartialGeometry.exceptionRight,
  );
  expect(
    Math.abs(
      desktopPartialGeometry.metricsTop - desktopPartialGeometry.exceptionTop,
    ),
  ).toBeLessThanOrEqual(80);

  releaseWorkspaceResponse();
  await expect(page.getByTestId('risk-blocking-register')).toBeVisible();
  await expect(page.getByTestId('risk-threshold-register')).toBeVisible();
  await expect(page.getByTestId('risk-summary-loading-state')).toHaveCount(0);
  await page.setViewportSize({ width: 834, height: 1112 });
  expect(
    await page
      .getByTestId('risk-threshold-table')
      .locator('tbody th[scope="row"]')
      .evaluateAll((elements) =>
        elements.every((element) => {
          const style = getComputedStyle(element);
          return (
            element.scrollWidth <= element.clientWidth + 1 &&
            style.whiteSpace === 'normal' &&
            style.textOverflow !== 'ellipsis'
          );
        }),
      ),
  ).toBe(true);
  expect(duplicateRiskSummaryRequestCount).toBe(0);
});

test('portfolio mobile keeps holdings or an explicit empty state below disclosed filters', async ({
  page,
}) => {
  await installOverviewFixture(page);
  await page.route('**/api/portfolio', (route) =>
    route.fulfill({ json: overviewFixture().snapshot }),
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/portfolio');

  const filterBar = page.locator('[data-workbench-primitive="filter-bar"]');
  const moreFilters = filterBar.locator(
    'button[aria-controls="portfolio-secondary-filters"]',
  );
  const currentHoldings = page.getByTestId('portfolio-current-holdings');
  const populatedSurface = currentHoldings.getByTestId('positions-mobile-list');
  const emptySurface = currentHoldings.getByText(
    'No holdings yet. Add trades from Activity first.',
    { exact: true },
  );
  const holdingsSurface = populatedSurface.or(emptySurface);
  const desktopTable = currentHoldings.getByTestId('positions-table-desktop');

  await expect(moreFilters).toBeVisible();
  await expect(filterBar.locator('select:visible')).toHaveCount(2);
  await expect(moreFilters).toHaveAttribute('aria-expanded', 'false');
  await expect(holdingsSurface).toBeVisible();
  await expect(desktopTable).toBeHidden();
  if ((await populatedSurface.count()) > 0) {
    const mobileRows = populatedSurface.locator(
      '[data-testid^="position-mobile-row-"]',
    );
    expect(await mobileRows.count()).toBeGreaterThan(0);
    await expect(mobileRows.first()).toBeVisible();
  } else {
    await expect(emptySurface).toBeVisible();
  }

  const compactControlHeights = await filterBar
    .locator('button:visible, input:visible, select:visible')
    .evaluateAll((elements) =>
      elements.map((element) => element.getBoundingClientRect().height),
    );
  const minimumControlHeight =
    Math.round(Math.min(...compactControlHeights) * 100) / 100;
  expect(minimumControlHeight).toBeGreaterThanOrEqual(44);
  const collapsedFilterHeight = (await filterBar.boundingBox())!.height;

  await moreFilters.click();

  await expect(moreFilters).toHaveAttribute('aria-expanded', 'true');
  await expect(filterBar.locator('select:visible')).toHaveCount(5);
  const expandedFilterBox = (await filterBar.boundingBox())!;
  const expandedHoldingsTop = (await holdingsSurface.boundingBox())!.y;
  expect(expandedFilterBox.height).toBeGreaterThan(collapsedFilterHeight);
  expect(expandedHoldingsTop).toBeGreaterThanOrEqual(
    expandedFilterBox.y + expandedFilterBox.height,
  );

  const documentOverflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  );
  expect(documentOverflow).toBeLessThanOrEqual(0);
});

test('holding detail keeps route identity during missing-state resolution', async ({
  page,
}) => {
  await page.route('**/api/portfolio', async (route) => {
    const response = await route.fetch();
    await new Promise((resolve) => setTimeout(resolve, 1_200));
    await route.fulfill({ response });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/portfolio/TEST-MISSING');

  const header = page.getByTestId('holding-detail-header');
  const returnLink = header.getByRole('link', {
    name: 'Return to holdings list',
  });
  await expect(
    header.getByRole('heading', {
      level: 1,
      name: 'TEST-MISSING Position',
    }),
  ).toBeVisible();
  await expect(returnLink).toBeVisible();
  await expect(page.getByText('Loading holding detail.')).toBeVisible();
  await expect(page.getByTestId('evidence-loading-workspace')).toBeVisible();
  await expect(page.getByTestId('evidence-loading-sidebar')).toBeHidden();

  const geometry = await returnLink.evaluate((link) => ({
    documentOverflow:
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
    height: link.getBoundingClientRect().height,
  }));
  expect(geometry.documentOverflow).toBeLessThanOrEqual(0);
  expect(Math.round(geometry.height)).toBeGreaterThanOrEqual(44);
  await expect(
    page.getByText(
      'This symbol is not present in the current portfolio snapshot.',
    ),
  ).toBeVisible({ timeout: 15_000 });
});

test('holding detail keeps realized and unrealized PnL context readable on laptop', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  const snapshotResponse = await page.request.get('/api/portfolio');
  expect(snapshotResponse.ok()).toBeTruthy();
  const snapshot = (await snapshotResponse.json()) as Record<string, unknown>;
  await page.route('**/api/portfolio', async (route) => {
    await route.fulfill({
      json: {
        ...snapshot,
        positions: [
          {
            symbol: '603659',
            display_name: '璞泰来',
            asset_class: 'stock',
            quantity: 400,
            available_qty: 400,
            frozen_qty: 0,
            avg_cost: 25.97,
            latest_price: 23.93,
            market_value: 9556,
            today_change: 36,
            unrealized_pnl: -815.6,
            realized_pnl: 192.9,
            commission_paid: 5,
            quote_timestamp: '2026-08-03T15:00:00+08:00',
            quote_status: 'stale',
            quote_source: 'market_bar_close',
            quote_age_seconds: 18000,
            stale_reason: 'market_closed',
            using_persistent_cache: true,
          },
        ],
      },
    });
  });

  await page.goto('/portfolio/603659');
  const summary = page.getByTestId('holding-summary-metrics');
  await expect(summary).toBeVisible({ timeout: 15_000 });
  const unrealizedDetail = summary
    .locator('.app-metric-strip-item')
    .filter({ hasText: 'Floating P&L' })
    .locator('div.app-type-label');
  await expect(unrealizedDetail).toContainText('Realized PnL ¥192.90');

  const geometry = await unrealizedDetail.evaluate((element) => ({
    clientWidth: element.clientWidth,
    scrollWidth: element.scrollWidth,
    whiteSpace: window.getComputedStyle(element).whiteSpace,
  }));
  expect(geometry.scrollWidth).toBeLessThanOrEqual(geometry.clientWidth);
  expect(geometry.whiteSpace).toBe('pre-line');
});

test('portfolio mobile bounds long persisted holding rows in Latte and Mocha', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/portfolio', async (route) => {
    const response = await route.fetch();
    const snapshot = await response.json();
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ...snapshot,
        positions: [
          {
            symbol: '012710',
            display_name: '华夏核心成长混合型证券投资基金超长持久化名称C',
            asset_class: 'fund',
            quantity: 898.3131,
            available_qty: 898.3131,
            frozen_qty: 0,
            avg_cost: 1.0018,
            latest_price: 0.6399,
            market_value: 574.83,
            today_change: 13.74,
            unrealized_pnl: -325.17,
            realized_pnl: 0,
            commission_paid: 0,
            quote_timestamp: '2026-07-27T15:00:00+08:00',
            quote_status: 'stale',
            quote_source: 'market_bar_close',
            quote_age_seconds: 162000,
            stale_reason: 'quote_older_than_expected_session',
            using_persistent_cache: true,
          },
        ],
        allocation: [
          {
            symbol: '012710',
            name: '华夏核心成长混合型证券投资基金超长持久化名称C',
            weight: 1,
            value: 574.83,
            asset_class: 'fund',
          },
        ],
      }),
    });
  });

  await page.goto('/portfolio');
  const list = page.getByTestId('positions-mobile-list');
  const row = page.getByTestId('position-mobile-row-012710');
  await expect(row).toBeVisible();

  for (const theme of ['light', 'dark'] as const) {
    await selectMobileTheme(page, theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);

    const geometry = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      const list = document.querySelector(
        '[data-testid="positions-mobile-list"]',
      ) as HTMLElement;
      const row = document.querySelector(
        '[data-testid="position-mobile-row-012710"]',
      ) as HTMLAnchorElement;
      const listBounds = list.getBoundingClientRect();
      const rowBounds = row.getBoundingClientRect();
      return {
        contentOverflow: content.scrollWidth - content.clientWidth,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        listOverflow: list.scrollWidth - list.clientWidth,
        rowLeft: rowBounds.left,
        rowRight: rowBounds.right,
        listLeft: listBounds.left,
        listRight: listBounds.right,
      };
    });

    expect(geometry.documentOverflow, `${theme} document`).toBeLessThanOrEqual(
      0,
    );
    expect(geometry.contentOverflow, `${theme} content`).toBeLessThanOrEqual(0);
    expect(geometry.listOverflow, `${theme} list`).toBeLessThanOrEqual(0);
    expect(geometry.rowLeft, `${theme} row left`).toBeGreaterThanOrEqual(
      geometry.listLeft,
    );
    expect(geometry.rowRight, `${theme} row right`).toBeLessThanOrEqual(
      geometry.listRight,
    );
  }
});

test('portfolio account and strategy evidence stay flat across themes and target widths', async ({
  page,
}) => {
  test.setTimeout(180_000);

  for (const theme of ['light', 'dark'] as const) {
    for (const viewport of [
      { width: 1440, height: 900 },
      { width: 1280, height: 800 },
      { width: 834, height: 900 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(viewport);
      await page.goto('/portfolio');
      await page.evaluate((nextTheme) => {
        window.localStorage.setItem('karkinos.theme', nextTheme);
      }, theme);
      await page.reload();

      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();

      const accountGeometry = await page.evaluate(() => {
        const content = document.querySelector(
          '.app-shell-content',
        ) as HTMLElement;
        const liveHoldings = document.querySelector(
          '[data-testid="live-holdings-board"]',
        ) as HTMLElement | null;
        return {
          contentOverflow: content.scrollWidth - content.clientWidth,
          documentOverflow:
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
          liveHoldingsOverflow: liveHoldings
            ? liveHoldings.scrollWidth - liveHoldings.clientWidth
            : 0,
        };
      });
      expect(
        accountGeometry.documentOverflow,
        `${theme} ${viewport.width}`,
      ).toBeLessThanOrEqual(0);
      expect(
        accountGeometry.contentOverflow,
        `${theme} ${viewport.width}`,
      ).toBeLessThanOrEqual(0);
      expect(
        accountGeometry.liveHoldingsOverflow,
        `${theme} ${viewport.width}`,
      ).toBeLessThanOrEqual(0);

      const analysis = page.getByTestId('portfolio-analysis');
      if ((await analysis.getAttribute('open')) === null) {
        await analysis.locator('summary').click();
      }
      await page.getByRole('button', { name: /Strategy|策略/ }).click();
      const contribution = page.getByTestId('strategy-contribution-gate-card');
      await expect(contribution).toBeVisible();
      const contributionGeometry = await contribution.evaluate((element) => ({
        legacyTerminal: element.querySelectorAll(
          '.app-terminal-panel,.app-terminal-inner',
        ).length,
        oversizedRadii: element.querySelectorAll('.rounded-2xl,.rounded-3xl')
          .length,
        width: element.getBoundingClientRect().width,
      }));
      expect(
        contributionGeometry.legacyTerminal,
        `${theme} ${viewport.width}`,
      ).toBe(0);
      expect(
        contributionGeometry.oversizedRadii,
        `${theme} ${viewport.width}`,
      ).toBe(0);
      expect(
        contributionGeometry.width,
        `${theme} ${viewport.width}`,
      ).toBeLessThanOrEqual(viewport.width);
    }
  }
});

test('market keeps context, evidence review, and provider telemetry task-ordered across themes and target widths', async ({
  page,
}) => {
  test.setTimeout(120_000);

  for (const theme of ['light', 'dark'] as const) {
    for (const viewport of overviewAcceptanceViewports) {
      await page.setViewportSize(viewport);
      await page.goto('/market');
      await page.evaluate((nextTheme) => {
        window.localStorage.setItem('karkinos.theme', nextTheme);
      }, theme);
      await page.reload();

      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      const globalEvidence = page.getByTestId('market-global-data-evidence');
      await expect(globalEvidence).not.toHaveAttribute('open', '');
      await globalEvidence.locator(':scope > summary').click();
      await expect(page.getByTestId('market-data-health-summary')).toBeVisible({
        timeout: 15_000,
      });
      await expect(
        page.getByTestId('market-provider-details'),
      ).not.toHaveAttribute('open', '');

      const budgets = globalEvidence.getByTestId(
        'market-daily-research-collection',
      );
      await expect(
        budgets.getByRole('heading', { name: /SDK requests|接口调用/ }),
      ).toBeVisible();
      await expect(
        budgets.getByText('tushare.daily', { exact: true }),
      ).toBeVisible();
      expect(
        await budgets.evaluate(
          (element) => element.scrollWidth - element.clientWidth,
        ),
      ).toBeLessThanOrEqual(1);

      const geometry = await page.evaluate(() => {
        const route = document.querySelector(
          '[data-workbench-route="market"]',
        ) as HTMLElement;
        const workspace = document.querySelector(
          '[data-testid="market-instrument-workspace"]',
        ) as HTMLElement | null;
        const list = document.querySelector(
          '[data-testid="market-instrument-list"]',
        ) as HTMLElement | null;
        const detail = document.querySelector(
          '[data-testid="market-selected-instrument"]',
        ) as HTMLElement | null;
        const review = document.querySelector(
          '[data-testid="current-holding-market-evidence-review"]',
        ) as HTMLElement | null;
        const mobileNavigation = document.querySelector(
          '.app-mobile-primary-nav',
        ) as HTMLElement | null;
        const chartScroll = document.querySelector(
          '[data-testid="price-structure-chart-scroll"]',
        ) as HTMLElement | null;
        const instrumentStatuses = Array.from(
          document.querySelectorAll(
            '[data-testid^="market-instrument-status-"]',
          ),
        ) as HTMLElement[];
        const instrumentNames = Array.from(
          document.querySelectorAll('[data-testid^="market-instrument-name-"]'),
        ) as HTMLElement[];
        return {
          routeOverflow: route.scrollWidth - route.clientWidth,
          documentOverflow:
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
          oversizedRadii: route.querySelectorAll('.rounded-2xl,.rounded-3xl')
            .length,
          workspaceExists: workspace !== null,
          listExists: list !== null,
          listOverflow: list ? list.scrollHeight - list.clientHeight : 0,
          listHorizontalOverflow: list
            ? list.scrollWidth - list.clientWidth
            : 0,
          listWidth: list?.getBoundingClientRect().width ?? 0,
          listX: list?.getBoundingClientRect().x ?? 0,
          listY: list?.getBoundingClientRect().y ?? 0,
          listBottom: list?.getBoundingClientRect().bottom ?? 0,
          detailWidth: detail?.getBoundingClientRect().width ?? 0,
          detailX: detail?.getBoundingClientRect().x ?? 0,
          detailY: detail?.getBoundingClientRect().y ?? 0,
          chartExists: chartScroll !== null,
          chartScrollLeft: chartScroll?.scrollLeft ?? 0,
          chartScrollMax: chartScroll
            ? chartScroll.scrollWidth - chartScroll.clientWidth
            : 0,
          chartMask: chartScroll ? getComputedStyle(chartScroll).maskImage : '',
          mobileNavigationTop:
            mobileNavigation?.getBoundingClientRect().top ?? 0,
          instrumentStatusCount: instrumentStatuses.length,
          instrumentStatusOverflow: instrumentStatuses.reduce(
            (largest, element) =>
              Math.max(largest, element.scrollWidth - element.clientWidth),
            0,
          ),
          instrumentStatusVerticalOverflow: instrumentStatuses.reduce(
            (largest, element) =>
              Math.max(largest, element.scrollHeight - element.clientHeight),
            0,
          ),
          instrumentNameOverflow: instrumentNames.reduce(
            (largest, element) =>
              Math.max(largest, element.scrollWidth - element.clientWidth),
            0,
          ),
          instrumentNamesWrap: instrumentNames.every((element) => {
            const style = getComputedStyle(element);
            return (
              style.whiteSpace === 'normal' && style.textOverflow !== 'ellipsis'
            );
          }),
          instrumentStatusesDescribed: instrumentStatuses.every(
            (element) =>
              element.id.length > 0 &&
              element.closest('button')?.getAttribute('aria-describedby') ===
                element.id,
          ),
          reviewAfterList:
            list !== null && review !== null
              ? review.getBoundingClientRect().top >
                list.getBoundingClientRect().top
              : true,
        };
      });

      expect(
        geometry.documentOverflow,
        `${theme} ${viewport.width}`,
      ).toBeLessThanOrEqual(0);
      expect(
        geometry.routeOverflow,
        `${theme} ${viewport.width}`,
      ).toBeLessThanOrEqual(0);
      expect(geometry.oversizedRadii, `${theme} ${viewport.width}`).toBe(0);
      expect(
        geometry.listOverflow,
        `${theme} ${viewport.width}`,
      ).toBeGreaterThanOrEqual(0);
      expect(geometry.reviewAfterList, `${theme} ${viewport.width}`).toBe(true);

      if (geometry.workspaceExists) {
        if (geometry.listExists) {
          expect(
            geometry.instrumentStatusCount,
            `${theme} ${viewport.width}`,
          ).toBeGreaterThan(0);
          expect(
            geometry.instrumentStatusOverflow,
            `${theme} ${viewport.width}`,
          ).toBeLessThanOrEqual(0);
          expect(
            geometry.instrumentStatusVerticalOverflow,
            `${theme} ${viewport.width}`,
          ).toBeLessThanOrEqual(0);
          expect(
            geometry.instrumentNameOverflow,
            `${theme} ${viewport.width}`,
          ).toBeLessThanOrEqual(0);
          expect(
            geometry.instrumentNamesWrap,
            `${theme} ${viewport.width}`,
          ).toBe(true);
          expect(
            geometry.instrumentStatusesDescribed,
            `${theme} ${viewport.width}`,
          ).toBe(true);
        }
        await expect(
          page.getByTestId('market-instrument-workspace'),
        ).toBeVisible();
        const detail = page.getByTestId('market-selected-instrument');
        await expect(detail).toBeVisible();
        expect(
          geometry.detailWidth,
          `${theme} ${viewport.width}`,
        ).toBeGreaterThan(0);
        if (geometry.chartExists && viewport.width < 768) {
          expect(
            geometry.chartScrollMax,
            `${theme} ${viewport.width}`,
          ).toBeGreaterThan(0);
          expect(
            Math.abs(geometry.chartScrollMax - geometry.chartScrollLeft),
            `${theme} ${viewport.width}`,
          ).toBeLessThanOrEqual(2);
          expect(geometry.chartMask, `${theme} ${viewport.width}`).toContain(
            'linear-gradient',
          );
        }
      }

      if (geometry.listExists) {
        const list = page.getByTestId('market-instrument-list');
        await expect(list).toBeVisible();
        await expect(list.getByRole('button', { pressed: true })).toBeVisible();
        expect(
          geometry.listWidth,
          `${theme} ${viewport.width}`,
        ).toBeGreaterThan(0);
        if (viewport.width >= 768) {
          expect(
            geometry.detailX,
            `${theme} ${viewport.width}`,
          ).toBeGreaterThan(geometry.listX);
          if (viewport.width < 1024) {
            expect(
              geometry.listBottom,
              `${theme} ${viewport.width}`,
            ).toBeLessThanOrEqual(geometry.mobileNavigationTop);
          }
        } else {
          expect(
            geometry.listHorizontalOverflow,
            `${theme} ${viewport.width}`,
          ).toBeGreaterThan(0);
          expect(
            geometry.detailY,
            `${theme} ${viewport.width}`,
          ).toBeGreaterThan(geometry.listY);
          expect(
            geometry.detailY - geometry.listY,
            `${theme} ${viewport.width}`,
          ).toBeLessThan(260);
        }
      }
    }
  }
});

test('exemplar routes remain task-reordered and overflow safe on mobile themes', async ({
  page,
}) => {
  test.setTimeout(90_000);

  for (const theme of ['light', 'dark']) {
    for (const path of ['/overview', '/portfolio', '/risk', '/backtest']) {
      await page.setViewportSize({ width: 390, height: 844 });
      const backtestResultsResponse =
        path === '/backtest'
          ? page.waitForResponse(
              (response) =>
                response.request().method() === 'GET' &&
                response.url().endsWith('/api/backtest/results'),
            )
          : null;
      await page.goto(path);
      let hasSavedResults = false;
      if (backtestResultsResponse) {
        const response = await backtestResultsResponse;
        expect(response.ok()).toBe(true);
        const savedResults = (await response.json()) as unknown;
        hasSavedResults =
          Array.isArray(savedResults) && savedResults.length > 0;
      }
      await selectMobileTheme(page, theme as 'light' | 'dark');

      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(page.getByTestId('mobile-navigation-toggle')).toBeVisible();

      const geometry = await page.evaluate(() => {
        const content = document.querySelector(
          '.app-shell-content',
        ) as HTMLElement;
        return {
          contentOverflow: content.scrollWidth - content.clientWidth,
          documentOverflow:
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
        };
      });
      expect(geometry.documentOverflow, `${path} ${theme}`).toBeLessThanOrEqual(
        0,
      );
      if (path === '/overview') {
        const holdingsBox = await page
          .getByTestId('overview-holdings-section')
          .boundingBox();
        const decisionBox = await page
          .getByTestId('overview-strategy-recommendation')
          .boundingBox();
        const queue = page.getByTestId('overview-today-queue');
        expect(decisionBox?.y ?? 0).toBeLessThan(holdingsBox?.y ?? 0);
        if ((await queue.count()) > 0) {
          const queueBox = await queue.boundingBox();
          expect(queueBox?.y ?? 0).toBeGreaterThanOrEqual(
            (decisionBox?.y ?? 0) + (decisionBox?.height ?? 0),
          );
        }
        await expect(page.getByTestId('overview-data-details')).toHaveCount(0);
      }
      expect(geometry.contentOverflow, `${path} ${theme}`).toBeLessThanOrEqual(
        0,
      );

      if (path === '/backtest') {
        const tabs = page.getByTestId('backtest-mobile-workspace-tabs');
        const resultTab = tabs.getByRole('tab', {
          name: /Results and evidence|结果与证据/,
        });
        await expect(tabs).toBeVisible();
        await expect(tabs).toHaveAttribute(
          'data-workspace-view',
          hasSavedResults ? 'results' : 'setup',
        );
        await expect(resultTab).toHaveAttribute(
          'aria-selected',
          hasSavedResults ? 'true' : 'false',
        );
        const setupTab = tabs.getByRole('tab', {
          name: /New backtest|新建回测/,
        });
        await setupTab.click();
        await expect(page.locator('.app-backtest-context-strip')).toBeVisible();
        await resultTab.click();
        await expect(page.locator('.app-backtest-context-strip')).toBeHidden();
        await expect(resultTab).toHaveAttribute('aria-selected', 'true');
        await expect(page.getByTestId('backtest-result-panel')).toBeVisible();
        if (hasSavedResults) {
          const evidenceText = page.locator(
            '.app-backtest-evidence-strip:not(.app-backtest-context-strip) .app-metric-strip-item > .truncate',
          );
          await expect(evidenceText.first()).toBeVisible({ timeout: 15_000 });
          expect(await evidenceText.count()).toBeGreaterThan(0);
          expect(
            await evidenceText.evaluateAll((elements) =>
              elements.every((element) => {
                const style = getComputedStyle(element);
                return (
                  style.whiteSpace === 'normal' && style.overflow === 'visible'
                );
              }),
            ),
            theme,
          ).toBe(true);
        }
      }
    }
  }
});

test('core review routes keep audit drill-downs closed and mobile reading paths bounded', async ({
  page,
}) => {
  test.setTimeout(90_000);
  await page.setViewportSize({ width: 390, height: 844 });

  await page.goto('/decision');
  await expect(
    page.getByRole('heading', { name: /Decision platform|决策平台/ }),
  ).toBeVisible();
  await expect(
    page.getByTestId('decision-quality-disclosure'),
  ).not.toHaveAttribute('open', '');
  await expect(
    page.getByTestId('decision-automation-disclosure'),
  ).not.toHaveAttribute('open', '');
  const gateDisclosure = page.getByTestId('decision-gate-disclosure');
  const gateToggle = gateDisclosure.getByRole('button');
  const gateMatrix = page.getByTestId('gate-matrix-responsive-table');
  const gateExpanded = await gateToggle.getAttribute('aria-expanded');
  expect(['false', 'true']).toContain(gateExpanded);
  if (gateExpanded === 'false') {
    await expect(gateMatrix).toBeHidden();
    await gateToggle.click();
    await expect(gateToggle).toHaveAttribute('aria-expanded', 'true');
  }
  await expect(gateMatrix).toBeVisible();
  await expect(
    page.locator('[data-testid^="decision-candidate-card-"]'),
  ).toHaveCount(0);
  const idlePlanDisclosure = page.getByTestId(
    'decision-daily-trading-plan-disclosure',
  );
  if ((await idlePlanDisclosure.count()) > 0) {
    await expect(idlePlanDisclosure).not.toHaveAttribute('open', '');
    const idlePlanSummary = idlePlanDisclosure.locator('summary');
    await idlePlanSummary.press('Enter');
    await expect(idlePlanDisclosure).toHaveAttribute('open', '');
    await expect(
      idlePlanDisclosure.getByTestId('decision-daily-trading-plan'),
    ).toBeVisible();
    await idlePlanSummary.press('Enter');
    await expect(idlePlanDisclosure).not.toHaveAttribute('open', '');
  }

  await page.goto('/trading');
  await expect(
    page.getByRole('heading', { name: /^(Execution|执行)$/ }),
  ).toBeVisible();
  const killSwitch = page.getByTestId('kill-switch-panel');
  await expect(killSwitch).toBeVisible();
  await expect(killSwitch).toHaveAttribute(
    'data-kill-switch-state',
    'inactive',
  );
  await expect(killSwitch).not.toHaveAttribute('open', '');
  await expect(
    page.getByTestId('trading-broker-boundary-disclosure'),
  ).not.toHaveAttribute('open', '');
  await expect(
    page.getByTestId('trading-execution-audit-disclosure'),
  ).not.toHaveAttribute('open', '');
  await expect(
    page.getByTestId('trading-history-disclosure'),
  ).not.toHaveAttribute('open', '');

  await page.goto('/settings');
  await expect(
    page.getByRole('heading', { name: /Configuration register|配置登记/ }),
  ).toBeVisible();
  await expect(
    page.getByTestId('settings-persisted-configuration'),
  ).toBeVisible();
  const metadataDisclosure = page.getByTestId('settings-metadata-disclosure');
  await expect(metadataDisclosure).not.toHaveAttribute('open', '');
  await expect(metadataDisclosure).toBeVisible();
  const metadataSource = page.getByText('Saved register and watchlist', {
    exact: true,
  });
  await expect(metadataSource).toBeVisible();
  const metadataSourceGeometry = await metadataSource.evaluate((element) => ({
    horizontalOverflow: element.scrollWidth - element.clientWidth,
    verticalOverflow: element.scrollHeight - element.clientHeight,
    whiteSpace: getComputedStyle(element).whiteSpace,
  }));
  expect(metadataSourceGeometry.horizontalOverflow).toBeLessThanOrEqual(0);
  expect(metadataSourceGeometry.verticalOverflow).toBeLessThanOrEqual(0);
  expect(metadataSourceGeometry.whiteSpace).toBe('normal');
  await expect(metadataDisclosure).toBeVisible();
  for (const testId of [
    'settings-configuration-editor',
    'settings-data-source-disclosure',
    'settings-notifications-disclosure',
  ]) {
    await expect(page.getByTestId(testId)).not.toHaveAttribute('open', '');
  }
  await expect(
    page.getByRole('heading', { name: /Refresh quotes|刷新行情/ }),
  ).not.toBeVisible();
  const persistedSettingsBox = (await page
    .getByTestId('settings-persisted-configuration')
    .boundingBox())!;
  const notificationsBox = (await page
    .getByTestId('settings-notifications-disclosure')
    .boundingBox())!;
  const dataOperationsBox = (await page
    .getByTestId('settings-data-source-disclosure')
    .boundingBox())!;
  expect(dataOperationsBox.y).toBeGreaterThan(persistedSettingsBox.y);
  expect(notificationsBox.y).toBeGreaterThan(dataOperationsBox.y);

  await page.goto('/backtest');
  await expect(
    page.getByRole('heading', {
      name: /Strategy (replay|Backtest)|策略(回放|回测)/,
    }),
  ).toBeVisible();
  await expect(
    page.getByTestId('backtest-strategy-detail-disclosure'),
  ).not.toHaveAttribute('open', '');
  for (const testId of [
    'backtest-advanced-tools-disclosure',
    'backtest-research-governance-disclosure',
    'backtest-promotion-evidence-disclosure',
    'backtest-research-archive-disclosure',
  ]) {
    await expect(page.getByTestId(testId)).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  }

  for (const path of ['/decision', '/trading', '/settings', '/backtest']) {
    await page.goto(path);
    const content = page.locator('.app-shell-content');
    await expect(content, path).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('h1').first(), path).toBeVisible({
      timeout: 15_000,
    });
    const geometry = {
      contentOverflow: await content.evaluate(
        (element) => element.scrollWidth - element.clientWidth,
      ),
      documentOverflow: await page.evaluate(
        () =>
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      ),
    };
    expect(geometry.documentOverflow, path).toBeLessThanOrEqual(0);
    expect(geometry.contentOverflow, path).toBeLessThanOrEqual(0);
  }

  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto('/trading');
  const reviewQueueBox = (await page
    .getByTestId('trading-review-queue')
    .boundingBox())!;
  const safetyRailBox = (await page
    .getByTestId('trading-safety-rail')
    .boundingBox())!;
  expect(Math.abs(reviewQueueBox.x - safetyRailBox.x)).toBeLessThan(8);
  expect(Math.abs(reviewQueueBox.width - safetyRailBox.width)).toBeLessThan(8);
  expect(safetyRailBox.y).toBeGreaterThan(reviewQueueBox.y);
});

test('mobile trading review keeps one persisted order and its controlled actions in one bounded row', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/trading/orders**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 1,
          order_id: 'ORD-RESPONSIVE-AUDIT',
          timestamp: '2026-07-29T09:00:00+08:00',
          symbol: '600519',
          side: 'buy',
          order_type: 'limit',
          quantity: 100,
          price: 1720.25,
          intent_id: 'INT-RESPONSIVE-AUDIT',
          risk_decision_id: 'RISK-RESPONSIVE-AUDIT',
          execution_mode: 'manual',
          status: 'pending_confirm',
          payload_json:
            '{"intent_id":"INT-RESPONSIVE-AUDIT","risk_decision_id":"RISK-RESPONSIVE-AUDIT"}',
          note: null,
          created_at: '2026-07-29T09:00:00+08:00',
          updated_at: '2026-07-29T09:00:00+08:00',
        },
      ]),
    });
  });

  await page.goto('/trading');
  const row = page.getByTestId('trading-order-row-ORD-RESPONSIVE-AUDIT');
  await expect(row).toBeVisible();

  for (const theme of ['light', 'dark'] as const) {
    await selectMobileTheme(page, theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    await expect(
      page.getByRole('button', {
        name: /Confirm:.*600519|确认:.*600519/,
      }),
    ).toBeVisible();

    const geometry = await page.evaluate(() => {
      const content = document.querySelector(
        '.app-shell-content',
      ) as HTMLElement;
      const table = document.querySelector(
        '[data-testid="trading-review-queue"] table',
      ) as HTMLTableElement;
      const row = document.querySelector(
        '[data-testid="trading-order-row-ORD-RESPONSIVE-AUDIT"]',
      ) as HTMLTableRowElement;
      const bounds = row.getBoundingClientRect();
      return {
        contentOverflow: content.scrollWidth - content.clientWidth,
        documentOverflow:
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        undersizedTargets: Array.from(
          row.querySelectorAll<HTMLElement>('button,input'),
        )
          .map((target) => {
            const targetBounds = target.getBoundingClientRect();
            return {
              height: targetBounds.height,
              label:
                target.getAttribute('aria-label') ??
                target.textContent?.trim() ??
                target.tagName,
              width: targetBounds.width,
            };
          })
          .filter((target) => target.height < 44 || target.width < 44),
        tableOverflow: table.scrollWidth - table.clientWidth,
        rowLeft: bounds.left,
        rowRight: bounds.right,
      };
    });
    expect(geometry.documentOverflow, `${theme} document`).toBeLessThanOrEqual(
      0,
    );
    expect(geometry.contentOverflow, `${theme} content`).toBeLessThanOrEqual(0);
    expect(geometry.tableOverflow, `${theme} table`).toBeLessThanOrEqual(0);
    expect(geometry.undersizedTargets, `${theme} touch targets`).toEqual([]);
    expect(geometry.rowLeft, `${theme} row left`).toBeGreaterThanOrEqual(0);
    expect(geometry.rowRight, `${theme} row right`).toBeLessThanOrEqual(390);
  }
});

test('remaining phase-four routes stay overflow safe in Latte and Mocha', async ({
  page,
}) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 390, height: 844 });

  for (const theme of ['light', 'dark']) {
    for (const path of [
      '/activity',
      '/market',
      '/account-truth',
      '/trading',
      '/settings',
      '/backtest',
      '/ai-research',
    ]) {
      const backtestResultsResponse =
        path === '/backtest'
          ? page.waitForResponse(
              (response) =>
                response.request().method() === 'GET' &&
                response.url().endsWith('/api/backtest/results'),
            )
          : null;
      const activityEntriesResponse =
        path === '/activity'
          ? page.waitForResponse(
              (response) =>
                response.request().method() === 'GET' &&
                new URL(response.url()).pathname === '/api/ledger/entries',
            )
          : null;
      await page.goto(path);
      let hasSavedResults = false;
      let hasActivityEntries = false;
      let activityEntryCount = 0;
      if (backtestResultsResponse) {
        const response = await backtestResultsResponse;
        expect(response.ok()).toBe(true);
        const savedResults = (await response.json()) as unknown;
        hasSavedResults =
          Array.isArray(savedResults) && savedResults.length > 0;
      }
      if (activityEntriesResponse) {
        const response = await activityEntriesResponse;
        expect(response.ok()).toBe(true);
        const entries = (await response.json()) as unknown;
        hasActivityEntries = Array.isArray(entries) && entries.length > 0;
        activityEntryCount = Array.isArray(entries) ? entries.length : 0;
      }
      await selectMobileTheme(page, theme as 'light' | 'dark');

      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(page.locator('h1')).toHaveCount(1);

      const geometry = await page.evaluate(() => {
        const content = document.querySelector(
          '.app-shell-content',
        ) as HTMLElement;
        return {
          contentOverflow: content.scrollWidth - content.clientWidth,
          documentOverflow:
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
        };
      });
      expect(geometry.documentOverflow, `${path} ${theme}`).toBeLessThanOrEqual(
        0,
      );
      expect(geometry.contentOverflow, `${path} ${theme}`).toBeLessThanOrEqual(
        0,
      );

      if (path === '/ai-research') {
        await expect(
          page.getByTestId('ai-research-primary-canvas'),
        ).toBeVisible();
        await expect(page.getByTestId('ai-research-task-panel')).toBeVisible();
        const taskComposer = page.locator(
          'form[aria-labelledby="ai-research-composer-title"]',
        );
        await expect(taskComposer).toHaveCount(0);
        await page
          .getByRole('button', {
            name: /Draft research task|起草研究任务/,
          })
          .click();
        await expect(taskComposer).toBeVisible();
        const researchGeometry = await page.evaluate(() => {
          const panel = document.querySelector(
            '[data-testid="ai-research-task-panel"]',
          ) as HTMLElement;
          const form = panel.querySelector(
            'form[aria-labelledby="ai-research-composer-title"]',
          ) as HTMLFormElement;
          const reviewQueue = panel.querySelector(
            'section[aria-labelledby="ai-research-queue-title"]',
          ) as HTMLElement;
          const panelStyle = getComputedStyle(panel);
          const themeSurface = document.createElement('span');
          themeSurface.style.backgroundColor = 'var(--app-surface)';
          panel.append(themeSurface);
          const expectedBackground =
            getComputedStyle(themeSurface).backgroundColor;
          themeSurface.remove();
          return {
            formTop: form.getBoundingClientRect().top,
            panelBackground: panelStyle.backgroundColor,
            expectedBackground,
            expectedRadius: panelStyle
              .getPropertyValue('--app-radius-surface')
              .trim(),
            panelRadius: panelStyle.borderRadius,
            reviewQueueTop: reviewQueue.getBoundingClientRect().top,
          };
        });
        expect(researchGeometry.reviewQueueTop).toBeLessThan(
          researchGeometry.formTop,
        );
        expect(researchGeometry.panelBackground).toBe(
          researchGeometry.expectedBackground,
        );
        expect(researchGeometry.panelRadius).toBe(
          researchGeometry.expectedRadius,
        );
      }

      if (path === '/activity') {
        const historySurface = page.locator(
          '[data-activity-surface="audit-history"]',
        );
        const legacyEntrySurface = page.locator(
          '[data-activity-surface="priority-and-entry"]',
        );
        const entryTrigger = page
          .getByRole('button', { name: /New entry|新增流水/ })
          .first();
        await expect(historySurface).toBeVisible();
        await expect(legacyEntrySurface).toHaveCount(0);
        await expect(entryTrigger).toBeVisible();
        if (hasActivityEntries) {
          await expect(historySurface.locator('[role="region"]')).toBeVisible();
          await expect(page.getByTestId('activity-history-empty')).toHaveCount(
            0,
          );
        } else {
          await expect(
            page.getByTestId('activity-history-empty'),
          ).toBeVisible();
          await expect(historySurface.locator('[role="region"]')).toHaveCount(
            0,
          );
        }
        const activityGeometry = await page.evaluate(() => {
          const historyRegion = document.querySelector(
            '[data-activity-surface="audit-history"] [role="region"]',
          ) as HTMLElement | null;
          const categoryFilter = document.querySelector(
            '[aria-label="Ledger category filter"], [aria-label="流水分类筛选"]',
          ) as HTMLElement | null;
          const historyTable = historyRegion?.querySelector('table');
          const historyRows = historyTable?.querySelectorAll('tbody > tr');
          const showMore = document.querySelector(
            '[data-testid="activity-history-show-more"]',
          ) as HTMLElement | null;
          const entryButton = Array.from(
            document.querySelectorAll('button'),
          ).find((button) =>
            /^(New entry|新增流水)$/.test(button.textContent?.trim() ?? ''),
          );
          return {
            historyRegionHeight:
              historyRegion?.getBoundingClientRect().height ?? null,
            historyRegionHorizontalOverflow:
              historyRegion === null
                ? null
                : historyRegion.scrollWidth - historyRegion.clientWidth,
            historyRegionVerticalOverflow:
              historyRegion === null
                ? null
                : historyRegion.scrollHeight - historyRegion.clientHeight,
            historyRowCount: historyRows?.length ?? null,
            showMoreHeight: showMore?.getBoundingClientRect().height ?? null,
            categoryFilterHeight:
              categoryFilter?.getBoundingClientRect().height ?? null,
            categoryFilterLocalOverflow:
              categoryFilter === null
                ? null
                : categoryFilter.scrollWidth - categoryFilter.clientWidth,
            historyTableTop: historyTable?.getBoundingClientRect().top ?? null,
            triggerHeight: entryButton?.getBoundingClientRect().height ?? null,
            viewportHeight: window.innerHeight,
          };
        });
        if (hasActivityEntries) {
          expect(
            activityGeometry.historyRegionHorizontalOverflow ?? -1,
            theme,
          ).toBe(0);
          expect(
            activityGeometry.historyRegionVerticalOverflow ?? -1,
            theme,
          ).toBe(0);
          expect(activityGeometry.historyRowCount, theme).toBe(
            Math.min(activityEntryCount, 8),
          );
          if (activityEntryCount > 8) {
            expect(activityGeometry.showMoreHeight, theme).not.toBeNull();
            expect(
              activityGeometry.showMoreHeight ?? 0,
              theme,
            ).toBeGreaterThanOrEqual(44);
          } else {
            expect(activityGeometry.showMoreHeight, theme).toBeNull();
          }
          expect(activityGeometry.categoryFilterHeight, theme).not.toBeNull();
          expect(
            activityGeometry.categoryFilterHeight ?? Number.POSITIVE_INFINITY,
            theme,
          ).toBeLessThanOrEqual(48);
          expect(
            activityGeometry.categoryFilterLocalOverflow ?? -1,
            theme,
          ).toBeGreaterThanOrEqual(0);
          expect(activityGeometry.historyTableTop, theme).not.toBeNull();
          expect(
            activityGeometry.historyTableTop ?? Number.POSITIVE_INFINITY,
          ).toBeLessThan(activityGeometry.viewportHeight * 0.9);
        } else {
          expect(activityGeometry.historyRegionHeight, theme).toBeNull();
          expect(activityGeometry.categoryFilterHeight, theme).toBeNull();
          expect(activityGeometry.historyTableTop, theme).toBeNull();
        }
        expect(activityGeometry.triggerHeight, theme).not.toBeNull();
        expect(
          Math.round((activityGeometry.triggerHeight ?? 0) * 100) / 100,
          theme,
        ).toBeGreaterThanOrEqual(44);

        await entryTrigger.click();
        const entryDialog = page.getByRole('dialog', {
          name: /New entry|新增流水/,
        });
        await expect(entryDialog).toBeVisible();
        const drawerGeometry = await entryDialog.evaluate((dialog) => {
          const controls = Array.from(
            dialog.querySelectorAll(
              '[aria-label="Ledger entry tool selector"] button, [aria-label="流水录入工具选择"] button',
            ),
          ) as HTMLElement[];
          const bounds = dialog.getBoundingClientRect();
          return {
            bottom: bounds.bottom,
            left: bounds.left,
            minControlHeight: Math.min(
              ...controls.map(
                (control) => control.getBoundingClientRect().height,
              ),
            ),
            right: bounds.right,
            top: bounds.top,
            viewportHeight: window.innerHeight,
            viewportWidth: window.innerWidth,
          };
        });
        expect(drawerGeometry.left, theme).toBeGreaterThanOrEqual(0);
        expect(drawerGeometry.top, theme).toBeGreaterThanOrEqual(0);
        expect(drawerGeometry.right, theme).toBeLessThanOrEqual(
          drawerGeometry.viewportWidth,
        );
        expect(drawerGeometry.bottom, theme).toBeLessThanOrEqual(
          drawerGeometry.viewportHeight,
        );
        expect(drawerGeometry.minControlHeight, theme).toBeGreaterThanOrEqual(
          44,
        );
        await entryDialog
          .getByRole('button', {
            name: /Close entry tools|关闭流水录入/,
          })
          .click();
        await expect(entryDialog).toHaveCount(0);
      }

      if (path === '/backtest') {
        const resultTab = page
          .getByTestId('backtest-mobile-workspace-tabs')
          .getByRole('tab', {
            name: /Results and evidence|结果与证据/,
          });
        await expect(resultTab).toHaveAttribute(
          'aria-selected',
          hasSavedResults ? 'true' : 'false',
        );
        if (!hasSavedResults) {
          await resultTab.click();
        }
        await expect(resultTab).toHaveAttribute('aria-selected', 'true');
        const resultPanel = page.getByTestId('backtest-result-panel');
        await expect(resultPanel).toBeVisible();
        const reportWorkspace = resultPanel.locator(
          '[data-backtest-report-workspace="saved-evidence"]',
        );
        await expect
          .poll(
            () =>
              resultPanel.evaluate((element) => {
                const workspace = element.querySelector(
                  '[data-backtest-report-workspace="saved-evidence"]',
                );
                const visibleEmpty = Array.from(
                  element.querySelectorAll('[data-evidence-kind="empty"]'),
                ).some(
                  (state) =>
                    (state as HTMLElement).getBoundingClientRect().height > 0,
                );
                return Boolean(workspace) || visibleEmpty;
              }),
            { timeout: 15_000 },
          )
          .toBe(true);
        if ((await reportWorkspace.count()) > 0) {
          await expect(
            reportWorkspace.getByTestId('backtest-report-selector-disclosure'),
          ).not.toHaveAttribute('open', '');
          await expect(
            reportWorkspace.locator(
              '[data-workbench-primitive="metric-strip"]',
            ),
          ).toHaveCount(2, { timeout: 15_000 });
          for (const testId of [
            'backtest-validation-disclosure',
            'backtest-dataset-disclosure',
            'backtest-strategy-evidence-disclosure',
            'backtest-fills-disclosure',
          ]) {
            await expect(
              reportWorkspace.getByTestId(testId),
            ).not.toHaveAttribute('open', '');
          }
          const validationDisclosure = reportWorkspace.getByTestId(
            'backtest-validation-disclosure',
          );
          const validationSummary = validationDisclosure.locator('summary');
          await validationSummary.press('Enter');
          await expect(validationDisclosure).toHaveAttribute('open', '');
          await expect(
            validationDisclosure.getByText(
              /After-cost evidence|扣除成本后证据/,
              { exact: true },
            ),
          ).toBeVisible();
          await validationSummary.press('Enter');
          await expect(validationDisclosure).not.toHaveAttribute('open', '');
          const reportGeometry = await reportWorkspace.evaluate((element) => ({
            chartTop:
              element
                .querySelector('[data-testid="backtest-equity-chart-frame"]')
                ?.getBoundingClientRect().top ?? null,
            legacyPanels: element.querySelectorAll(
              '.app-panel,.app-panel-strong',
            ).length,
            oversizedRadii: element.querySelectorAll('.rounded-2xl').length,
            viewportHeight: window.innerHeight,
            width: element.getBoundingClientRect().width,
            workspaceTop: element.getBoundingClientRect().top,
          }));
          expect(reportGeometry.legacyPanels, theme).toBe(0);
          expect(reportGeometry.oversizedRadii, theme).toBe(0);
          expect(reportGeometry.width, theme).toBeLessThanOrEqual(390);
          if (reportGeometry.chartTop !== null) {
            expect(
              reportGeometry.chartTop - reportGeometry.workspaceTop,
              theme,
            ).toBeLessThanOrEqual(reportGeometry.viewportHeight * 0.75);
          }
        }

        const archiveDisclosure = page.getByTestId(
          'backtest-research-archive-disclosure',
        );
        await archiveDisclosure.click();
        await expect(archiveDisclosure).toHaveAttribute(
          'aria-expanded',
          'true',
        );

        await expect(
          page.locator('#backtest-research-archive').getByRole('region'),
        ).toBeVisible();
      }
    }
  }
});

test('brand motion keeps route and mobile drawer timing coherent', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/overview');

  const route = page.locator('.app-route-stage');
  await expect(route).toBeVisible();
  const routeMotion = await route.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      duration: style.animationDuration,
      easing: style.animationTimingFunction,
      name: style.animationName,
    };
  });
  expect(routeMotion).toEqual({
    duration: '0.1s',
    easing: 'cubic-bezier(0.16, 1, 0.3, 1)',
    name: 'app-route-enter',
  });
  const nestedRouteReveals = await route.evaluate((element) =>
    element.getAnimations({ subtree: true }).flatMap((animation) => {
      const effect = animation.effect;
      if (!(effect instanceof KeyframeEffect) || effect.target === element) {
        return [];
      }
      const name =
        animation instanceof CSSAnimation ? animation.animationName : '';
      return name === 'app-content-enter' || name === 'app-chart-enter'
        ? [name]
        : [];
    }),
  );
  expect(nestedRouteReveals).toEqual([]);

  await page.getByTestId('workspace-command-trigger').click();
  const commandBackdrop = page.locator('.app-command-backdrop');
  const commandPanel = page.locator('.app-command-panel');
  await expect(commandBackdrop).toHaveAttribute('data-motion-state', 'open');
  await expect(commandPanel).toBeVisible();
  const commandEnter = await commandPanel.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      duration: style.animationDuration,
      easing: style.animationTimingFunction,
      name: style.animationName,
    };
  });
  expect(commandEnter).toEqual({
    duration: '0.16s',
    easing: 'cubic-bezier(0.16, 1, 0.3, 1)',
    name: 'app-overlay-enter',
  });
  await page.getByRole('button', { name: /Close command menu/ }).click();
  await expect(commandBackdrop).toHaveAttribute('data-motion-state', 'closing');
  const commandExit = await commandPanel.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      duration: style.animationDuration,
      easing: style.animationTimingFunction,
      name: style.animationName,
    };
  });
  expect(commandExit).toEqual({
    duration: '0.12s',
    easing: 'cubic-bezier(0.4, 0, 1, 1)',
    name: 'app-overlay-exit',
  });
  await expect(commandBackdrop).toHaveCount(0);

  await page.goto('/');
  const publicEvidenceFrame = page.locator('.app-public-evidence-frame');
  await expect(publicEvidenceFrame).toBeVisible();
  const nestedPublicReveals = await publicEvidenceFrame.evaluate((element) =>
    element.getAnimations({ subtree: true }).flatMap((animation) => {
      const effect = animation.effect;
      if (!(effect instanceof KeyframeEffect) || effect.target === element) {
        return [];
      }
      return animation instanceof CSSAnimation ? [animation.animationName] : [];
    }),
  );
  expect(nestedPublicReveals).toEqual([]);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/overview');
  await page.getByTestId('mobile-navigation-toggle').click();

  const sidebar = page.locator('.app-shell-sidebar');
  await expect(sidebar).toHaveAttribute('data-mobile-open', 'true');
  const drawerMotion = await sidebar.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      delay: style.transitionDelay,
      duration: style.transitionDuration,
      easing: style.transitionTimingFunction,
      property: style.transitionProperty,
    };
  });
  expect(drawerMotion.property).toBe('transform, visibility');
  expect(drawerMotion.duration).toBe('0.16s, 0s');
  expect(drawerMotion.delay).toBe('0s, 0s');
  expect(drawerMotion.easing).toBe('cubic-bezier(0.16, 1, 0.3, 1), linear');

  await sidebar
    .getByRole('button', { name: 'Close navigation', exact: true })
    .click();
  await expect(sidebar).toHaveAttribute('data-mobile-open', 'false');
  await expect(sidebar).toHaveCSS('visibility', 'hidden');
  const drawerExit = await sidebar.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      delay: style.transitionDelay,
      duration: style.transitionDuration,
      easing: style.transitionTimingFunction,
      property: style.transitionProperty,
      visibility: style.visibility,
    };
  });
  expect(drawerExit).toEqual({
    delay: '0s, 0.16s',
    duration: '0.16s, 0s',
    easing: 'cubic-bezier(0.4, 0, 1, 1), linear',
    property: 'transform, visibility',
    visibility: 'hidden',
  });
});

test('overview performance range selection preserves financial identity and avoids unsupported analysis fetches', async ({
  page,
}) => {
  await installOverviewFixture(page);
  const requests: string[] = [];
  page.on('request', (request) => requests.push(request.url()));
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/overview');
  const performance = page.getByTestId('overview-performance-card');
  await expect(performance).toBeVisible();
  const total = page.getByTestId('overview-total-value');
  await expect(total).toContainText('100,500.00');
  const range = performance.getByRole('button', {
    name: 'Range: 6M',
    exact: true,
  });
  await expect(range).toBeVisible();
  await range.click();
  await expect
    .poll(() =>
      requests.some((url) =>
        url.includes('/api/portfolio/equity-curve/series?range=6m'),
      ),
    )
    .toBe(true);
  await expect(total).toContainText('100,500.00');
  expect(
    requests.some((url) => url.includes('/api/portfolio/explainability')),
  ).toBe(false);
  await expect(page.getByTestId('overview-data-details')).toHaveCount(0);
  await expect(page.getByTestId('overview-data-status')).toHaveCount(0);
});

test('reduced-motion preference removes branded and routine transition timing', async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/backtest');

  const tab = page
    .getByTestId('backtest-mobile-workspace-tabs')
    .getByRole('tab')
    .first();
  await expect(tab).toBeVisible();
  const transitionDuration = await tab.evaluate(
    (element) => getComputedStyle(element).transitionDuration,
  );
  expect(Number.parseFloat(transitionDuration)).toBeLessThanOrEqual(0.001);

  await page.goto('/overview');
  const route = page.locator('.app-route-stage');
  await expect(route).toBeVisible();
  const routeDuration = await route.evaluate(
    (element) => getComputedStyle(element).animationDuration,
  );
  expect(Number.parseFloat(routeDuration)).toBeLessThanOrEqual(0.001);

  await page.getByTestId('mobile-navigation-toggle').click();
  const sidebar = page.locator('.app-shell-sidebar');
  await expect(sidebar).toHaveAttribute('data-mobile-open', 'true');
  const sidebarDurations = await sidebar.evaluate((element) =>
    getComputedStyle(element)
      .transitionDuration.split(',')
      .map((duration) => Number.parseFloat(duration)),
  );
  expect(Math.max(...sidebarDurations)).toBeLessThanOrEqual(0.001);
});
