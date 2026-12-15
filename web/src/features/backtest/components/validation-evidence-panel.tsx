import type { ReactNode } from 'react';

import { useCopy } from '../../../shared/i18n/context';
import {
  usePreferences,
  type Locale,
} from '../../../shared/preferences/context';
import { formatCurrency, formatPercent } from '../../../shared/format';
import { formatPublicNote } from '../../../shared/public-labels';
import {
  formatStrategyDisplayName,
  type StrategyNameMap,
} from '../../../shared/strategy-display';
import type {
  AfterCostEvidence,
  BacktestReport,
  OutOfSampleValidation,
} from '../api';

function afterCostFromReport(report: BacktestReport): AfterCostEvidence | null {
  const evidence = report.evidence_json ?? report.metrics_json?.evidence_bundle;
  return evidence && Object.keys(evidence).length > 0 ? evidence : null;
}

function oosFromReport(report: BacktestReport): OutOfSampleValidation | null {
  const evidence = report.metrics_json?.oos_validation;
  return evidence && Object.keys(evidence).length > 0 ? evidence : null;
}

function compactTimestamp(value?: string) {
  if (!value) {
    return '--';
  }
  return value.replace('T', ' ').slice(0, 16);
}

function validationTone(status?: string) {
  if (status === 'benchmark_passed') {
    return 'text-[var(--app-success-text)]';
  }
  if (status === 'benchmark_failed') {
    return 'text-[var(--app-danger-text)]';
  }
  return 'text-[var(--app-warning-text)]';
}

function translatedBenchmarkRole(
  role: string | null | undefined,
  labels: ReturnType<typeof useCopy>['backtest']['page'],
  fallback: string,
) {
  if (!role) {
    return fallback;
  }
  return (labels.benchmarkRoleNames as Record<string, string>)[role] ?? role;
}

function strategyDisplayName(
  strategyId: string | null | undefined,
  strategyNames: StrategyNameMap,
  fallback: string,
) {
  if (!strategyId) {
    return fallback;
  }
  return formatStrategyDisplayName({ strategy_id: strategyId }, strategyNames);
}

function strategyAuditId(
  strategyId: string | null | undefined,
  strategyNames: StrategyNameMap,
) {
  const normalized = strategyId?.trim();
  if (!normalized) {
    return null;
  }
  const displayName = strategyDisplayName(
    normalized,
    strategyNames,
    normalized,
  );
  return displayName === normalized ? null : normalized;
}

