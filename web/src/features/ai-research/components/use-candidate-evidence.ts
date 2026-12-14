import { useBacktestResultQuery } from '../ai-research-feature-boundary';
import { evaluateCandidateEvidence } from '../candidate-evidence';
import type { ShadowResearchCandidate } from '../shadow-research-api';

export function useCandidateEvidence(candidate?: ShadowResearchCandidate) {
  const recorded = evaluateCandidateEvidence(candidate);
  const needsSource =
    recorded.isReportValid && !candidate?.comparison?.candidate;
  const source = useBacktestResultQuery(
    needsSource ? recorded.sourceResultId : null,
  );
  const evaluation = needsSource
    ? evaluateCandidateEvidence(candidate, source)
    : recorded;
  const target = evaluation.metrics
    ? candidate?.comparison?.candidate
    : undefined;
  const baseline = candidate?.comparison?.baseline;
  return {
    ...evaluation,
    pending: needsSource && source.isPending,
    target,
    baseline:
      target &&
      baseline &&
      baseline.result_id === candidate?.baseline_result_id &&
      Number.isFinite(baseline.total_return) &&
      Number.isFinite(baseline.sharpe) &&
      Number.isFinite(baseline.max_drawdown)
        ? baseline
        : undefined,
  };
}
