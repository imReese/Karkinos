import { expect, test } from '@playwright/test';
import {
  installOverviewFixture,
  overviewFixture,
  overviewTradingPlanFixture,
} from './overview-fixture';

for (const target of [
  { width: 1440, height: 1000, theme: 'light', locale: 'en' },
  { width: 1440, height: 1000, theme: 'dark', locale: 'zh' },
  { width: 390, height: 844, theme: 'light', locale: 'zh' },
  { width: 390, height: 844, theme: 'dark', locale: 'en' },
] as const) {
  test(`overview financial canvas ${target.width} ${target.theme} ${target.locale}`, async ({
    page,
  }, testInfo) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.addInitScript(({ locale, theme }) => {
      localStorage.setItem('karkinos.locale', locale);
      localStorage.setItem('karkinos.theme', theme);
    }, target);
    await installOverviewFixture(page);
    await page.setViewportSize(target);
    await page.goto('/overview');
    await expect(page.getByTestId('overview-total-value')).toContainText(
      '100,500.00',
    );
    await expect(page.getByTestId('overview-cumulative-pnl')).toContainText(
      '5,500.00',
    );
    await expect(page.getByTestId('overview-session-pnl')).toContainText(
      '-¥450.00',
    );
    await expect(page.getByTestId('overview-data-status')).toHaveCount(0);
    await expect(page.getByTestId('overview-data-trust')).toHaveCount(0);
    await expect(page.getByTestId('overview-today-queue')).toHaveCount(0);
    await expect(
      page.getByTestId('equity-chart-frame').locator('.recharts-line-curve'),
    ).toBeVisible();
    expect(
      await page.evaluate(
        () =>
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      ),
    ).toBe(0);
    await page.screenshot({
      path: testInfo.outputPath('01-overview.png'),
      animations: 'disabled',
    });
    const holdings = page.getByTestId('overview-holdings-section');
    await holdings.scrollIntoViewIfNeeded();
    await expect(holdings).toContainText(
      target.locale === 'zh' ? '当日盈亏' : 'Day’s P&L',
    );
    for (const value of ['60,000.00', '18,000.00', '-¥400.00', '-¥50.00']) {
      await expect(holdings).toContainText(value);
    }
    await expect(holdings).not.toContainText(
      target.locale === 'zh' ? '已公布净值' : 'Published NAV',
    );
    await page.screenshot({
      path: testInfo.outputPath('02-holdings.png'),
      animations: 'disabled',
    });
    expect(errors).toEqual([]);
  });
}

