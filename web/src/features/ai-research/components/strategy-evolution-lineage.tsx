import { formatPercent, formatTimestamp } from '../../../shared/format';
import { usePreferences } from '../../../shared/preferences/context';
import {
  isSchedulerRecordActiveQueued,
  type PersistedTask,
  type SchedulerRecord,
} from '../candidate-evidence';
import type { ShadowResearchCandidate } from '../shadow-research-api';
import {
  candidateEvidenceNotice,
  formatModelDisplayName,
} from '../candidate-display';
import { useCandidateEvidence } from './use-candidate-evidence';

const columns =
  'grid w-full grid-cols-[minmax(0,1fr)_20%_18%_21%] items-center gap-x-1 px-2 text-right tabular-nums';

export function StrategyEvolutionLineage({
  candidates,
  selectedCandidateId,
  onSelectCandidate,
  verifiedWinnerCandidateIds,
  schedulerRecord,
  persistedTasks,
}: {
  candidates: ShadowResearchCandidate[];
  selectedCandidateId: string | null;
  onSelectCandidate: (candidateId: string) => void;
  verifiedWinnerCandidateIds?: Set<string>;
  schedulerRecord?: SchedulerRecord | null;
  persistedTasks?: PersistedTask[] | null;
}) {
  const zh = usePreferences().locale === 'zh';
  const selected =
    candidates.find((c) => c.candidate_id === selectedCandidateId) ??
    candidates[0];
  if (!selected) return null;
  const byId = new Map(candidates.map((c) => [c.candidate_id, c]));
  const parentOf = (candidate: ShadowResearchCandidate) => {
    const link = candidate.comparison?.iteration_lineage;
    if (!link?.parent_candidate_id) return undefined;
    const parent = byId.get(link.parent_candidate_id);
    const previous = parent?.comparison?.iteration_lineage;
    if (
      !previous ||
      !(previous.iteration_number < link.iteration_number) ||
      (link.parent_formula_fingerprint &&
        link.parent_formula_fingerprint !== previous.formula_fingerprint) ||
      (link.parent_draft_id && link.parent_draft_id !== parent?.draft_id)
    )
      return undefined;
    return parent;
  };
  // Continuing a sequence may create a new run. Only an explicit parent link joins runs.
  const rootOf = (
    candidate: ShadowResearchCandidate,
  ): ShadowResearchCandidate => {
    const parent = parentOf(candidate);
    return parent ? rootOf(parent) : candidate;
  };
  const root = rootOf(selected);
  const run = candidates
    .filter(
      (c) =>
        rootOf(c) === root || (selected.run_id && c.run_id === selected.run_id),
    )
    .sort(
      (left, right) =>
        (left.comparison?.iteration_lineage?.iteration_number ?? Infinity) -
        (right.comparison?.iteration_lineage?.iteration_number ?? Infinity),
    );
  const title = zh ? '候选版本对比' : 'Compare versions';
  const model =
    schedulerRecord?.model_name ||
    formatModelDisplayName(schedulerRecord?.model_id);
  return (
    <section
      aria-label={title}
      className="min-w-0 border-t border-[var(--app-divider)] pt-4 min-[1150px]:col-start-2 min-[1150px]:row-span-2 min-[1150px]:row-start-1 min-[1150px]:border-l min-[1150px]:border-t-0 min-[1150px]:pl-5 min-[1150px]:pt-0"
      data-testid="strategy-evolution-lineage"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="app-type-section-title">{title}</h4>
        <span className="app-muted text-xs">
          {zh ? '第二行显示与父代的差值' : 'Change vs parent below each value'}
        </span>
      </div>
      <div
        className={`${columns} mt-3 border-y border-[var(--app-divider)] py-2 text-xs text-[var(--app-text-secondary)]`}
      >
        <span className="text-left">{zh ? '版本' : 'Version'}</span>
        <span>{zh ? '总收益' : 'Return'}</span>
        <span>{zh ? '夏普' : 'Sharpe'}</span>
        <span>{zh ? '最大回撤' : 'Max DD'}</span>
      </div>
      {run.map((candidate) => {
        return (
          <LineageRow
            key={candidate.candidate_id}
            candidate={candidate}
            parent={parentOf(candidate)}
            selected={candidate === selected}
            winner={verifiedWinnerCandidateIds?.has(candidate.candidate_id)}
            onSelect={onSelectCandidate}
            zh={zh}
          />
        );
      })}
      {isSchedulerRecordActiveQueued(schedulerRecord, persistedTasks) ? (
        <div
          className="flex flex-wrap items-center justify-between gap-2 py-3 text-xs text-[var(--app-text-secondary)]"
          data-testid="strategy-lineage-queued-beacon"
        >
          <span>{zh ? '已排队' : 'Queued'}</span>
          <span>{zh ? `${model} 待运行` : `${model} Scheduled`}</span>
        </div>
      ) : null}
    </section>
  );
}