export function ValidationEvidencePanel({
  report,
}: {
  report: BacktestReport;
}) {
  const copy = useCopy();
  const { locale } = usePreferences();
  const labels = copy.backtest.validationEvidence;
  const timingLabels = copy.backtest.executionTiming;
  const timing = report.metrics_json?.execution_timing;
  const supportedTiming =
    timing &&
    [
      'karkinos.backtest.next_bar_close.v1',
      'karkinos.backtest.next_bar_close.v2',
    ].includes(timing.policy_id) &&
    timing.signal_basis === 'completed_bar' &&
    timing.fill_basis === 'strictly_later_same_instrument_bar_close' &&
    ['historical_snapshot', 'observed'].includes(timing.availability_mode);
  const pageLabels = copy.backtest.page;
  const afterCost = afterCostFromReport(report);
  const oos = oosFromReport(report);
  const rolling = report.rolling_oos;
  const zh = locale === 'zh';
  const oosStrategyAuditId = strategyAuditId(
    oos?.strategy_id,
    pageLabels.strategyNames,
  );

  const assumptions = [
    ...(afterCost?.assumptions ?? []),
    ...(oos?.assumptions ?? []),
  ];
  const limitations = [
    ...(afterCost?.limitations ?? []),
    ...(oos?.limitations ?? []),
  ];

  return (
    <section
      data-backtest-report-section="validation-evidence"
      className="min-w-0 border-t border-[var(--app-divider)] pt-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="app-kicker app-type-overline">{labels.kicker}</div>
          <h3 className="app-type-subsection-title mt-1 text-[var(--app-text)]">
            {labels.title}
          </h3>
          <p className="mt-1 max-w-3xl text-sm leading-6 text-[var(--app-text-secondary)]">
            {labels.subtitle}
          </p>
        </div>
      </div>

      <div className="mt-4" data-testid="execution-timing-evidence">
        <EvidenceBlock title={timingLabels.title}>
          <p className="text-sm text-[var(--app-text)]">
            {supportedTiming ? timingLabels.nextBar : timingLabels.unknown}
          </p>
          {supportedTiming ? (
            <>
              <p className="mt-2 text-sm leading-6 text-[var(--app-text-secondary)]">
                {timingLabels.detail}
              </p>
              <p className="mt-2 text-sm leading-6 text-[var(--app-warning-text)]">
                {timing.availability_mode === 'observed'
                  ? timingLabels.observed
                  : timingLabels.snapshot}
              </p>
            </>
          ) : null}
        </EvidenceBlock>
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        {afterCost ? (
          <EvidenceBlock title={labels.afterCostTitle}>
            <div className="grid grid-cols-2 gap-2">
              <EvidenceStat
                label={labels.netReturn}
                value={formatPercent(afterCost.net_return)}
              />
              <EvidenceStat
                label={labels.grossReturn}
                value={formatPercent(afterCost.gross_return_before_costs)}
              />
              <EvidenceStat
                label={labels.totalCost}
                value={formatCurrency(afterCost.total_cost)}
              />
              <EvidenceStat
                label={labels.costDrag}
                value={formatPercent(afterCost.cost_to_initial_cash)}
              />
              <EvidenceStat
                label={labels.fills}
                value={labels.fillCount(afterCost.fill_count ?? 0)}
              />
              <EvidenceStat
                label={labels.turnover}
                value={formatCurrency(afterCost.gross_turnover)}
              />
            </div>
          </EvidenceBlock>
        ) : null}

        {oos ? (
          <EvidenceBlock title={labels.oosTitle}>
            <div className="grid grid-cols-2 gap-2">
              <EvidenceStat
                label={labels.strategy}
                value={strategyDisplayName(
                  oos.strategy_id,
                  pageLabels.strategyNames,
                  labels.unknown,
                )}
              />
              {oosStrategyAuditId ? (
                <EvidenceStat
                  label={labels.strategyAuditId}
                  value={oosStrategyAuditId}
                />
              ) : null}
              {rolling ? (
                <RollingEvidence rolling={rolling} zh={zh} />
              ) : oos.validation_mode === 'rolling' ? (
                <EvidenceStat
                  label={labels.status}
                  value={
                    zh ? '滚动验证证据不完整' : 'Incomplete rolling evidence'
                  }
                />
              ) : (
                <>
                  <EvidenceStat
                    label={labels.benchmarkRole}
                    value={translatedBenchmarkRole(
                      oos.benchmark_role,
                      pageLabels,
                      labels.unknown,
                    )}
                  />
                  <EvidenceStat
                    label={labels.split}
                    value={compactTimestamp(oos.split_timestamp)}
                  />
                  <EvidenceStat
                    label={labels.status}
                    value={labels.statusValue(
                      oos.validation_status,
                      oos.passed_benchmark,
                    )}
                    valueClassName={validationTone(oos.validation_status)}
                  />
                  <EvidenceStat
                    label={labels.oosReturn}
                    value={formatPercent(oos.out_of_sample?.net_return)}
                  />
                  <EvidenceStat
                    label={labels.excessReturn}
                    value={formatPercent(oos.excess_return)}
                  />
                  <EvidenceStat
                    label={labels.benchmarkReturn}
                    value={formatPercent(oos.benchmark_return)}
                  />
                  <EvidenceStat
                    label={labels.oosFills}
                    value={labels.fillCount(oos.out_of_sample?.fill_count ?? 0)}
                  />
                </>
              )}
            </div>
          </EvidenceBlock>
        ) : null}
      </div>

      {assumptions.length ? (
        <EvidenceList
          title={labels.assumptions}
          items={assumptions}
          locale={locale}
        />
      ) : null}
      {afterCost?.cost_assumptions?.length ? (
        <EvidenceList
          title={labels.costAssumptions}
          items={afterCost.cost_assumptions}
          locale={locale}
        />
      ) : null}
      {afterCost?.slippage_assumptions?.length ? (
        <EvidenceList
          title={labels.slippageAssumptions}
          items={afterCost.slippage_assumptions}
          locale={locale}
        />
      ) : null}
      {limitations.length ? (
        <EvidenceList
          title={labels.limitations}
          items={limitations}
          locale={locale}
        />
      ) : null}
    </section>
  );
}