test('overview surfaces only manually reviewable strategy actions', async ({
  page,
}, testInfo) => {
  await installOverviewFixture(page);
  const account = overviewFixture();
  const day = overviewTradingPlanFixture.plan_date;
  await page.clock.setFixedTime(new Date(`${day}T09:37:00+08:00`));
  await page.route(
    /\/api\/portfolio\/state(?:\?include_plan=true)?$/,
    (route) =>
      route.fulfill({
        json: {
          ...account,
          overview: {
            ...account.overview,
            market_session: {
              ...account.overview.market_session,
              status: 'open',
              market_date: day,
              latest_completed_trade_date: '2026-09-10',
              expected_quote_date: day,
            },
          },
        },
      }),
  );
  await page.unroute('**/api/decision/trading-plan');
  await page.route('**/api/decision/trading-plan', (route) =>
    route.fulfill({
      json: {
        ...overviewTradingPlanFixture,
        generated_at: `${day}T09:36:45+08:00`,
        review_expires_at: `${day}T09:38:45+08:00`,
        source_decision: 'review_required',
        conclusion_status: 'manual_confirmation_ready',
        primary_target: 'manual_review',
        candidate_pool_count: 2,
        manual_ready_count: 2,
        order_intent_count: 2,
        account_action_recommendation: {
          ...overviewTradingPlanFixture.account_action_recommendation,
          status: 'manual_review_required',
          reason_codes: ['strategy_action_ready'],
          promoted_scan: {
            ...overviewTradingPlanFixture.account_action_recommendation
              .promoted_scan,
            status: 'signals',
            selected_signal_count: 2,
          },
          actions: [
            {
              action_id: 'fixture-action',
              symbol: 'fixture-stock',
              display_name: '示例制造',
              asset_class: 'stock',
              side: 'buy',
              target_weight: 0.7,
              estimated_quantity: 100,
              estimated_price: 102.5,
              estimated_gross_amount: 10250,
              submission_status: 'manual_confirmation_required',
            },
            {
              action_id: 'fixture-exit',
              symbol: 'fixture-fund',
              display_name: '示例基金',
              asset_class: 'fund',
              side: 'sell',
              target_weight: 0,
              estimated_quantity: 1500,
              estimated_price: 1.26,
              estimated_gross_amount: 1890,
              submission_status: 'manual_confirmation_required',
            },
          ],
        },
      },
    }),
  );
  await page.addInitScript(() => {
    localStorage.setItem('karkinos.locale', 'zh');
    localStorage.setItem('karkinos.theme', 'dark');
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/overview');

  const recommendation = page.getByTestId('overview-strategy-recommendation');
  await expect(recommendation).toContainText('待人工复核');
  await expect(recommendation).toContainText('买入');
  await expect(recommendation).toContainText('示例制造');
  const buy = recommendation.getByTestId(
    'overview-recommendation-item-fixture-stock',
  );
  const sell = recommendation.getByTestId(
    'overview-recommendation-item-fixture-fund',
  );
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(buy.getByTestId('recommendation-amount')).toBeVisible();
    await expect(buy.getByTestId('recommendation-amount')).toContainText(
      '¥10,250.00',
    );
    await expect(sell.getByTestId('recommendation-amount')).toContainText(
      '¥1,890.00',
    );
    await expect(sell.locator('summary')).toContainText('卖出');
    await expect(sell.locator('summary')).toContainText('1,500 份');
    await expect(
      buy.getByTestId('overview-recommendation-detail'),
    ).toBeHidden();
    expect(
      await recommendation.evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
    await recommendation.screenshot({
      path: testInfo.outputPath(`sized-${width}.png`),
      animations: 'disabled',
    });
  }
  await buy.locator('summary').press('Enter');
  await expect(buy.getByTestId('overview-recommendation-detail')).toBeVisible();
  await expect(sell.getByTestId('overview-recommendation-detail')).toBeHidden();
  await expect(recommendation).toContainText('59.7%');
  await expect(recommendation).toContainText('70.0%');
  await expect(recommendation).toContainText('预计数量');
  await expect(recommendation).toContainText('100 股');
  await expect(
    recommendation.getByRole('link', { name: '复核交易队列' }),
  ).toHaveAttribute('href', '/trading');
});

test('opening daily diagnostics keeps the overview summary in place', async ({
  page,
}, testInfo) => {
  await installOverviewFixture(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.route('**/api/operations/daily-diagnostics', (route) =>
    route.fulfill({
      json: {
        as_of: '2026-12-14T08:37:00Z',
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
        research: {
          status: 'failed',
          reason: 'deepseek_off_peak_runway_insufficient',
          attempts: 12,
          run_date: '2026-12-14',
        },
        daily_bars: {
          status: 'ready',
          trade_date: '2026-12-14',
          row_count: 5020,
          provider: 'fixture',
        },
        history: {
          status: 'blocked',
          trade_date: '2026-12-14',
          uncovered: 120,
          session_status: {
            primary: 'access_denied',
            verification: 'ready',
            unresolved_count: 0,
            last_recovery: { resolved: 3, as_of: '2026-12-14T17:51:42+08:00' },
          },
        },
        budget: {
          groups: { example: { used: 100, limit: 100, remaining: 0 } },
        },
        account: { status: 'ready', as_of: '2026-12-14T00:45:00Z' },
        runtime: { status: 'ready' },
      },
    }),
  );
  await page.addInitScript(() => {
    localStorage.setItem('karkinos.locale', 'zh');
    localStorage.setItem('karkinos.theme', 'dark');
  });
  const trigger = page.getByRole('button', { name: '每日运行诊断' });
  const drawer = page.getByRole('dialog', { name: '每日运行诊断' });
  const summary = page.getByTestId('overview-summary');
  for (const viewport of [
    { width: 2513, height: 1029 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/overview');
    await expect(summary).toBeVisible();
    const before = await summary.boundingBox();
    await trigger.click();
    await expect(drawer.getByText('冻结行情后选集发生变化')).toBeVisible();
    await expect(drawer.getByText(/12\/15.*09:35.*09:45/)).toBeVisible();
    await expect(drawer.getByText(/待核实 0 只.*最近补证 3 只/)).toBeVisible();
    await expect(drawer.getByText('BaoStock · 访问受限')).toBeVisible();
    await expect(drawer.getByText('全市场研究历史')).toBeVisible();
    expect(await summary.boundingBox()).toEqual(before);
    const rect = (await drawer.boundingBox())!;
    expect(rect.width).toBeLessThanOrEqual(Math.min(560, viewport.width));
    expect(Math.round(rect.x + rect.width)).toBe(viewport.width);
    expect(await drawer.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(
      0,
    );
    await drawer.screenshot({
      path: testInfo.outputPath(`diagnostics-${viewport.width}.png`),
      animations: 'disabled',
    });
    await page.keyboard.press('Escape');
    await expect(drawer).toBeHidden();
    await expect(trigger).toBeFocused();
    expect(await summary.boundingBox()).toEqual(before);
  }
});