function LineageRow({
  candidate,
  parent,
  selected,
  winner,
  onSelect,
  zh,
}: {
  candidate: ShadowResearchCandidate;
  parent?: ShadowResearchCandidate;
  selected: boolean;
  winner?: boolean;
  onSelect: (id: string) => void;
  zh: boolean;
}) {
  const { metrics, invalidation, sourceResultId } =
    useCandidateEvidence(candidate);
  const notice = candidateEvidenceNotice(invalidation, zh);
  const previous = useCandidateEvidence(parent).metrics;
  const iteration = candidate.comparison?.iteration_lineage?.iteration_number;
  const hypothesis =
    candidate.comparison?.economic_hypothesis ||
    candidate.draft_id ||
    candidate.candidate_id;
  const returnDelta =
    metrics && previous ? metrics.total_return - previous.total_return : null;
  const sharpeDelta =
    metrics && previous ? metrics.sharpe - previous.sharpe : null;
  return (
    <button
      type="button"
      aria-pressed={selected}
      aria-label={[
        iteration ? `Gen ${iteration}` : hypothesis,
        sourceResultId ? `#${sourceResultId}` : null,
        winner && metrics ? (zh ? '当日优选' : 'Top Pick') : null,
        notice?.label,
        metrics
          ? `${zh ? '总收益' : 'Return'} ${formatPercent(metrics.total_return)}, ${zh ? '夏普' : 'Sharpe'} ${metrics.sharpe.toFixed(2)}, ${zh ? '最大回撤' : 'Max drawdown'} ${formatPercent(Math.abs(metrics.max_drawdown))}`
          : null,
      ]
        .filter(Boolean)
        .join(' · ')}
      onClick={() => onSelect(candidate.candidate_id)}
      title={hypothesis}
      className={`${columns} min-h-14 border-b border-l-2 border-b-[var(--app-divider)] border-l-transparent py-2 text-xs leading-5 [overflow-wrap:anywhere] transition-colors hover:bg-[var(--app-surface-raised)] focus-visible:outline-2 focus-visible:outline-[var(--app-focus-ring)] aria-pressed:border-l-[var(--app-accent)] aria-pressed:bg-[color-mix(in_srgb,var(--app-accent)_10%,transparent)]`}
    >
      <span className="min-w-0 text-left">
        <span className="flex flex-wrap items-center gap-x-2">
          <span
            className={
              selected
                ? 'font-semibold text-[var(--app-accent)]'
                : 'font-semibold'
            }
          >
            {iteration ? `Gen ${iteration}` : zh ? '未编号' : 'Unnumbered'}
          </span>
          {notice ? (
            <span className="app-type-micro text-[var(--app-warning-text)]">
              {notice.label}
            </span>
          ) : winner && metrics ? (
            <span className="app-type-micro font-semibold text-[var(--app-accent)]">
              {zh ? '当日优选' : 'Top Pick'}
            </span>
          ) : null}
        </span>
        <span className="block truncate text-[var(--app-text-secondary)]">
          {sourceResultId ? (
            <span className="mr-1">#{sourceResultId} ·</span>
          ) : null}
          <span>
            {hypothesis.length > 48
              ? formatTimestamp(candidate.updated_at).split(' ')[0]
              : hypothesis}
          </span>
        </span>
      </span>
      <span>
        <span
          className={
            !metrics || !metrics.total_return
              ? ''
              : metrics.total_return > 0
                ? 'text-[var(--app-pnl-positive)]'
                : 'text-[var(--app-pnl-negative)]'
          }
        >
          {metrics ? formatPercent(metrics.total_return) : '—'}
        </span>
        {returnDelta !== null ? (
          <span className="app-type-micro block text-[var(--app-text-secondary)]">
            {returnDelta > 0 ? '+' : ''}
            {formatPercent(returnDelta)}
          </span>
        ) : null}
      </span>
      <span>
        <span>{metrics ? metrics.sharpe.toFixed(2) : '—'}</span>
        {sharpeDelta !== null ? (
          <span className="app-type-micro block text-[var(--app-text-secondary)]">
            {sharpeDelta > 0 ? '+' : ''}
            {sharpeDelta.toFixed(2)}
          </span>
        ) : null}
      </span>
      <span>
        {metrics ? formatPercent(Math.abs(metrics.max_drawdown)) : '—'}
      </span>
    </button>
  );
}
