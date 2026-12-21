import { useEffect, useMemo, useState } from 'react';
import { useCopy } from '../../../shared/i18n/context';
import { usePreferences } from '../../../shared/preferences/context';
import { registerInstrumentDisplayNames } from '../../../shared/instrument-display';
import {
  useAutomationCockpitQuery,
  useBrokerConnectorHealthQuery,
  useBrokerGatewayAccountFactsQuery,
  useBrokerGatewayFillsQuery,
  useBrokerGatewayOrderQuery,
  useBrokerGatewayStatusQuery,
  useExecutionReconciliationRunDetailQuery,
  useExecutionReconciliationRunsQuery,
  useOperationsTodayQuery,
  useRunPaperShadowMutation,
} from '../decision-feature-boundary';
import {
  usePublishedTicketsQuery,
  useIntradayDecisionQuery,
  useSignalActionsQuery,
  useSignalJournalQuery,
  useDecisionReviewQuery,
  type DecisionResponse,
  type DailyTradingPlanResponse,
} from '../api';
import { primaryExecutionReconciliationItemForRun } from './decision-execution-evidence-model';
import { decisionGateMatrixItems } from './decision-gate-model';
import { publishedTicket } from './ticket-review';
import { usePlanReview } from './decision-trading-plan-model';

function reviewedActionIds(
  lane: DecisionResponse | undefined,
  plan: DailyTradingPlanResponse | undefined,
) {
  const ids = new Set<number>();
  if (!lane || !plan || plan.plan_date !== lane.decision_date) return ids;
  if (
    lane.generation?.scan_run_id &&
    lane.generation.scan_run_id !==
      plan.account_action_recommendation?.promoted_scan?.run_id
  )
    return ids;
  for (const intent of plan.order_intents) {
    if (
      intent.submission_status !== 'manual_confirmation_required' ||
      intent.action_id == null ||
      !(intent.estimated_quantity > 0)
    )
      continue;
    const matches = lane.candidates.filter(
      (candidate) =>
        candidate.action_id === intent.action_id &&
        candidate.symbol === intent.symbol &&
        candidate.action === intent.side &&
        candidate.asset_class === intent.asset_class &&
        (lane.review_stage === 'screening'
          ? candidate.manual_confirmation_status === 'awaiting_plan_review' &&
            candidate.allocation_quantity === intent.estimated_quantity
          : candidate.manual_confirmation_status ===
            'ready_for_manual_confirmation'),
    );
    if (matches.length === 1) ids.add(intent.action_id);
  }
  return ids;
}

function dailyLaneForReview(
  lane: DecisionResponse,
  ids: ReadonlySet<number>,
  pending: boolean,
) {
  const candidates = lane.candidates.map((candidate) => {
    const status = candidate.manual_confirmation_status;
    if (
      status !== 'awaiting_plan_review' &&
      status !== 'ready_for_manual_confirmation'
    )
      return candidate;
    const ready = candidate.action_id != null && ids.has(candidate.action_id);
    const current = ready
      ? 'ready_for_manual_confirmation'
      : status === 'awaiting_plan_review' && pending
        ? status
        : 'blocked';
    return {
      ...candidate,
      manual_confirmation_status: current,
      evidence: {
        ...candidate.evidence,
        manual_confirmation: {
          ...candidate.evidence.manual_confirmation,
          status: current,
          reason:
            current === status
              ? candidate.evidence.manual_confirmation?.reason
              : null,
        },
      },
    };
  });
  const count = candidates.filter(
    (candidate) =>
      candidate.manual_confirmation_status === 'ready_for_manual_confirmation',
  ).length;
  const tasks = (lane.summary.workflow_tasks ?? []).filter(
    (task) =>
      count > 0 ||
      task.id !== 'manual_confirmation' ||
      task.status !== 'review_required',
  );
  if (count && !tasks.some((task) => task.id === 'manual_confirmation')) {
    tasks.push({
      id: 'manual_confirmation',
      priority: 60,
      status: 'review_required',
      required_actions: ['manual_confirm_candidate_actions'],
      blocking_reasons: [],
    });
  }
  return {
    ...lane,
    requires_manual_confirmation: count > 0,
    candidates,
    summary: {
      ...lane.summary,
      ready_for_manual_confirmation_count: count,
      workflow_tasks: tasks,
    },
  };
}

