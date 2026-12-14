import { ArrowUpRight, ChevronDown } from 'lucide-react';
import { type ReactNode, useEffect, useMemo, useState } from 'react';

import { useCopy } from '../../../shared/i18n/context';
import { usePreferences } from '../../../shared/preferences/context';
import { formatStrategyDisplayName } from '../../../shared/strategy-display';
import {
  EvidenceState,
  MetricStrip,
  type MetricTone,
} from '../../../shared/ui/workbench';
import {
  formatAmount,
  formatPercent,
  formatTimestamp,
} from '../../../shared/format';
import { StrategyHypothesisPanel } from '../backtest-feature-boundary';
import { BacktestInstruments } from './backtest-instruments';
import { DatasetSnapshotPanel } from './dataset-snapshot-panel';
import { EquityDrawdownChart } from './equity-drawdown-chart';
import { FillsTable } from './fills-table';
import { MetricsGrid } from './metrics-grid';
import { CashDividendAccountingPanel } from './cash-dividend-accounting-panel';
import { BacktestCostEvidencePanel } from './backtest-cost-evidence-panel';
import { ResearchObservationsPanel } from './research-observations-panel';
import { StrategyMetadataSnapshotPanel } from './strategy-metadata-snapshot-panel';
import { ValidationEvidencePanel } from './validation-evidence-panel';
import {
  useBacktestResultQuery,
  useBacktestResultsQuery,
  type BacktestSummary,
} from '../api';

