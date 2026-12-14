import { useEffect, useMemo, useState } from 'react';

import { usePreferences } from '../../../shared/preferences/context';
import { EvidenceState } from '../../../shared/ui/workbench';
import {
  useApproveShadowResearchQualificationCandidateMutation,
  useApproveShadowResearchCandidateMutation,
  usePauseShadowResearchCandidateMutation,
  useReinstateShadowResearchCandidateMutation,
  useRunShadowResearchMutation,
  useShadowResearchAutomationQuery,
  useShadowResearchWorkerJobsQuery,
  useStrategyPromotionStatesQuery,
  useUpdateShadowResearchPolicyMutation,
  type ShadowResearchAutomationStatus,
  type ShadowResearchCandidate,
  type ShadowResearchPolicyInput,
} from '../api';
import { ShadowResearchAutomationDisclosure } from './shadow-research-automation-disclosure';
import { SHADOW_RESEARCH_COPY } from './shadow-research-copy';
import { ShadowResearchCandidateWorkspace } from './shadow-research-candidate-workspace';
import { ShadowResearchQualificationReview } from './shadow-research-qualification';
import {
  MAX_PROVIDER_CALLS,
  MAX_CANDIDATES,
  hasValidResearchDates,
} from './shadow-research-policy-card';
import { StrategyChampionSpotlight } from './strategy-champion-spotlight';
import { AutomaticPublicationPolicy } from './automatic-publication-policy';

function isFiveRoundPolicy(policy: {
  max_provider_calls_per_market_date: number;
  daily_token_budget: number | null;
  token_budget_mode: 'unbounded_daily' | 'legacy_bounded_daily';
  max_candidates_per_run: number;
  research_capital_mode: 'normalized_notional' | 'account_bound';
  require_complete_account_evidence: boolean;
}) {
  return (
    policy.max_provider_calls_per_market_date === MAX_PROVIDER_CALLS &&
    policy.daily_token_budget === null &&
    policy.token_budget_mode === 'unbounded_daily' &&
    policy.max_candidates_per_run === MAX_CANDIDATES &&
    policy.research_capital_mode === 'normalized_notional' &&
    policy.require_complete_account_evidence === false
  );
}

const EMPTY_POLICY: ShadowResearchPolicyInput = {
  enabled: false,
  after_close_time: '15:30',
  max_provider_calls_per_market_date: MAX_PROVIDER_CALLS,
  daily_token_budget: null,
  token_budget_mode: 'unbounded_daily',
  max_candidates_per_run: MAX_CANDIDATES,
  baseline_backtest_result_id: null,
  research_end_date: null,
  sealed_end_date: null,
  research_capital_mode: 'normalized_notional',
  require_complete_account_evidence: false,
  research_question: '',
  updated_by: 'human:owner',
};

function dailyResearchOutcome(
  status: ShadowResearchAutomationStatus | undefined,
  copy: (typeof SHADOW_RESEARCH_COPY)[keyof typeof SHADOW_RESEARCH_COPY],
) {
  const selection = status?.daily_selections?.[0];
  const researchWinner = status?.daily_research_winner_candidate_id ?? null;
  const promotionWinner = status?.daily_winner_candidate_id ?? null;
  if (researchWinner) {
    const recommendation =
      selection?.integrity_status === 'verified' &&
      selection.research_recommendation?.research_winner_candidate_id ===
        researchWinner
        ? selection.research_recommendation
        : undefined;
    const stress = recommendation?.ranked_candidates?.find(
      (candidate) => candidate.candidate_id === researchWinner,
    )?.cost_stress;
    const excess = stress?.worst_excess_return;
    const stressDetail =
      recommendation?.schema_version ===
      'karkinos.ai.normalized_daily_research_recommendation.v1'
        ? copy.costStressLegacy
        : recommendation?.schema_version ===
              'karkinos.ai.normalized_daily_research_recommendation.v2' &&
            stress?.status === 'complete' &&
            typeof excess === 'number' &&
            Number.isFinite(excess)
          ? `${copy.worstCostStressExcess}: ${(excess * 100).toFixed(2)}%`
          : copy.costStressUnavailable;
    return {
      value: researchWinner,
      detail: `${copy.researchNotQualified} · ${stressDetail}`,
    };
  }
  if (promotionWinner) {
    return { value: promotionWinner, detail: copy.winnerBadge };
  }
  return {
    value: copy.noWinner,
    detail: selection
      ? `${selection.market_date} · ${selection.observed_candidate_count}/${selection.expected_candidate_count}`
      : '—',
  };
}