export function useDecisionCockpitWorkspace() {
  const copy = useCopy();
  const labels = copy.decision;
  const { locale } = usePreferences();
  const publication = usePublishedTicketsQuery(true);
  const ticket = publication.isError ? null : publishedTicket(publication.data);
  const today = useDecisionReviewQuery();
  const primaryDecisionReady = Boolean(today.data);
  const intraday = useIntradayDecisionQuery(primaryDecisionReady);
  const tradingPlan = {
    data: today.data?.trading_plan,
    isLoading: today.isLoading,
    isError: today.isError,
  };
  const { ready } = usePlanReview(tradingPlan.data);
  const reviewPlan =
    ready && !tradingPlan.isError ? tradingPlan.data : undefined;
  const ids = useMemo(
    () => reviewedActionIds(today.data, reviewPlan),
    [today.data, reviewPlan],
  );
  // Publication can advance while the previous plan is still cached.
  const publicationChanged = Boolean(
    today.data &&
    !publication.isError &&
    ((publication.data?.decision_date &&
      publication.data.decision_date !== today.data.decision_date) ||
      (ticket &&
        (ticket.scan_run_id !==
          tradingPlan.data?.account_action_recommendation?.promoted_scan
            ?.run_id ||
          ticket.published_at !==
            tradingPlan.data?.ticket_review?.published_at))),
  );
  const reviewMismatch = Boolean(
    publicationChanged ||
    (reviewPlan &&
      today.data?.review_stage === 'screening' &&
      ids.size !== reviewPlan.manual_ready_count),
  );
  const operationsToday = useOperationsTodayQuery(primaryDecisionReady);
  const [automationOpen, setAutomationOpen] = useState(false);
  const automationCockpit = useAutomationCockpitQuery(automationOpen);
  const brokerGatewayStatus = useBrokerGatewayStatusQuery(automationOpen);
  const brokerConnectorHealth = useBrokerConnectorHealthQuery(automationOpen);
  const brokerAccountFacts = useBrokerGatewayAccountFactsQuery(automationOpen);
  const brokerFills = useBrokerGatewayFillsQuery(automationOpen);
  const executionReconciliationRuns =
    useExecutionReconciliationRunsQuery(automationOpen);
  const latestExecutionReconciliationRunId =
    executionReconciliationRuns.data?.[0]?.run_id;
  const executionReconciliationRunDetail =
    useExecutionReconciliationRunDetailQuery(
      automationOpen ? latestExecutionReconciliationRunId : undefined,
    );
  const latestExecutionReconciliationRun =
    executionReconciliationRunDetail.data ??
    executionReconciliationRuns.data?.[0];
  const primaryExecutionReconciliationItem =
    primaryExecutionReconciliationItemForRun(latestExecutionReconciliationRun);
  const brokerOrderQuery = useBrokerGatewayOrderQuery(
    automationOpen ? primaryExecutionReconciliationItem?.order_id : undefined,
  );
  const runPaperShadow = useRunPaperShadowMutation();
  const signalActions = useSignalActionsQuery(primaryDecisionReady);
  const signalJournal = useSignalJournalQuery(primaryDecisionReady);
  const [summaryExpanded, setSummaryExpanded] = useState(false);
  const [gateMatrixExpanded, setGateMatrixExpanded] = useState(false);

  useEffect(() => {
    if (today.data?.candidates) {
      registerInstrumentDisplayNames(today.data.candidates);
    }
    if (tradingPlan.data?.order_intents) {
      registerInstrumentDisplayNames(tradingPlan.data.order_intents);
    }
    if (signalActions.data) {
      registerInstrumentDisplayNames(signalActions.data);
    }
    if (signalJournal.data) {
      registerInstrumentDisplayNames(signalJournal.data.map((j) => j.signal));
    }
  }, [
    today.data?.candidates,
    tradingPlan.data?.order_intents,
    signalActions.data,
    signalJournal.data,
  ]);
  const loading = !today.data && today.isLoading;
  const error = today.data && !publicationChanged ? null : today.error;
  const lanes = useMemo(
    () =>
      [
        today.data &&
          dailyLaneForReview(
            today.data,
            reviewMismatch ? new Set<number>() : ids,
            tradingPlan.isLoading,
          ),
        intraday.data,
      ].filter((item): item is DecisionResponse => Boolean(item)),
    [intraday.data, today.data, ids, reviewMismatch, tradingPlan.isLoading],
  );
  const denseCandidateCount = useMemo(
    () =>
      lanes.reduce((total, lane) => total + lane.summary.candidate_count, 0),
    [lanes],
  );
  const collapseDecisionEvidence = denseCandidateCount > 0;
  const daily = lanes.find((lane) => lane.lane === 'daily');
  const gateItems = useMemo(
    () => decisionGateMatrixItems(daily, labels, locale),
    [labels, locale, daily],
  );
  const allDecisionGatesPass =
    gateItems.length > 0 && gateItems.every((item) => item.state === 'pass');
  const decisionGateAttentionCount = gateItems.filter(
    (item) => item.state !== 'pass',
  ).length;
  const idleTradingPlan =
    !tradingPlan.isLoading &&
    !tradingPlan.isError &&
    tradingPlan.data?.order_intent_count === 0 &&
    tradingPlan.data.candidate_pool_count === 0
      ? tradingPlan.data
      : null;
  return {
    copy,
    labels,
    locale,
    today,
    ticket,
    publicationChanged,
    setAutomationOpen,
    intraday,
    tradingPlan,
    reviewMismatch,
    operationsToday,
    automationCockpit,
    brokerGatewayStatus,
    brokerConnectorHealth,
    brokerAccountFacts,
    brokerFills,
    executionReconciliationRuns,
    executionReconciliationRunDetail,
    brokerOrderQuery,
    runPaperShadow,
    signalActions,
    signalJournal,
    summaryExpanded,
    setSummaryExpanded,
    gateMatrixExpanded,
    setGateMatrixExpanded,
    loading,
    error,
    lanes,
    denseCandidateCount,
    collapseDecisionEvidence,
    gateItems,
    allDecisionGatesPass,
    decisionGateAttentionCount,
    idleTradingPlan,
  };
}

export type DecisionCockpitWorkspaceModel = ReturnType<
  typeof useDecisionCockpitWorkspace
>;