function ResultSelector({
  results,
  selectedId,
  onSelect,
}: {
  results: BacktestSummary[];
  selectedId: number | null;
  onSelect: (value: number) => void;
}) {
  const copy = useCopy();
  const labels = copy.backtest.selection;
  const pageLabels = copy.backtest.page;
  const metricLabels = copy.backtest.metrics;
  const [focusedId, setFocusedId] = useState<number | null>(null);
  const tabStopId = results.some((result) => result.id === focusedId)
    ? focusedId
    : (selectedId ?? results[0]?.id);

  return (
    <section className="min-w-0" data-testid="backtest-run-registry">
      <div className="flex min-w-0 items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="app-kicker">{labels.kicker}</div>
          <h2 className="app-type-section-title mt-1.5 text-[var(--app-text)]">
            {labels.title}
          </h2>
          <p className="app-muted mt-1.5 max-w-3xl text-xs leading-5">
            {labels.detail}
          </p>
        </div>
        <span className="shrink-0 font-mono text-xs tabular-nums text-[var(--app-text-tertiary)]">
          {results.length}
        </span>
      </div>

      <div
        className="mt-3 min-w-0 max-h-[360px] max-w-full overflow-auto overscroll-contain rounded-[var(--app-radius-control)] border border-[var(--app-divider)] bg-[var(--app-surface-raised)]"
        data-testid="backtest-run-registry-scroll"
      >
        <div
          aria-label={labels.ariaLabel}
          aria-orientation="vertical"
          className="min-w-0"
          onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget)) {
              setFocusedId(null);
            }
          }}
          role="listbox"
        >
          <div
            aria-hidden="true"
            className="sticky top-0 z-10 hidden h-8 grid-cols-[60px_minmax(120px,1fr)_90px_74px_90px_132px] xl:grid items-center gap-3 border-b border-[var(--app-divider)] bg-[var(--app-surface)] px-3 text-[length:var(--app-font-size-micro)] font-semibold text-[var(--app-text-secondary)] shadow-sm"
          >
            <span>{labels.run}</span>
            <span>{pageLabels.strategy}</span>
            <span className="text-right">{metricLabels.totalReturn}</span>
            <span className="text-right">{metricLabels.sharpe}</span>
            <span className="text-right">{metricLabels.maxDrawdown}</span>
            <span className="text-right">{labels.created}</span>
          </div>
          <div className="divide-y divide-[var(--app-divider)]">
            {results.map((result, index) => {
              const selected = result.id === selectedId;
              const strategyName = formatStrategyDisplayName(
                { name: result.strategy },
                pageLabels.strategyNames,
              );
              const returnClass =
                result.total_return > 0
                  ? 'text-[var(--app-pnl-positive)]'
                  : result.total_return < 0
                    ? 'text-[var(--app-pnl-negative)]'
                    : 'text-[var(--app-text)]';
              return (
                <button
                  aria-selected={selected}
                  className={`grid min-h-10 w-full grid-cols-3 items-center gap-1.5 px-2 py-2 xl:grid-cols-[60px_minmax(120px,1fr)_90px_74px_90px_132px] xl:gap-3 xl:px-3 xl:py-0 text-left text-xs tabular-nums transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] ${
                    selected
                      ? 'bg-[var(--app-accent-bg)] font-medium text-[var(--app-text)]'
                      : 'hover:bg-[color-mix(in_srgb,var(--app-surface-overlay)_50%,transparent)]'
                  }`}
                  data-result-id={result.id}
                  data-testid="backtest-run-registry-row"
                  key={result.id}
                  onClick={() => onSelect(result.id)}
                  onFocus={() => setFocusedId(result.id)}
                  onKeyDown={(event) => {
                    const targetIndex =
                      event.key === 'ArrowDown'
                        ? Math.min(index + 1, results.length - 1)
                        : event.key === 'ArrowUp'
                          ? Math.max(index - 1, 0)
                          : event.key === 'Home'
                            ? 0
                            : event.key === 'End'
                              ? results.length - 1
                              : null;
                    if (targetIndex === null) return;
                    event.preventDefault();
                    event.currentTarget.parentElement
                      ?.querySelectorAll<HTMLButtonElement>('[role="option"]')
                      [targetIndex]?.focus();
                  }}
                  role="option"
                  tabIndex={result.id === tabStopId ? 0 : -1}
                  type="button"
                >
                  <span className="font-mono font-semibold text-[var(--app-text)]">
                    #{result.id}
                  </span>
                  <span
                    className="col-span-2 truncate text-right font-semibold text-[var(--app-text)] xl:col-span-1 xl:text-left"
                    title={result.strategy}
                  >
                    {strategyName}
                    {strategyName !== result.strategy ? (
                      <span className="sr-only"> ({result.strategy})</span>
                    ) : null}
                  </span>
                  <span className={`text-right font-semibold ${returnClass}`}>
                    <span className="block text-[var(--app-text-secondary)] font-normal xl:hidden">
                      {metricLabels.totalReturn}
                    </span>
                    {formatPercent(result.total_return)}
                  </span>
                  <span className="text-right text-[var(--app-text)]">
                    <span className="block text-[var(--app-text-secondary)] font-normal xl:hidden">
                      {metricLabels.sharpe}
                    </span>
                    {formatAmount(result.sharpe)}
                  </span>
                  <span className="text-right text-[var(--app-pnl-negative)]">
                    <span className="block text-[var(--app-text-secondary)] font-normal xl:hidden">
                      {metricLabels.maxDrawdown}
                    </span>
                    {formatPercent(-Math.abs(result.max_drawdown))}
                  </span>
                  <span className="col-span-full text-right text-[var(--app-text-tertiary)] xl:col-span-1">
                    {formatTimestamp(result.created_at)}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}

function ReportDisclosure({
  children,
  detail,
  kicker,
  testId,
  title,
}: {
  children: ReactNode;
  detail: string;
  kicker: string;
  testId: string;
  title: string;
}) {
  return (
    <details
      className="group min-w-0 border-y border-[var(--app-divider)]"
      data-testid={testId}
    >
      <summary className="flex min-h-16 cursor-pointer list-none items-start justify-between gap-4 py-3 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
        <span className="min-w-0">
          <span className="app-kicker app-type-overline block">{kicker}</span>
          <span className="mt-1 block text-sm font-semibold text-[var(--app-text)]">
            {title}
          </span>
          <span className="mt-0.5 block max-w-3xl text-xs leading-5 text-[var(--app-text-secondary)]">
            {detail}
          </span>
        </span>
        <span
          aria-hidden="true"
          className="mt-1 inline-flex size-6 shrink-0 items-center justify-center text-[var(--app-text-secondary)] transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] group-open:rotate-180 motion-reduce:transition-none"
        >
          <ChevronDown className="size-4" strokeWidth={1.75} />
        </span>
      </summary>
      <div className="border-t border-[var(--app-divider)] py-4 [&>[data-backtest-report-section]]:border-t-0 [&>[data-backtest-report-section]]:pt-0 [&>[data-backtest-report-section]>:first-child]:hidden">
        {children}
      </div>
    </details>
  );
}

function BacktestReportSkeleton({ title }: { title: string }) {
  return (
    <div
      aria-busy="true"
      className="min-w-0 space-y-4"
      data-testid="backtest-report-skeleton"
    >
      <EvidenceState kind="loading" title={title} />
      <section
        aria-hidden="true"
        className="min-w-0 border-y border-[var(--app-divider)] py-4"
        data-testid="backtest-report-skeleton-chart"
      >
        <div className="flex items-end justify-between gap-4">
          <div className="min-w-0 flex-1">
            <span className="block h-2 w-20 rounded-[var(--app-radius-control)] bg-[var(--app-surface-raised)]" />
            <span className="mt-2 block h-4 w-40 max-w-[70%] rounded-[var(--app-radius-control)] bg-[var(--app-surface-raised)]" />
          </div>
          <span className="block h-2 w-14 shrink-0 rounded-[var(--app-radius-control)] bg-[var(--app-surface-raised)]" />
        </div>
        <div className="mt-5 h-52 border-y border-[var(--app-divider)] bg-[linear-gradient(to_right,var(--app-divider)_1px,transparent_1px),linear-gradient(to_bottom,var(--app-divider)_1px,transparent_1px)] bg-[size:25%_100%,100%_25%] opacity-70 sm:h-[320px]" />
      </section>
      <div
        aria-hidden="true"
        className="divide-y divide-[var(--app-divider)] border-y border-[var(--app-divider)]"
        data-testid="backtest-report-skeleton-disclosures"
      >
        {Array.from({ length: 4 }, (_, index) => (
          <div
            className="flex min-h-16 items-center justify-between gap-4 py-3"
            key={index}
          >
            <div className="min-w-0 flex-1">
              <span className="block h-2 w-20 rounded-[var(--app-radius-control)] bg-[var(--app-surface-raised)]" />
              <span className="mt-2 block h-3 w-48 max-w-[72%] rounded-[var(--app-radius-control)] bg-[var(--app-surface-raised)]" />
            </div>
            <span className="block size-5 shrink-0 rounded-[var(--app-radius-control)] bg-[var(--app-surface-raised)]" />
          </div>
        ))}
      </div>
    </div>
  );
}

function useSearchReportId() {
  const [id, setId] = useState<number | null>(() => {
    if (typeof window !== 'undefined' && window.location?.search) {
      const params = new URLSearchParams(window.location.search);
      const raw = params.get('id');
      if (raw) {
        const parsed = Number(raw);
        return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
      }
    }
    return null;
  });

  useEffect(() => {
    const updateFromLocation = () => {
      if (typeof window !== 'undefined' && window.location?.search) {
        const params = new URLSearchParams(window.location.search);
        const raw = params.get('id');
        if (raw) {
          const parsed = Number(raw);
          if (Number.isFinite(parsed) && parsed > 0) {
            setId(parsed);
            return;
          }
        }
      }
      setId(null);
    };
    window.addEventListener('popstate', updateFromLocation);
    return () => window.removeEventListener('popstate', updateFromLocation);
  }, []);

  return [id, setId] as const;
}

export function BacktestReportView({
  view = 'results',
}: {
  view?: 'results' | 'observations';
}) {
  const copy = useCopy();
  const { locale } = usePreferences();
  const labels = copy.backtest;
  const results = useBacktestResultsQuery();
  const [requestedId, setSelectedId] = useSearchReportId();
  const selectedId = requestedId ?? results.data?.[0]?.id ?? null;
  const [observationsVisited, setObservationsVisited] = useState(false);

  useEffect(() => {
    if (view === 'observations') setObservationsVisited(true);
  }, [view]);

  const report = useBacktestResultQuery(selectedId);
  const selectedSummary = useMemo(
    () => results.data?.find((item) => item.id === selectedId) ?? null,
    [results.data, selectedId],
  );

  if (results.isLoading) {
    return <BacktestReportSkeleton title={labels.selection.loading} />;
  }

  if (results.isError) {
    return (
      <EvidenceState
        kind="error"
        title={labels.selection.loadFailed}
        action={
          <button
            className="app-button-secondary min-h-11 px-3 py-2 text-xs font-semibold"
            disabled={results.isFetching}
            onClick={() => void results.refetch()}
            type="button"
          >
            {copy.states.retry}
          </button>
        }
      />
    );
  }

  if (!results.data?.length) {
    return <EvidenceState kind="empty" title={labels.selection.empty} />;
  }

  const summaryReturnTone: MetricTone =
    (selectedSummary?.total_return ?? 0) > 0
      ? 'pnl-positive'
      : (selectedSummary?.total_return ?? 0) < 0
        ? 'pnl-negative'
        : 'neutral';
  const invalidation =
    report.data?.evidence_invalidation ??
    selectedSummary?.evidence_invalidation;

  return (
    <div
      data-backtest-report-workspace="saved-evidence"
      className="min-w-0 space-y-4"
    >
      {invalidation ? (
        <p
          role="status"
          className="rounded-[var(--app-radius-control)] border border-[var(--app-border)] p-4 text-sm"
          data-testid="backtest-evidence-withdrawal"
        >
          {invalidation.status === 'unavailable'
            ? locale === 'zh'
              ? '本报告的证据有效性暂时无法核验，不能用于当前研究或晋级。以下保留原始历史记录。'
              : 'Evidence validity is unavailable for current research or promotion. The original historical record is retained below.'
            : locale === 'zh'
              ? '本报告的回测证据已撤回，不能用于当前研究或晋级。以下保留原始历史记录。'
              : 'This backtest evidence was withdrawn from current research and promotion. The original historical record is retained below.'}
        </p>
      ) : null}
      <header className="relative grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2">
        {selectedSummary ? (
          <section
            aria-label={labels.selection.selectedReport}
            className="col-span-full col-start-1 row-span-2 row-start-1 grid min-w-0 grid-cols-subgrid grid-rows-subgrid items-center"
            data-testid="backtest-selected-report-context"
          >
            <div className="flex min-w-0 items-center gap-1">
              <h2 className="app-type-section-title text-[var(--app-text)]">
                {labels.selection.selectedReport} #{selectedSummary.id}
              </h2>
              <a
                aria-label={labels.page.reportPermalink}
                className="inline-flex size-9 shrink-0 items-center justify-center text-[var(--app-text-secondary)] hover:text-[var(--app-accent)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--app-focus-ring)]"
                href={`/backtest?id=${selectedSummary.id}`}
              >
                <ArrowUpRight aria-hidden="true" className="size-4" />
              </a>
            </div>
            <dl className="col-span-full row-start-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-xs sm:mt-1">
              <div className="flex min-w-0 gap-2">
                <dt className="sr-only">{labels.page.strategy}</dt>
                <dd className="min-w-0 break-words font-medium text-[var(--app-text)]">
                  {formatStrategyDisplayName(
                    {
                      name:
                        report.data?.config.strategy ??
                        selectedSummary.strategy,
                    },
                    labels.page.strategyNames,
                  )}
                </dd>
              </div>
              {report.data ? (
                <>
                  <div className="flex min-w-0 gap-2">
                    <dt className="sr-only">
                      {labels.page.runContextInstrument}
                    </dt>
                    <dd className="min-w-0 break-words text-[var(--app-text-secondary)]">
                      <BacktestInstruments
                        key={report.data.id}
                        assets={
                          report.data.config.assets?.length
                            ? report.data.config.assets
                            : report.data.metrics_json?.dataset_snapshot
                                ?.symbol_universe
                        }
                        fallback={labels.page.notDeclared}
                      />
                    </dd>
                  </div>
                  <div className="flex min-w-0 flex-wrap gap-x-2 gap-y-1">
                    <dt className="text-[var(--app-text-tertiary)]">
                      {report.data.metrics_json?.execution_window
                        ? labels.page.evaluatedInterval
                        : labels.page.configuredInterval}
                    </dt>
                    <dd className="tabular-nums text-[var(--app-text-secondary)]">
                      {report.data.metrics_json?.execution_window
                        ? report.data.metrics_json.execution_window
                            .metric_start_date &&
                          report.data.metrics_json.execution_window
                            .metric_end_date
                          ? `${report.data.metrics_json.execution_window.metric_start_date} → ${report.data.metrics_json.execution_window.metric_end_date}`
                          : labels.page.notDeclared
                        : `${report.data.config.start_date} → ${report.data.config.end_date}`}
                    </dd>
                  </div>
                </>
              ) : null}
            </dl>
          </section>
        ) : null}
        <details
          className="col-start-2 row-start-1 min-w-0"
          onKeyDown={(event) => {
            if (event.key === 'Escape' && event.currentTarget.open) {
              event.currentTarget.open = false;
              event.currentTarget.querySelector('summary')?.focus();
            }
          }}
          data-testid="backtest-report-selector-disclosure"
        >
          <summary className="app-button-secondary flex min-h-9 cursor-pointer list-none items-center gap-2 px-3 py-2 text-xs font-semibold focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
            {labels.page.savedReports}
            <span className="tabular-nums text-[var(--app-text-tertiary)]">
              {results.data.length}
            </span>
            <ChevronDown aria-hidden="true" className="size-3.5" />
          </summary>
          <div className="absolute right-0 top-full z-20 mt-2 w-[min(900px,100%)] max-h-[65dvh] overflow-y-auto border border-[var(--app-divider)] bg-[var(--app-surface)] p-3 sm:p-4">
            <ResultSelector
              results={results.data}
              selectedId={selectedId}
              onSelect={(id) => {
                setSelectedId(id);
                const url = new URL(window.location.href);
                url.searchParams.set('id', String(id));
                window.history.replaceState(window.history.state, '', url);
              }}
            />
          </div>
        </details>
      </header>

      {selectedSummary && !report.data ? (
        <MetricStrip
          ariaLabel={labels.selection.kicker}
          className="app-backtest-evidence-strip"
          items={[
            {
              id: 'summary-return',
              label: labels.summary.return,
              value: formatPercent(selectedSummary.total_return),
              tone: summaryReturnTone,
            },
            {
              id: 'summary-sharpe',
              label: labels.summary.sharpe,
              value: formatAmount(selectedSummary.sharpe),
            },
            {
              id: 'summary-max-drawdown',
              label: labels.summary.maxDrawdown,
              value: formatPercent(selectedSummary.max_drawdown),
            },
          ]}
        />
      ) : null}

      {report.isLoading ? (
        <BacktestReportSkeleton title={labels.selection.selectedLoading} />
      ) : report.isError ? (
        <EvidenceState
          kind="error"
          title={labels.selection.selectedFailed}
          action={
            <button
              className="app-button-secondary min-h-11 px-3 py-2 text-xs font-semibold"
              disabled={report.isFetching}
              onClick={() => void report.refetch()}
              type="button"
            >
              {copy.states.retry}
            </button>
          }
        />
      ) : report.data ? (
        <>
          <div
            hidden={view !== 'observations'}
            className="min-w-0 space-y-4"
            data-testid="backtest-forward-workspace"
          >
            <p className="app-muted max-w-3xl text-sm leading-6">
              {labels.page.observationsDetail}
            </p>
            {observationsVisited || view === 'observations' ? (
              <ResearchObservationsPanel
                key={report.data.id}
                report={report.data}
              />
            ) : null}
          </div>
          <div
            hidden={view !== 'results'}
            className="min-w-0 space-y-6"
            data-testid="backtest-financial-results"
          >
            <MetricsGrid report={report.data} variant="primary" />
            <EquityDrawdownChart
              fills={report.data.fills ?? []}
              points={report.data.equity_curve}
            />
            <MetricsGrid report={report.data} variant="secondary" />
            <BacktestCostEvidencePanel report={report.data} />
            <CashDividendAccountingPanel
              accounting={report.data.metrics_json?.cash_dividend_accounting}
            />
            <div className="space-y-3">
              <ReportDisclosure
                detail={labels.validationEvidence.subtitle}
                kicker={labels.validationEvidence.kicker}
                testId="backtest-validation-disclosure"
                title={labels.validationEvidence.title}
              >
                <ValidationEvidencePanel report={report.data} />
              </ReportDisclosure>
              <ReportDisclosure
                detail={labels.datasetSnapshot.subtitle}
                kicker={labels.datasetSnapshot.kicker}
                testId="backtest-dataset-disclosure"
                title={labels.datasetSnapshot.title}
              >
                <DatasetSnapshotPanel report={report.data} />
              </ReportDisclosure>
              <ReportDisclosure
                detail={labels.strategySnapshot.subtitle}
                kicker={labels.strategySnapshot.kicker}
                testId="backtest-strategy-evidence-disclosure"
                title={labels.strategySnapshot.title}
              >
                <div className="space-y-5 [&>[data-backtest-report-section]]:border-t-0 [&>[data-backtest-report-section]]:pt-0 [&>[data-backtest-report-section]>:first-child]:hidden">
                  <StrategyMetadataSnapshotPanel report={report.data} />
                  <StrategyHypothesisPanel report={report.data} />
                </div>
              </ReportDisclosure>
              <ReportDisclosure
                detail={labels.fills.rows(report.data.fills?.length ?? 0)}
                kicker={labels.fills.kicker}
                testId="backtest-fills-disclosure"
                title={labels.fills.title}
              >
                <FillsTable fills={report.data.fills ?? []} />
              </ReportDisclosure>
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}
