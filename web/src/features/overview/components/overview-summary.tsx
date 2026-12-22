import { formatCurrency, formatPercent } from '../../../shared/format';
import { useCopy } from '../../../shared/i18n/context';
import { usePreferences } from '../../../shared/preferences/context';
import { MetricStrip } from '../../../shared/ui/workbench';
import type { AccountOverview } from '../overview-feature-boundary';
import { overviewPresentation, pnlTone } from '../model/overview-presentation';

function financialValue(
  value: number | null | undefined,
  unavailableLabel: string,
) {
  return value == null ? unavailableLabel : formatCurrency(value);
}

function renderHeroFinancialValue(
  value: number | null | undefined,
  unavailableLabel: string,
) {
  const formatted = financialValue(value, unavailableLabel);
  if (formatted.startsWith('¥')) {
    return (
      <>
        <span className="mr-0.5 inline-block select-none text-[length:var(--app-font-size-page-title-mobile)] font-normal text-[var(--app-text-secondary)]">
          ¥
        </span>
        {formatted.slice(1)}
      </>
    );
  }
  return formatted;
}

function supportMetricTone(value: number | null | undefined) {
  if (value == null || value === 0) return 'neutral' as const;
  return value > 0 ? ('pnl-positive' as const) : ('pnl-negative' as const);
}

export function OverviewSummary({ summary }: { summary?: AccountOverview }) {
  const copy = useCopy();
  const { locale } = usePreferences();
  const labels = overviewPresentation[locale];
  const showIndicativeTotal =
    summary &&
    summary.total_equity == null &&
    summary.indicative_total_equity != null;

  const pendingAmount = (
    <span
      aria-hidden="true"
      className="overview-loading-block h-[1lh] w-20 max-w-full"
    />
  );
  const headlineMetrics = [
    {
      key: 'latest',
      label: labels.latestPnl,
      value: financialValue(summary?.today_pnl, labels.pendingValuation),
      isPending: summary && summary.today_pnl == null,
      returnValue: null,
      tone:
        summary?.today_pnl == null
          ? 'text-[var(--app-text)]'
          : pnlTone(summary.today_pnl),
      testId: 'overview-session-pnl',
    },
    {
      key: 'cumulative',
      label: copy.overview.cards.cumulativePnl,
      value: financialValue(summary?.cumulative_pnl, labels.pendingValuation),
      isPending: false,
      returnValue:
        summary?.cumulative_return == null
          ? null
          : formatPercent(summary.cumulative_return),
      tone:
        summary?.cumulative_pnl == null
          ? 'text-[var(--app-text)]'
          : pnlTone(summary.cumulative_pnl),
      testId: 'overview-cumulative-pnl',
    },
  ];

  const supportMetrics = [
    {
      key: 'cash',
      label: copy.overview.cards.availableCash,
      value: financialValue(summary?.available_cash, labels.pendingValuation),
      tone: 'neutral' as const,
    },
    {
      key: 'deposits',
      label: copy.overview.cards.netDeposits,
      value: financialValue(summary?.total_deposits, labels.pendingValuation),
      tone: 'neutral' as const,
    },
    {
      key: 'realized',
      label: copy.overview.breakdown.realizedPnl,
      value: financialValue(summary?.realized_pnl, labels.pendingValuation),
      tone: supportMetricTone(summary?.realized_pnl),
    },
    {
      key: 'unrealized',
      label: copy.overview.cards.unrealizedPnl,
      value: financialValue(summary?.unrealized_pnl, labels.pendingValuation),
      tone: supportMetricTone(summary?.unrealized_pnl),
    },
  ];

  return (
    <section
      data-testid={summary ? 'overview-summary' : 'overview-loading-workspace'}
      aria-busy={!summary}
      aria-label={copy.overview.cards.totalAssets}
      className="overview-hero min-w-0"
    >
      <div className="flex flex-col gap-4">
        <div className="grid min-w-0 gap-4 md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] md:items-center md:gap-8">
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[var(--app-text-secondary)]">
              <span className="app-type-compact font-medium">
                {copy.overview.cards.totalAssets}
              </span>
              {!summary && (
                <span className="app-type-micro text-[var(--app-text-tertiary)]">
                  {copy.overview.loading}
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
              <span
                data-testid={summary ? 'overview-total-value' : undefined}
                className="app-type-overview-hero min-w-0 [overflow-wrap:anywhere] tabular-nums text-[var(--app-text)] font-bold tracking-tight"
              >
                {summary ? (
                  renderHeroFinancialValue(
                    showIndicativeTotal
                      ? summary.indicative_total_equity
                      : summary.total_equity,
                    labels.pendingValuation,
                  )
                ) : (
                  <span
                    className="overview-loading-block h-[1lh] w-56 max-w-full"
                    aria-hidden="true"
                  />
                )}
              </span>
              {showIndicativeTotal ? (
                <span
                  data-testid="overview-total-value-note"
                  className="app-type-micro text-[var(--app-warning-text)]"
                >
                  {summary.indicative_fund_nav_date
                    ? `${labels.indicativeValue} · ${labels.fundNavAsOf} ${summary.indicative_fund_nav_date}`
                    : `${labels.indicativeValue} · ${labels.referenceQuotePending}`}
                </span>
              ) : null}
            </div>
          </div>
          <dl className="grid min-w-0 grid-cols-2 gap-4 md:gap-6">
            {headlineMetrics.map((metric) => (
              <div
                key={metric.key}
                data-testid={summary ? metric.testId : undefined}
                className="min-w-0 space-y-1"
              >
                <dt className="app-type-compact text-[var(--app-text-secondary)]">
                  {metric.label}
                </dt>
                <dd className="flex min-w-0 flex-wrap items-baseline gap-x-2 tabular-nums [overflow-wrap:anywhere]">
                  <span
                    className={
                      metric.isPending
                        ? 'app-type-compact font-semibold text-[var(--app-warning-text)]'
                        : 'app-type-metric ' + metric.tone
                    }
                  >
                    {summary ? metric.value : pendingAmount}
                  </span>
                  {metric.key === 'latest' && !summary && (
                    <span
                      aria-hidden="true"
                      className="overview-loading-block app-type-compact h-[1lh] w-18 max-w-full scale-y-75"
                    />
                  )}
                  {metric.key === 'latest' && summary?.latest_session_date && (
                    <time
                      className="app-type-compact text-[var(--app-text-tertiary)]"
                      dateTime={summary.latest_session_date}
                    >
                      {summary.latest_session_date}
                    </time>
                  )}
                  {metric.returnValue && (
                    <span className="app-type-compact text-[var(--app-text-tertiary)]">
                      {metric.returnValue}
                    </span>
                  )}
                </dd>
              </div>
            ))}
          </dl>
        </div>

        <MetricStrip
          ariaLabel={copy.overview.cards.supportingMetrics}
          className="overview-hero-support"
          items={supportMetrics.map((metric) => ({
            id: metric.key,
            label: metric.label,
            value: summary ? metric.value : pendingAmount,
            tone: metric.tone,
          }))}
        />
      </div>
    </section>
  );
}
