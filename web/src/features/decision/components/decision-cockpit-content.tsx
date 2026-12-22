import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { StatusBadge, WorkspaceHeader } from '../../../shared/ui/workbench';
import { formatCurrency } from '../../../shared/format';
import { formatPublicStatus } from '../../../shared/public-labels';
import { formatPublicCode } from '../../../shared/public-labels';
import { DecisionQualityPanel } from './decision-quality-panel';
import { tradingPlanConclusionLabel } from './decision-trading-plan-model';
import { AutomationCockpitPanel } from './automation-cockpit-panel';
import { screeningIncomplete, screeningSummary } from './buy-screening';
import { DailyTradingPlanPanel } from './daily-trading-plan-panel';
import {
  DecisionNextActionGuidePanel,
  DecisionSummaryCollapsedPanel,
  DecisionWorkflowPanel,
} from './decision-workflow-panels';
import { SignalQueuePanel } from './decision-signal-queue-panel';
import {
  AccountTruthGateTile,
  DecisionLanePanel,
  LaneStatusTile,
  StrategyAttributionGateTile,
  SummaryTile,
} from './decision-lane-panels';
import type { DecisionCockpitWorkspaceModel } from './use-decision-cockpit-workspace';
import { DecisionGateMatrixSection } from './decision-gate-matrix-section';
import { DailyDecisionReportPanel } from './daily-decision-report-panel';

const generationLabels = {
  zh: {
    not_generated: '今日候选尚未生成',
    missed_window: '今日生成窗口已错过',
    running: '今日候选生成中',
    claim_unresolved: '今日生成状态未确认',
    unlinked_daily_evidence: '今日有未绑定的最终报告',
    failed_closed: '今日候选生成失败',
    completed_no_signal: '今日扫描完成 · 无策略信号',
    completed_with_candidates: '今日正式候选已生成',
    blocked: '今日候选被证据或账户条件阻断',
    unavailable: '今日生成证据不可用',
  },
  en: {
    not_generated: 'Today’s candidates have not been generated',
    missed_window: 'Today’s generation window was missed',
    running: 'Today’s candidates are generating',
    claim_unresolved: 'Today’s generation state is unresolved',
    unlinked_daily_evidence: 'Today has unlinked final evidence',
    failed_closed: 'Today’s candidate generation failed',
    completed_no_signal: 'Today’s scan completed with no strategy signal',
    completed_with_candidates: 'Today’s formal candidates are ready',
    blocked: 'Today’s candidates are blocked by evidence or account limits',
    unavailable: 'Today’s generation evidence is unavailable',
  },
} as const;