function verifiedDailyCandidateIds(
  status: ShadowResearchAutomationStatus | undefined,
) {
  const selections = status?.daily_selections ?? [];
  const backups = status?.daily_backups ?? [];
  const hasVerifiedBackup = (runId: string) =>
    backups.some(
      (backup) =>
        backup.run_id === runId && backup.verification_status === 'verified',
    );
  return {
    promotion: new Set(
      selections
        .filter(
          (selection) =>
            selection.status === 'winner_selected' &&
            selection.integrity_status === 'verified' &&
            hasVerifiedBackup(selection.run_id),
        )
        .map((selection) => selection.winner_candidate_id)
        .filter((candidateId): candidateId is string => Boolean(candidateId)),
    ),
    research: new Set(
      selections
        .filter(
          (selection) =>
            selection.integrity_status === 'verified' &&
            selection.research_recommendation?.status ===
              'best_available_for_further_research' &&
            selection.research_recommendation.account_qualified === false &&
            hasVerifiedBackup(selection.run_id),
        )
        .map(
          (selection) =>
            selection.research_recommendation?.research_winner_candidate_id,
        )
        .filter((candidateId): candidateId is string => Boolean(candidateId)),
    ),
  };
}

function ResearchStatusBar({
  copy,
  status,
  policy,
  providerWindow,
  locale,
}: {
  copy: (typeof SHADOW_RESEARCH_COPY)[keyof typeof SHADOW_RESEARCH_COPY];
  status: ShadowResearchAutomationStatus | undefined;
  policy: ShadowResearchPolicyInput;
  providerWindow: ShadowResearchAutomationStatus['provider_call_window'];
  locale: string;
}) {
  const zh = locale === 'zh';
  const enabled = status?.policy.enabled;
  const killSwitch = status?.kill_switch;
  const usage = status?.usage;
  const maxCalls =
    status?.policy.max_provider_calls_per_market_date ??
    policy.max_provider_calls_per_market_date;
  return (
    <div
      className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 border-b border-[var(--app-divider)] pb-3 text-xs text-[var(--app-text-secondary)]"
      data-testid="shadow-research-telemetry-hud"
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2
          id="shadow-research-title"
          className="text-sm font-semibold text-[var(--app-text)]"
        >
          {copy.title}
        </h2>
        <span className="inline-flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className={`size-1.5 rounded-full ${enabled && !killSwitch?.enabled ? 'bg-[var(--app-success-text)]' : 'bg-[var(--app-text-tertiary)]'}`}
          />
          {enabled == null ? '—' : enabled ? copy.enabled : copy.disabled}
        </span>
        {providerWindow ? (
          <span>
            {providerWindow.status === 'eligible_off_peak'
              ? zh
                ? '当前为低峰时段'
                : 'Off-peak window'
              : zh
                ? '等待调用时段'
                : 'Waiting for off-peak'}
          </span>
        ) : null}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-2 tabular-nums">
        <span>
          {zh ? '调用' : 'Calls'} {usage?.provider_calls ?? '—'} / {maxCalls}
        </span>
        <span>
          {usage
            ? usage.actual_tokens > 0
              ? `Tokens ${usage.actual_tokens.toLocaleString()}`
              : `${zh ? '预留' : 'Reserved'} Tokens ${usage.reserved_tokens.toLocaleString()}`
            : 'Tokens —'}
        </span>
        <span
          className={
            killSwitch?.enabled
              ? 'font-semibold text-[var(--app-danger-text)]'
              : ''
          }
        >
          {zh ? '全局暂停' : copy.killSwitch} ·{' '}
          {!killSwitch
            ? '—'
            : killSwitch.enabled
              ? killSwitch.reason || (zh ? '已触发' : 'On')
              : copy.clear}
        </span>
      </div>
    </div>
  );
}