function windowReturn(value: number) {
  return formatPercent(value, {
    minimumFractionDigits: 2,
    maximumFractionDigits: Math.abs(value) < 0.00005 ? 4 : 2,
  });
}

function RollingEvidence({
  rolling,
  zh,
}: {
  rolling: NonNullable<BacktestReport['rolling_oos']>;
  zh: boolean;
}) {
  return (
    <>
      <EvidenceStat
        label={zh ? '样本外窗口' : 'Test windows'}
        value={String(rolling.fold_count)}
      />
      <EvidenceStat
        label={zh ? '窗口平均收益' : 'Mean window return'}
        value={windowReturn(rolling.mean_return)}
      />
      <EvidenceStat
        label={zh ? '连续区间复合收益' : 'Compounded return'}
        value={
          rolling.compound_return == null
            ? zh
              ? '窗口不连续或重叠'
              : 'Gaps or overlap'
            : windowReturn(rolling.compound_return)
        }
      />
      <EvidenceStat
        label={zh ? '最差窗口' : 'Worst window'}
        value={windowReturn(rolling.worst_return)}
      />
      <EvidenceStat
        label={zh ? '每窗基准' : 'Per-window benchmark'}
        value={
          rolling.benchmark_return == null
            ? zh
              ? '未提供'
              : 'Not supplied'
            : windowReturn(rolling.benchmark_return)
        }
      />
      {rolling.pass_rate != null && (
        <EvidenceStat
          label={zh ? '跑赢基准的窗口占比' : 'Windows beating benchmark'}
          value={formatPercent(rolling.pass_rate)}
        />
      )}
    </>
  );
}

function EvidenceBlock({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <div className="min-w-0 border-t border-[var(--app-divider)] pt-3">
      <div className="text-sm font-semibold text-[var(--app-text)]">
        {title}
      </div>
      <div className="mt-3">{children}</div>
    </div>
  );
}

function EvidenceStat({
  label,
  value,
  valueClassName = '',
}: {
  label: string;
  value: string;
  valueClassName?: string;
}) {
  return (
    <div className="min-w-0 border-l border-[var(--app-divider)] py-1 pl-3">
      <div className="app-kicker app-type-overline">{label}</div>
      <div
        className={`mt-1 truncate text-sm font-semibold tabular-nums ${valueClassName}`}
        title={value}
      >
        {value}
      </div>
    </div>
  );
}

function EvidenceList({
  title,
  items,
  locale,
}: {
  title: string;
  items: string[];
  locale: Locale;
}) {
  return (
    <div className="mt-4 border-t border-[var(--app-divider)] pt-3">
      <div className="app-kicker app-type-overline">{title}</div>
      <ul className="mt-2 space-y-1.5 text-sm leading-6 text-[var(--app-text-secondary)]">
        {items.map((item) => (
          <li key={item}>{formatPublicNote(item, locale)}</li>
        ))}
      </ul>
    </div>
  );
}
