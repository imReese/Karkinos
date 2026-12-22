import {
  OverviewEquityCurve,
  EquityCurveSkeleton,
  ReturnCalendarCard,
} from '../overview-feature-boundary';
import type { useOverviewPageController } from '../model/use-overview-page-controller';
import { getEquityCurveErrorDetail } from '../model/overview-page-model';
import { OverviewAllocationRiskSection } from './overview-allocation-risk-section';
import { OverviewHoldingsSection } from './overview-holdings-section';
import {
  HoldingsPlaceholder,
  RecommendationPlaceholder,
} from './overview-loading-workspace';
import { OverviewStatusCard } from './overview-status-card';
import { OverviewStrategyRecommendation } from './overview-strategy-recommendation';
import { OverviewSummary } from './overview-summary';
import { OverviewTodayDigest } from './overview-today-digest';
import { DashboardTodayQueue } from './overview-today-queue';

export function OverviewWorkspace({
  controller,
}: {
  controller: ReturnType<typeof useOverviewPageController>;
}) {
  const {
    copy,
    account,
    earlyTicket,
    equityCurve,
    equityCurveRange,
    setEquityCurveRange,
    analysisView,
    setAnalysisView,
    explainability,
    marketCalendar,
  } = controller;
  const state = account.data;
  const loading = !state && account.isLoading;
  const allocation = state?.snapshot.allocation ?? [];
  const assetClassBySymbol = Object.fromEntries(
    allocation.map((item) => [item.symbol, item.asset_class]),
  );
  const weightBySymbol = Object.fromEntries(
    allocation.map((item) => [item.symbol, item.weight]),
  );
  const showAttention =
    state &&
    (state.overview.attention_status !== 'available' ||
      state.overview.user_attention.length > 0);
  const hasPerformanceDrivers = Boolean(
    state?.summary.today_contributors?.length,
  );

  const performance =
    !state || (equityCurve.isLoading && !equityCurve.data) ? (
      <EquityCurveSkeleton />
    ) : equityCurve.isError && !equityCurve.data ? (
      <OverviewStatusCard
        tone="danger"
        title={copy.states.error}
        detail={getEquityCurveErrorDetail(equityCurve.error, copy)}
        actionLabel={copy.states.retry}
        onAction={() => void equityCurve.refetch()}
      />
    ) : (
      <div className="flex flex-1 min-w-0 min-h-0 flex-col">
        {equityCurve.isError ? (
          <p
            role="status"
            data-testid="equity-curve-refresh-warning"
            className="app-type-compact mb-3 shrink-0 text-[var(--app-warning-text)]"
          >
            {copy.overview.curveRefreshError}
          </p>
        ) : null}
        <OverviewEquityCurve
          compact
          points={equityCurve.data ?? []}
          range={equityCurveRange}
          onRangeChange={setEquityCurveRange}
        />
      </div>
    );

  const calendar =
    !state || (explainability.isLoading && !explainability.data) ? (
      <div className="py-8 text-center text-sm text-[var(--app-text-secondary)]">
        {copy.states.loading}
      </div>
    ) : explainability.isError && !explainability.data ? (
      <OverviewStatusCard
        tone="danger"
        title={copy.states.error}
        detail={copy.explainability.empty}
        actionLabel={copy.states.retry}
        onAction={() => void explainability.refetch()}
      />
    ) : (
      <ReturnCalendarCard
        timeline={explainability.data?.timeline ?? []}
        positions={state.snapshot.positions}
        marketCalendar={marketCalendar?.data}
        compact
      />
    );

  return (
    <div
      className="min-w-0 space-y-[var(--app-section-gap)]"
      data-testid="overview-financial-canvas"
    >
      {state || loading ? <OverviewSummary summary={state?.summary} /> : null}

      <section
        className="min-w-0 border-b border-[var(--app-divider)] pb-6"
        data-testid="overview-performance-card"
      >
        <div className="grid min-w-0 items-start [reading-flow:grid-rows] xl:items-stretch gap-[var(--app-section-gap)] xl:grid-cols-[minmax(0,1.85fr)_minmax(320px,1fr)]">
          {!state && !loading ? (
            <div className="order-first min-w-0">
              <OverviewStatusCard
                tone="danger"
                title={copy.states.error}
                detail={copy.overview.error}
                actionLabel={copy.states.retry}
                onAction={() => void account.refetch()}
              />
            </div>
          ) : (
            <div className="flex h-full min-w-0 min-h-0 flex-col">
              <div
                role="tablist"
                aria-label={copy.overview.dashboard.equityPanel}
                className="mb-4 flex max-w-full shrink-0 overflow-x-auto border-b border-[var(--app-divider)]"
                data-testid="overview-analysis-view-tabs"
              >
                <button
                  id="overview-analysis-tab-curve"
                  type="button"
                  role="tab"
                  disabled={!state}
                  aria-selected={analysisView === 'curve'}
                  aria-controls="overview-analysis-panel-curve"
                  onClick={() => setAnalysisView('curve')}
                  className={`app-type-subsection-title flex h-9 shrink-0 items-center border-b-2 px-3 transition-colors ${
                    analysisView === 'curve'
                      ? 'border-[var(--app-accent)] text-[var(--app-accent)]'
                      : 'border-transparent text-[var(--app-text-secondary)] hover:text-[var(--app-text)]'
                  }`}
                >
                  {copy.overview.dashboard.equityCurve}
                </button>
                <button
                  id="overview-analysis-tab-calendar"
                  type="button"
                  role="tab"
                  disabled={!state}
                  aria-selected={analysisView === 'calendar'}
                  aria-controls="overview-analysis-panel-calendar"
                  onClick={() => setAnalysisView('calendar')}
                  className={`app-type-subsection-title flex h-9 shrink-0 items-center border-b-2 px-3 transition-colors ${
                    analysisView === 'calendar'
                      ? 'border-[var(--app-accent)] text-[var(--app-accent)]'
                      : 'border-transparent text-[var(--app-text-secondary)] hover:text-[var(--app-text)]'
                  }`}
                >
                  {copy.explainability.returnCalendar}
                </button>
              </div>

              {analysisView === 'curve' ? (
                <p
                  className="app-type-micro mb-2 shrink-0 text-[var(--app-text-tertiary)]"
                  data-testid="overview-value-curve-basis"
                >
                  {copy.overview.dashboard.valueCurveBasis}
                </p>
              ) : null}

              <div className="flex flex-1 min-w-0 min-h-0 flex-col">
                {analysisView === 'curve' ? (
                  <div
                    id="overview-analysis-panel-curve"
                    role="tabpanel"
                    aria-labelledby="overview-analysis-tab-curve"
                    className="flex flex-1 min-w-0 min-h-0 flex-col"
                  >
                    {performance}
                  </div>
                ) : (
                  <div
                    id="overview-analysis-panel-calendar"
                    role="tabpanel"
                    aria-labelledby="overview-analysis-tab-calendar"
                    className="flex flex-1 min-w-0 min-h-0 flex-col"
                  >
                    {calendar}
                  </div>
                )}
              </div>
            </div>
          )}

          {state || earlyTicket ? (
            <OverviewStrategyRecommendation
              marketClosed={controller.marketClosed}
              nextTradingDate={state?.overview.market_session.next_trading_date}
              planQuery={state ? controller.tradingPlan : undefined}
              researchPreviewQuery={controller.researchPreview}
              onResearchPreviewToggle={controller.setResearchPreviewOpen}
              marketDate={
                state
                  ? state.overview.market_session.market_date
                  : (earlyTicket?.day ?? null)
              }
              publicationQuery={controller.publication}
              positions={state?.snapshot.positions ?? []}
              currentWeightBySymbol={weightBySymbol}
              className="h-full"
            />
          ) : loading ? (
            <RecommendationPlaceholder />
          ) : null}
        </div>
      </section>

      {state ? (
        <>
          <OverviewHoldingsSection
            positions={state.snapshot.positions}
            assetClassBySymbol={assetClassBySymbol}
            weightBySymbol={weightBySymbol}
            className="border-b border-[var(--app-divider)] pb-6"
          />

          {hasPerformanceDrivers ? (
            <section
              className="min-w-0 border-b border-[var(--app-divider)] py-4"
              data-testid="overview-session-impact"
            >
              <OverviewTodayDigest state={state} />
            </section>
          ) : null}

          <OverviewAllocationRiskSection state={state} />

          {showAttention ? (
            <section
              className="min-w-0 border-b border-[var(--app-divider)] py-4"
              data-testid="overview-research-actions"
            >
              <DashboardTodayQueue
                overview={state.overview}
                className="border-b-0 py-0"
              />
            </section>
          ) : null}
        </>
      ) : loading ? (
        <HoldingsPlaceholder />
      ) : null}
    </div>
  );
}
