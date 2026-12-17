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
  useDailyTradingPlanQuery,
  useIntradayDecisionQuery,
  useSignalActionsQuery,
  useSignalJournalQuery,
  useTodayDecisionQuery,
  type DecisionResponse,
  type DailyTradingPlanResponse,
} from '../api';
import { primaryExecutionReconciliationItemForRun } from './decision-execution-evidence-model';
import { decisionGateMatrixItems } from './decision-gate-model';
import { usePlanReview } from './decision-trading-plan-model';

function dailyLaneForReview(
  lane: DecisionResponse,
  plan?: DailyTradingPlanResponse,
) {
  const intents =
    plan && plan.plan_date === lane.decision_date ? plan.order_intents : [];
  const candidates = lane.candidates.map((candidate) => {
    if (
      candidate.manual_confirmation_status !==
        'ready_for_manual_confirmation' ||
      (candidate.action_id != null &&
        intents.some(
          (intent) =>
            intent.action_id === candidate.action_id &&
            intent.symbol === candidate.symbol &&
            intent.side === candidate.action &&
            intent.submission_status === 'manual_confirmation_required',
        ))
    )
      return candidate;
    return { ...candidate, manual_confirmation_status: 'blocked' };
  });
  const count = candidates.filter(
    (candidate) =>
      candidate.manual_confirmation_status === 'ready_for_manual_confirmation',
  ).length;
  return {
    ...lane,
    candidates,
    summary: {
      ...lane.summary,
      ready_for_manual_confirmation_count: count,
      workflow_tasks: lane.summary.workflow_tasks?.filter(
        (task) => count > 0 || task.id !== 'manual_confirmation',
      ),
    },
  };
}

export function useDecisionCockpitWorkspace() {
  const copy = useCopy();
  const labels = copy.decision;
  const { locale } = usePreferences();
  const today = useTodayDecisionQuery();
  const primaryDecisionReady = Boolean(today.data);
  const intraday = useIntradayDecisionQuery(primaryDecisionReady);
  const tradingPlan = useDailyTradingPlanQuery(primaryDecisionReady);
  const { ready } = usePlanReview(tradingPlan.data);
  const reviewPlan =
    ready && !tradingPlan.isError ? tradingPlan.data : undefined;
  const operationsToday = useOperationsTodayQuery(primaryDecisionReady);
  const automationCockpit = useAutomationCockpitQuery(primaryDecisionReady);
  const brokerGatewayStatus = useBrokerGatewayStatusQuery(primaryDecisionReady);
  const brokerConnectorHealth =
    useBrokerConnectorHealthQuery(primaryDecisionReady);
  const brokerAccountFacts =
    useBrokerGatewayAccountFactsQuery(primaryDecisionReady);
  const brokerFills = useBrokerGatewayFillsQuery(primaryDecisionReady);
  const executionReconciliationRuns =
    useExecutionReconciliationRunsQuery(primaryDecisionReady);
  const latestExecutionReconciliationRunId =
    executionReconciliationRuns.data?.[0]?.run_id;
  const executionReconciliationRunDetail =
    useExecutionReconciliationRunDetailQuery(
      latestExecutionReconciliationRunId,
    );
  const latestExecutionReconciliationRun =
    executionReconciliationRunDetail.data ??
    executionReconciliationRuns.data?.[0];
  const primaryExecutionReconciliationItem =
    primaryExecutionReconciliationItemForRun(latestExecutionReconciliationRun);
  const brokerOrderQuery = useBrokerGatewayOrderQuery(
    primaryExecutionReconciliationItem?.order_id,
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
  const error = today.data ? null : today.error;
  const lanes = useMemo(
    () =>
      [
        today.data && dailyLaneForReview(today.data, reviewPlan),
        intraday.data,
      ].filter((item): item is DecisionResponse => Boolean(item)),
    [intraday.data, today.data, reviewPlan],
  );
  const denseCandidateCount = useMemo(
    () =>
      lanes.reduce((total, lane) => total + lane.summary.candidate_count, 0),
    [lanes],
  );
  const collapseDecisionEvidence = denseCandidateCount > 0;
  const gateItems = useMemo(
    () => decisionGateMatrixItems(today.data, labels, locale),
    [labels, locale, today.data],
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
    intraday,
    tradingPlan,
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
