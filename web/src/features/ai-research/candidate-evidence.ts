import type { ShadowResearchCandidate } from './shadow-research-api';

export type CandidateEvidenceEvaluation = {
  isReportValid: boolean;
  invalidation: Record<string, unknown> | null;
  sourceResultId: number | null;
  metrics: {
    sharpe: number;
    total_return: number;
    max_drawdown: number;
  } | null;
};

export function evaluateCandidateEvidence(
  candidate: ShadowResearchCandidate | null | undefined,
  sourceQuery?: {
    data?: {
      id: number;
      metrics?: { sharpe: number; total_return: number; max_drawdown: number };
      evidence_invalidation?: Record<string, unknown> | null;
    } | null;
    isError: boolean;
  },
): CandidateEvidenceEvaluation {
  if (!candidate) {
    return {
      isReportValid: false,
      invalidation: null,
      sourceResultId: null,
      metrics: null,
    };
  }

  const sourceResultId =
    typeof candidate.candidate_result_id === 'number' &&
    Number.isSafeInteger(candidate.candidate_result_id) &&
    candidate.candidate_result_id > 0
      ? candidate.candidate_result_id
      : null;

  // A failed run alone does not say whether a source report was withdrawn.
  const invalidation =
    candidate.evidence_invalidation ??
    sourceQuery?.data?.evidence_invalidation ??
    (candidate.status === 'failed_closed' ? { status: 'failed_closed' } : null);

  const hasWrongId = Boolean(
    sourceQuery?.data &&
    sourceResultId &&
    sourceQuery.data.id !== sourceResultId,
  );
  const isQueryError = Boolean(sourceQuery?.isError);
  const hasValidId = Boolean(sourceResultId);

  // 必须满足：未撤回、无查询错误、具备有效报告 ID、报告 ID 无错配
  const isReportValid =
    !invalidation &&
    !isQueryError &&
    hasValidId &&
    !hasWrongId &&
    (!candidate.comparison?.candidate ||
      candidate.comparison.candidate.result_id === sourceResultId);

  const values = sourceQuery?.data?.metrics ?? candidate.comparison?.candidate;
  const metrics =
    isReportValid &&
    values &&
    Number.isFinite(values.sharpe) &&
    Number.isFinite(values.total_return) &&
    Number.isFinite(values.max_drawdown)
      ? {
          sharpe: values.sharpe,
          total_return: values.total_return,
          max_drawdown: values.max_drawdown,
        }
      : null;

  return {
    isReportValid,
    invalidation,
    sourceResultId,
    metrics,
  };
}

export type SchedulerRecord = {
  status?: string | null;
  failure_code?: string | null;
  model_name?: string | null;
  model_id?: string | null;
  available_at?: string | null;
  job_id?: string | null;
  run_id?: string | null;
};

export type PersistedTask = {
  id: string;
  status: string;
};

/**
 * Validates whether an enqueued scheduler record is actively pending/queued.
 * If the associated persisted task has progressed to 'running', 'completed',
 * 'failed', or has been evicted from the recent tasks window, the queued
 * beacon must not be shown.
 */
export function isSchedulerRecordActiveQueued(
  record?: SchedulerRecord | null,
  persistedTasks?: PersistedTask[] | null,
): boolean {
  if (!record) return false;
  const isEnqueued =
    record.status === 'enqueued' || record.status === 'already_enqueued';
  if (!isEnqueued) return false;

  const taskId = record.job_id || record.run_id;
  if (!taskId) return false;

  // Once the persisted task list has been successfully retrieved (non-null/defined):
  if (persistedTasks !== undefined && persistedTasks !== null) {
    const matched = persistedTasks.find((t) => t.id === taskId);
    if (matched) {
      return (
        matched.status === 'enqueued' ||
        matched.status === 'already_enqueued' ||
        matched.status === 'pending'
      );
    }
    // Task was not found in the recent tasks window (evicted / finished / unknown).
    // Must NOT fall back to true, which would resurrect old receipts as queued.
    return false;
  }

  return true;
}