export function DecisionCockpitContent({
  model,
}: {
  model: DecisionCockpitWorkspaceModel;
}) {
  const {
    copy,
    labels,
    locale,
    today,
    intraday,
    tradingPlan,
    operationsToday,
    runPaperShadow,
    signalActions,
    signalJournal,
    summaryExpanded,
    setSummaryExpanded,
    gateMatrixExpanded,
    setGateMatrixExpanded,
    lanes,
    denseCandidateCount,
    collapseDecisionEvidence,
    gateItems,
    allDecisionGatesPass,
    decisionGateAttentionCount,
    idleTradingPlan,
  } = model;
  const [qualityOpen, setQualityOpen] = useState(false);
  const generation = today.data?.generation;
  const plan = tradingPlan.data;
  const screening = plan?.buy_screening ?? plan?.ticket_review?.buy_screening;
  const showScreeningGap =
    !model.reviewMismatch &&
    !tradingPlan.isError &&
    generation?.status === 'completed_with_candidates' &&
    generation.run_date === plan?.plan_date &&
    !!generation.scan_run_id &&
    generation.scan_run_id ===
      plan?.account_action_recommendation?.promoted_scan?.run_id &&
    screeningIncomplete(screening);
  const tradingPlanPanel = (
    <DailyTradingPlanPanel
      plan={tradingPlan.data}
      reviewMismatch={model.reviewMismatch}
      candidates={today.data?.candidates ?? []}
      operationsToday={operationsToday.data}
      loading={tradingPlan.isLoading}
      error={tradingPlan.isError}
      onRunPaperShadow={() => runPaperShadow.mutate()}
      paperShadowRunPending={runPaperShadow.isPending}
      paperShadowRunError={runPaperShadow.isError}
    />
  );
  const currentSignalActions = (signalActions.data ?? []).filter(
    (action) => action.timestamp.slice(0, 10) === today.data?.decision_date,
  );
  return (
    <section
      className="app-workbench-route"
      data-workbench-route="decision"
      data-workbench-width="wide"
    >
      <WorkspaceHeader
        eyebrow={labels.kicker}
        title={labels.title}
        context={
          today.data
            ? `${today.data.decision_date} · ${formatPublicStatus(
                today.data.decision,
                locale,
              )}`
            : undefined
        }
      />

      {generation ? (
        <div
          data-testid="decision-daily-generation-status"
          className="flex min-w-0 flex-wrap items-center gap-2 border-b border-[var(--app-divider)] pb-3 text-xs"
        >
          <StatusBadge
            tone={
              generation.status === 'completed_with_candidates'
                ? showScreeningGap
                  ? 'warning'
                  : 'success'
                : generation.status === 'completed_no_signal'
                  ? 'neutral'
                  : 'warning'
            }
          >
            {generationLabels[locale][generation.status]}
          </StatusBadge>
          <span className="text-[var(--app-text-secondary)]">
            {generation.run_date}
            {generation.failure_code
              ? ` · ${formatPublicCode(generation.failure_code, locale)}`
              : ''}
          </span>
          {showScreeningGap && (
            <span className="font-medium text-[var(--app-warning-text)] [overflow-wrap:anywhere]">
              {screeningSummary(screening, locale)}
            </span>
          )}
        </div>
      ) : null}

      {intraday.isLoading || intraday.isError ? (
        <div
          role="status"
          data-testid="decision-intraday-state"
          className="flex min-w-0 items-center gap-2 border-y border-[var(--app-divider)] px-3 py-2 text-xs text-[var(--app-text-secondary)]"
        >
          <StatusBadge tone={intraday.isError ? 'warning' : 'neutral'}>
            {intraday.isError ? copy.states.error : copy.states.loading}
          </StatusBadge>
          <span>
            {intraday.isError
              ? labels.intradayErrorDetail
              : labels.intradayLoadingDetail}
          </span>
        </div>
      ) : null}

      <DecisionNextActionGuidePanel lanes={lanes} />

      <DecisionGateMatrixSection
        gateItems={gateItems}
        allDecisionGatesPass={allDecisionGatesPass}
        decisionGateAttentionCount={decisionGateAttentionCount}
        expanded={gateMatrixExpanded}
        onToggle={() => setGateMatrixExpanded((current) => !current)}
      />

      <SignalQueuePanel
        actions={currentSignalActions}
        journal={signalJournal.data ?? []}
        dailyGeneration={today.data?.generation}
        decisionDate={today.data?.decision_date}
        loading={signalActions.isLoading || signalJournal.isLoading}
        error={signalActions.isError || signalJournal.isError}
      />

      {idleTradingPlan ? (
        <details
          className="group min-w-0 rounded-[var(--app-radius-surface)] border border-[var(--app-divider)] bg-[var(--app-surface)] px-3 sm:px-4"
          data-testid="decision-daily-trading-plan-disclosure"
        >
          <summary className="flex min-h-16 cursor-pointer list-none items-start justify-between gap-4 py-3 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
            <span className="min-w-0">
              <span className="block text-sm font-semibold text-[var(--app-text)]">
                {labels.tradingPlanTitle}
              </span>
              <span className="mt-0.5 block text-xs leading-5 text-[var(--app-text-secondary)]">
                {labels.tradingPlanCounts(
                  idleTradingPlan.candidate_pool_count,
                  idleTradingPlan.order_intent_count,
                  idleTradingPlan.blocked_count,
                )}
              </span>
            </span>
            <span className="flex shrink-0 items-center gap-2">
              <StatusBadge
                tone={idleTradingPlan.blocked_count > 0 ? 'warning' : 'neutral'}
              >
                {tradingPlanConclusionLabel(
                  idleTradingPlan.conclusion_status,
                  labels,
                )}
              </StatusBadge>
              <ChevronDown
                aria-hidden="true"
                className="h-4 w-4 text-[var(--app-text-secondary)] transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] group-open:rotate-180 motion-reduce:transition-none"
              />
            </span>
          </summary>
          <div className="border-t border-[var(--app-divider)] py-4 [&>[data-testid]]:border-y-0 [&>[data-testid]]:py-0 [&>[data-testid]>:first-child]:hidden">
            {tradingPlanPanel}
          </div>
        </details>
      ) : (
        tradingPlanPanel
      )}

      <details
        className="group min-w-0 rounded-[var(--app-radius-surface)] border border-[var(--app-divider)] bg-[var(--app-surface)] px-3 sm:px-4"
        data-testid="decision-quality-disclosure"
        onToggle={(e) => setQualityOpen(e.currentTarget.open)}
      >
        <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-4 py-2.5 text-sm font-semibold text-[var(--app-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
          <span>
            {locale === 'zh' ? '决策证据登记' : 'Decision evidence register'}
          </span>
          <ChevronDown
            aria-hidden="true"
            className="h-4 w-4 text-[var(--app-text-secondary)] transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] group-open:rotate-180 motion-reduce:transition-none"
          />
        </summary>
        <div className="border-t border-[var(--app-divider)] py-4">
          {qualityOpen && <DecisionQualityPanel />}
        </div>
      </details>

      <DecisionHistoryDisclosure locale={locale} />

      <DecisionAutomationDisclosure model={model} />

      <details
        className="group min-w-0 rounded-[var(--app-radius-surface)] border border-[var(--app-divider)] bg-[var(--app-surface)] px-3 sm:px-4"
        data-testid="decision-supporting-details"
      >
        <summary className="flex min-h-14 cursor-pointer list-none items-center justify-between gap-4 py-3 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
          <span className="min-w-0">
            <span className="app-type-section-title block text-[var(--app-text)]">
              {locale === 'zh'
                ? '通道与状态明细'
                : 'Channel and status details'}
            </span>
          </span>
          <span className="flex shrink-0 items-center gap-2 text-xs text-[var(--app-text-tertiary)]">
            <span>
              {locale === 'zh'
                ? ['候选池 ', denseCandidateCount].join('')
                : [denseCandidateCount, ' candidates'].join('')}
            </span>
            <ChevronDown
              aria-hidden="true"
              className="size-4 transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] group-open:rotate-180 motion-reduce:transition-none"
            />
          </span>
        </summary>
        <div className="space-y-4 border-t border-[var(--app-divider)] py-4">
          <DecisionWorkflowPanel lanes={lanes} />

          {collapseDecisionEvidence && !summaryExpanded ? (
            <DecisionSummaryCollapsedPanel
              candidateCount={denseCandidateCount}
              onExpand={() => setSummaryExpanded(true)}
            />
          ) : (
            <div
              data-testid="decision-summary-grid"
              className="min-w-0 border-y border-[var(--app-divider)]"
            >
              {lanes.map((lane) => (
                <LaneStatusTile key={lane.lane} lane={lane} />
              ))}
              {lanes.map((lane) => (
                <AccountTruthGateTile
                  key={`${lane.lane}-account-truth`}
                  lane={lane}
                />
              ))}
              {lanes.map((lane) => (
                <StrategyAttributionGateTile
                  key={`${lane.lane}-strategy-attribution`}
                  lane={lane}
                />
              ))}
              <SummaryTile
                label={labels.marketHealth}
                value={`${labels.marketHealth}: ${formatPublicStatus(
                  today.data?.summary.market_data?.source_health ?? '--',
                  locale,
                )}`}
                detail={labels.quotesDetail(
                  today.data?.summary.market_data?.live_quote_count ?? 0,
                  today.data?.summary.market_data?.stale_quote_count ?? 0,
                )}
              />
              <SummaryTile
                label={labels.portfolio}
                value={`${labels.portfolioEquity}: ${formatCurrency(
                  today.data?.summary.portfolio?.total_equity,
                )}`}
                detail={labels.positionCount(
                  today.data?.summary.portfolio?.position_count ?? 0,
                )}
              />
            </div>
          )}

          <div
            data-testid="decision-lane-grid"
            className="grid min-w-0 gap-5 xl:grid-cols-2"
          >
            {lanes.map((lane) => (
              <DecisionLanePanel key={lane.lane} lane={lane} />
            ))}
          </div>
        </div>
      </details>
    </section>
  );
}

function DecisionAutomationDisclosure({
  model,
}: {
  model: DecisionCockpitWorkspaceModel;
}) {
  const {
    locale,
    automationCockpit,
    brokerGatewayStatus,
    brokerConnectorHealth,
    brokerAccountFacts,
    brokerFills,
    brokerOrderQuery,
    executionReconciliationRuns,
    executionReconciliationRunDetail,
  } = model;

  return (
    <details
      className="group min-w-0 rounded-[var(--app-radius-surface)] border border-[var(--app-divider)] bg-[var(--app-surface)] px-3 sm:px-4"
      data-testid="decision-automation-disclosure"
      onToggle={(e) => model.setAutomationOpen(e.currentTarget.open)}
    >
      <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-4 py-2.5 text-sm font-semibold text-[var(--app-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
        <span>
          {locale === 'zh'
            ? '自动化与受控执行证据'
            : 'Automation and controlled execution evidence'}
        </span>
        <ChevronDown
          aria-hidden="true"
          className="h-4 w-4 text-[var(--app-text-secondary)] transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] group-open:rotate-180 motion-reduce:transition-none"
        />
      </summary>
      <div className="py-4">
        <AutomationCockpitPanel
          cockpit={automationCockpit.data}
          brokerGatewayStatus={brokerGatewayStatus.data}
          brokerConnectorHealth={brokerConnectorHealth.data}
          brokerConnectorHealthLoading={brokerConnectorHealth.isLoading}
          brokerConnectorHealthError={brokerConnectorHealth.isError}
          brokerAccountFacts={brokerAccountFacts.data}
          brokerAccountFactsLoading={brokerAccountFacts.isLoading}
          brokerAccountFactsError={brokerAccountFacts.isError}
          brokerFills={brokerFills.data}
          brokerFillsLoading={brokerFills.isLoading}
          brokerFillsError={brokerFills.isError}
          brokerOrderQuery={brokerOrderQuery.data}
          brokerOrderQueryLoading={brokerOrderQuery.isLoading}
          brokerOrderQueryError={brokerOrderQuery.isError}
          executionReconciliationRuns={executionReconciliationRuns.data}
          executionReconciliationRunDetail={
            executionReconciliationRunDetail.data
          }
          executionReconciliationLoading={executionReconciliationRuns.isLoading}
          executionReconciliationError={
            executionReconciliationRuns.isError ||
            executionReconciliationRunDetail.isError
          }
          brokerGatewayLoading={brokerGatewayStatus.isLoading}
          brokerGatewayError={brokerGatewayStatus.isError}
          loading={automationCockpit.isLoading}
          error={automationCockpit.isError}
        />
      </div>
    </details>
  );
}

export function DecisionHistoryDisclosure({ locale }: { locale: 'zh' | 'en' }) {
  const [reportsOpen, setReportsOpen] = useState(false);
  return (
    <details
      className="group min-w-0 rounded-[var(--app-radius-surface)] border border-[var(--app-divider)] bg-[var(--app-surface)] px-3 sm:px-4"
      data-testid="decision-daily-reports-disclosure"
      onToggle={(e) => setReportsOpen(e.currentTarget.open)}
    >
      <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-4 py-2.5 text-sm font-semibold text-[var(--app-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
        <span>
          {locale === 'zh'
            ? '每日决策记录与复盘'
            : 'Daily decision history and review'}
        </span>
        <ChevronDown
          aria-hidden="true"
          className="h-4 w-4 text-[var(--app-text-secondary)] transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] group-open:rotate-180 motion-reduce:transition-none"
        />
      </summary>
      <div className="border-t border-[var(--app-divider)] py-4">
        {reportsOpen && <DailyDecisionReportPanel locale={locale} />}
      </div>
    </details>
  );
}