export function ShadowResearchPanel() {
  const { locale } = usePreferences();
  const copy = SHADOW_RESEARCH_COPY[locale];
  const query = useShadowResearchAutomationQuery();
  const workerJobs = useShadowResearchWorkerJobsQuery();
  const promotionStates = useStrategyPromotionStatesQuery();
  const updatePolicy = useUpdateShadowResearchPolicyMutation();
  const run = useRunShadowResearchMutation();
  const approve = useApproveShadowResearchCandidateMutation();
  const approveQualification =
    useApproveShadowResearchQualificationCandidateMutation();
  const pause = usePauseShadowResearchCandidateMutation();
  const reinstate = useReinstateShadowResearchCandidateMutation();
  const [policy, setPolicy] = useState<ShadowResearchPolicyInput>(EMPTY_POLICY);
  const [policyConfirmed, setPolicyConfirmed] = useState(false);
  const [initialized, setInitialized] = useState(false);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [approvals, setApprovals] = useState<Record<string, boolean>>({});
  const [pauseNotes, setPauseNotes] = useState<Record<string, string>>({});
  const [pauseConfirmations, setPauseConfirmations] = useState<
    Record<string, boolean>
  >({});
  const [reinstateNotes, setReinstateNotes] = useState<Record<string, string>>(
    {},
  );
  const [reinstateConfirmations, setReinstateConfirmations] = useState<
    Record<string, boolean>
  >({});

  const persistedTasks = useMemo(() => {
    const tasks: Array<{ id: string; status: string }> = [];
    if (workerJobs.data?.jobs) {
      for (const job of workerJobs.data.jobs) {
        tasks.push({ id: job.job_id, status: job.status });
      }
    }
    if (query.data?.runs) {
      for (const r of query.data.runs) {
        tasks.push({ id: r.run_id, status: r.status });
      }
    }
    return tasks;
  }, [workerJobs.data?.jobs, query.data?.runs]);

  useEffect(() => {
    if (!initialized && query.data?.policy) {
      const current = query.data.policy;
      setPolicy({
        enabled: current.enabled,
        after_close_time: current.after_close_time,
        max_provider_calls_per_market_date:
          current.max_provider_calls_per_market_date,
        daily_token_budget: null,
        token_budget_mode: 'unbounded_daily',
        max_candidates_per_run: current.max_candidates_per_run,
        baseline_backtest_result_id: current.baseline_backtest_result_id,
        research_end_date: current.research_end_date ?? null,
        ...(current.simulation_validation
          ? { simulation_validation: current.simulation_validation }
          : {}),
        sealed_end_date: current.sealed_end_date ?? null,
        research_capital_mode: 'normalized_notional',
        require_complete_account_evidence: false,
        research_question: current.research_question,
        updated_by: current.updated_by,
      });
      setInitialized(true);
    }
  }, [initialized, query.data?.policy]);

  const datesValid = hasValidResearchDates(policy);

  const savePolicy = async () => {
    if (!policyConfirmed || !policy.research_question.trim() || !datesValid)
      return;
    run.reset();
    try {
      await updatePolicy.mutateAsync(policy);
      setPolicyConfirmed(false);
      setInitialized(false);
    } catch {
      // Mutation state renders the fail-closed error.
    }
  };

  const approveCandidate = async (candidate: ShadowResearchCandidate) => {
    const note = notes[candidate.candidate_id]?.trim();
    if (!note || !approvals[candidate.candidate_id]) return;
    try {
      await approve.mutateAsync({
        candidate_id: candidate.candidate_id,
        approved_by: policy.updated_by,
        notes: note,
      });
      setApprovals((current) => ({
        ...current,
        [candidate.candidate_id]: false,
      }));
      setNotes((current) => ({
        ...current,
        [candidate.candidate_id]: '',
      }));
    } catch {
      // Mutation state renders the fail-closed error.
    }
  };

  const pauseCandidate = async (candidate: ShadowResearchCandidate) => {
    const reason = pauseNotes[candidate.candidate_id]?.trim();
    if (!reason || !pauseConfirmations[candidate.candidate_id]) return;
    try {
      await pause.mutateAsync({
        candidate_id: candidate.candidate_id,
        actor: policy.updated_by,
        reason,
      });
      setPauseConfirmations((current) => ({
        ...current,
        [candidate.candidate_id]: false,
      }));
      setPauseNotes((current) => ({
        ...current,
        [candidate.candidate_id]: '',
      }));
    } catch {
      // Mutation state renders the fail-closed error.
    }
  };

  const reinstateCandidate = async (candidate: ShadowResearchCandidate) => {
    const reason = reinstateNotes[candidate.candidate_id]?.trim();
    if (!reason || !reinstateConfirmations[candidate.candidate_id]) return;
    try {
      await reinstate.mutateAsync({
        candidate_id: candidate.candidate_id,
        actor: policy.updated_by,
        reason,
      });
      setReinstateConfirmations((current) => ({
        ...current,
        [candidate.candidate_id]: false,
      }));
      setReinstateNotes((current) => ({
        ...current,
        [candidate.candidate_id]: '',
      }));
    } catch {
      // Mutation state renders the fail-closed error.
    }
  };

  const status = query.data;
  const policyDirty = status
    ? (Object.keys(policy) as Array<keyof ShadowResearchPolicyInput>).some(
        (key) =>
          JSON.stringify(policy[key] ?? null) !==
          JSON.stringify(status.policy[key] ?? null),
      )
    : false;
  const draftPolicyReady = isFiveRoundPolicy(policy);
  const persistedPolicyReady = status?.policy
    ? isFiveRoundPolicy(status.policy)
    : false;
  const providerWindow = status?.provider_call_window;
  const providerWindowEligible =
    providerWindow?.status !== 'deferred_for_provider_off_peak';
  const latestBackup = status?.daily_backups?.[0];
  const dailyOutcome = dailyResearchOutcome(status, copy);
  const verifiedCandidateIds = verifiedDailyCandidateIds(status);

  if (!status || query.isError) {
    return (
      <section
        aria-labelledby="shadow-research-title"
        className="min-w-0 py-8"
        data-evidence-kind="persisted-ai-shadow-research"
        data-testid="shadow-research-panel"
      >
        <h2
          id="shadow-research-title"
          className="app-type-section-title text-[var(--app-text)]"
        >
          {copy.title}
        </h2>
        <EvidenceState
          className="mt-4"
          kind={query.isError ? 'error' : 'loading'}
          title={query.isError ? copy.loadFailed : copy.loading}
          action={
            query.isError ? (
              <button
                className="app-button-secondary min-h-11 px-3 py-2 text-xs font-semibold"
                disabled={query.isFetching}
                onClick={() => void query.refetch()}
                type="button"
              >
                {query.isFetching ? copy.loading : copy.retry}
              </button>
            ) : undefined
          }
        />
      </section>
    );
  }

  return (
    <section
      aria-labelledby="shadow-research-title"
      className="min-w-0 space-y-4"
      data-evidence-kind="persisted-ai-shadow-research"
      data-testid="shadow-research-panel"
    >
      <ResearchStatusBar
        copy={copy}
        status={status}
        policy={policy}
        providerWindow={providerWindow}
        locale={locale}
      />

      <div className="min-w-0 space-y-8">
        <ShadowResearchCandidateWorkspace
          approvals={approvals}
          approvalError={
            approve.isError
              ? (approve.error as Error)?.message || copy.failure
              : null
          }
          candidates={status?.candidates ?? []}
          copy={copy}
          loading={query.isLoading}
          latestRunId={status?.runs[0]?.run_id ?? null}
          notes={notes}
          onApprovalChange={(update) => {
            approve.reset();
            setApprovals(update);
          }}
          onApprove={approveCandidate}
          onNoteChange={(update) => {
            approve.reset();
            setNotes(update);
          }}
          onPause={pauseCandidate}
          onPauseConfirmationChange={setPauseConfirmations}
          onPauseNoteChange={setPauseNotes}
          onReinstate={reinstateCandidate}
          onReinstateConfirmationChange={setReinstateConfirmations}
          onReinstateNoteChange={setReinstateNotes}
          pauseConfirmations={pauseConfirmations}
          pauseNotes={pauseNotes}
          reinstateConfirmations={reinstateConfirmations}
          reinstateNotes={reinstateNotes}
          reinstateError={
            reinstate.isError
              ? (reinstate.error as Error)?.message || copy.failure
              : null
          }
          pending={approve.isPending || pause.isPending || reinstate.isPending}
          promotionStates={promotionStates}
          schedulerRecord={run.isPending ? undefined : run.data}
          persistedTasks={persistedTasks}
          verifiedResearchWinnerCandidateIds={verifiedCandidateIds.research}
          verifiedWinnerCandidateIds={verifiedCandidateIds.promotion}
        />

        {/* Governance, Qualification & Automation Rail (Full Width Sequential Flow) */}
        <div className="min-w-0 space-y-6">
          <ShadowResearchQualificationReview
            approvedBy={policy.updated_by}
            copy={copy}
            locale={locale}
            onApprove={async (
              qualificationCandidateId,
              approvalNotes,
              forwardReview,
            ) => {
              await approveQualification.mutateAsync({
                qualification_candidate_id: qualificationCandidateId,
                approved_by: policy.updated_by,
                notes: approvalNotes,
                ...(forwardReview ? { forward_review: forwardReview } : {}),
              });
            }}
            pending={approveQualification.isPending}
            status={status}
          />

          <div className="grid min-w-0 gap-6 lg:grid-cols-2">
            <StrategyChampionSpotlight status={status} />
            <AutomaticPublicationPolicy updatedBy={policy.updated_by} />
          </div>

          {/* Automation diagnostics and policy configuration */}
          <ShadowResearchAutomationDisclosure
            copy={copy}
            dailyOutcome={dailyOutcome}
            datesValid={datesValid}
            draftPolicyReady={draftPolicyReady}
            hasError={Boolean(
              query.isError ||
              updatePolicy.isError ||
              run.isError ||
              approve.isError ||
              approveQualification.isError ||
              pause.isError ||
              reinstate.isError ||
              promotionStates.isError,
            )}
            latestBackup={latestBackup}
            locale={locale}
            onRun={() => run.mutate()}
            onSavePolicy={() => void savePolicy()}
            persistedPolicyReady={persistedPolicyReady}
            policy={policy}
            policyConfirmed={policyConfirmed}
            policyDirty={policyDirty}
            providerWindow={providerWindow}
            providerWindowEligible={providerWindowEligible}
            runPending={run.isPending}
            runReceipt={run.isPending ? undefined : run.data}
            setPolicy={(update) => {
              run.reset();
              setPolicy(update);
              setPolicyConfirmed(false);
            }}
            setPolicyConfirmed={setPolicyConfirmed}
            status={status}
            updatePolicyPending={updatePolicy.isPending}
            updatePolicySuccess={Boolean(
              updatePolicy.isSuccess && !policyDirty,
            )}
          />
        </div>
      </div>
    </section>
  );
}
