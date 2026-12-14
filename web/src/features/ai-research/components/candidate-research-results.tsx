import { formatCurrency, formatPercent } from '../../../shared/format';
import { formatPublicStatus } from '../../../shared/public-labels';
import { usePreferences } from '../../../shared/preferences/context';
import type { ShadowResearchCandidate, ShadowResearchMetricView } from '../api';
import { candidateEvidenceNotice } from '../candidate-display';
import type { ShadowResearchCopy } from './shadow-research-copy';
import type { useCandidateEvidence } from './use-candidate-evidence';

export function CandidateResearchResults({
  candidate,
  copy,
  evidence,
}: {
  candidate: ShadowResearchCandidate;
  copy: ShadowResearchCopy;
  evidence: ReturnType<typeof useCandidateEvidence>;
}) {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const comparison = candidate.comparison;
  const { invalidation, metrics, target, baseline, sourceResultId, pending } =
    evidence;
  const notice = candidateEvidenceNotice(invalidation, zh);
  const recordedGate = comparison.research_gate ?? comparison.promotion_gate;
  const recordedChecks = comparison.research_gate
    ? undefined
    : comparison.promotion_gate?.checks;
  const recordedPassed = recordedChecks?.filter(
    (check) => check.status === 'pass',
  ).length;
  const title = zh ? '研究回测结果' : 'Research backtest results';
  return (
    <section aria-label={title} className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="app-type-section-title">{title}</h4>
        {sourceResultId ? (
          <a
            className="app-link inline-flex items-center gap-1 text-xs tabular-nums"
            href={`/backtest?id=${sourceResultId}`}
          >
            {copy.observationReport} #{sourceResultId}{' '}
            <span aria-hidden="true">&rarr;</span>
          </a>
        ) : null}
      </div>
      {notice ? (
        <p
          role="status"
          className="text-sm leading-6 text-[var(--app-warning-text)]"
        >
          {notice.detail}
        </p>
      ) : metrics ? (
        <dl
          aria-label={
            target
              ? copy.candidate
              : zh
                ? '来源报告指标'
                : 'Source report metrics'
          }
          className="grid min-w-0 grid-cols-3 divide-x divide-[var(--app-divider)] border-y border-[var(--app-divider)] py-3"
        >
          {[
            [
              copy.return,
              formatPercent(metrics.total_return),
              metrics.total_return > 0
                ? 'text-[var(--app-pnl-positive)]'
                : metrics.total_return < 0
                  ? 'text-[var(--app-pnl-negative)]'
                  : '',
            ],
            [copy.sharpe, metrics.sharpe.toFixed(2), ''],
            [copy.drawdown, formatPercent(Math.abs(metrics.max_drawdown)), ''],
          ].map(([label, value, tone]) => (
            <div key={label} className="min-w-0 px-2 first:pl-0 sm:px-4">
              <dt className="text-xs text-[var(--app-text-secondary)]">
                {label}
              </dt>
              <dd
                className={`mt-1 text-xl font-semibold tabular-nums tracking-tight [overflow-wrap:anywhere] sm:text-3xl ${tone}`}
              >
                {value}
              </dd>
            </div>
          ))}
        </dl>
      ) : (
        <p
          role="status"
          className="border-l-2 border-[var(--app-divider)] pl-3 text-sm text-[var(--app-text-secondary)]"
        >
          {pending
            ? zh
              ? '正在读取当前候选的来源报告指标…'
              : 'Reading the exact candidate source report…'
            : !evidence.isReportValid && comparison.candidate
              ? zh
                ? '无法核对候选的来源报告编号，暂不展示比较指标。'
                : 'Candidate report identity could not be verified. Comparison metrics are unavailable.'
              : zh
                ? '候选登记未提供比较指标。可在策略回测中核对来源报告。'
                : 'Comparison metrics are absent from the candidate registry. Inspect the source report in Strategy Backtest.'}
        </p>
      )}
      {target ? (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold">
              {zh ? '历史回测比较' : 'Historical backtest comparison'}
            </span>
            <span className="text-[var(--app-text-secondary)]">
              {zh ? '样本外验证' : 'OOS'} ·{' '}
              {formatPublicStatus(target.oos_validation_status, locale)} ·{' '}
              {target.oos_fold_count} {zh ? '折' : 'folds'}
            </span>
          </div>
          <table
            aria-label={zh ? '历史回测比较' : 'Historical backtest comparison'}
            className="w-full table-fixed border-collapse text-right text-xs tabular-nums [overflow-wrap:anywhere]"
          >
            <thead className="text-[var(--app-text-secondary)]">
              <tr>
                <th scope="col" className="w-[30%] py-2 text-left font-normal">
                  {zh ? '指标' : 'Metric'}
                </th>
                <th
                  scope="col"
                  className="py-2 font-semibold text-[var(--app-text)]"
                >
                  {copy.candidate}
                </th>
                {baseline ? (
                  <th scope="col" className="font-normal">
                    <span>{copy.baseline}</span>{' '}
                    <a
                      className="app-link"
                      href={`/backtest?id=${baseline.result_id}`}
                    >
                      #{baseline.result_id}
                    </a>
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody>
              {comparisonRows(copy, !!baseline).map(([label, format]) => (
                <tr
                  key={label}
                  className="border-t border-[var(--app-divider)]"
                >
                  <th
                    scope="row"
                    className="py-1.5 text-left font-normal text-[var(--app-text-secondary)]"
                  >
                    {label}
                  </th>
                  <td className="font-semibold">{format(target)}</td>
                  {baseline ? (
                    <td className="text-[var(--app-text-secondary)]">
                      {format(baseline)}
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
          <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs leading-5 text-[var(--app-text-secondary)]">
            <span data-testid="research-recorded-gate">
              {zh ? '历史验证记录 · ' : 'Historical gate record: '}
              {recordedChecks?.length
                ? `${recordedPassed}/${recordedChecks.length} · ${zh ? formatPublicStatus(recordedGate?.status, locale) : (recordedGate?.status ?? 'unknown')}`
                : `${zh ? formatPublicStatus(recordedGate?.status, locale) : (recordedGate?.status ?? 'unknown')} · ${zh ? '未记录检查明细' : 'check details unavailable'}`}
            </span>
            <span>
              {zh
                ? '历史验证结果不代表当前资格。'
                : 'Historical gate records do not establish current qualification.'}
            </span>
          </div>
          {target.dataset_snapshot_id || baseline?.dataset_snapshot_id ? (
            <details className="text-xs text-[var(--app-text-secondary)]">
              <summary className="cursor-pointer">
                {zh ? '数据快照编号' : 'Dataset snapshot IDs'}
              </summary>
              {[target, baseline].map((entry, index) =>
                entry?.dataset_snapshot_id ? (
                  <p key={index} className="mt-2 [overflow-wrap:anywhere]">
                    {index ? copy.baseline : copy.candidate} ·{' '}
                    <code>{entry.dataset_snapshot_id}</code>
                  </p>
                ) : null,
              )}
            </details>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function comparisonRows(copy: ShadowResearchCopy, withBaseline: boolean) {
  const rows: [string, (metric: ShadowResearchMetricView) => string][] = [];
  if (withBaseline)
    rows.push(
      [copy.return, (m) => formatPercent(m.total_return)],
      [copy.sharpe, (m) => m.sharpe.toFixed(2)],
      [copy.drawdown, (m) => formatPercent(Math.abs(m.max_drawdown))],
    );
  rows.push(
    [
      copy.costs,
      (m) => (m.total_cost != null ? formatCurrency(m.total_cost) : '—'),
    ],
    [
      copy.trades,
      (m) => (m.total_trades != null ? String(m.total_trades) : '—'),
    ],
    [
      copy.oos,
      (m) =>
        m.mean_oos_return != null && m.worst_oos_return != null
          ? `${formatPercent(m.mean_oos_return)} / ${formatPercent(m.worst_oos_return)}`
          : '—',
    ],
  );
  return rows;
}
