import { formatDate } from '../../../shared/format';
import { useCopy } from '../../../shared/i18n/context';
import { usePreferences } from '../../../shared/preferences/context';
import {
  ExceptionBoundary,
  SectionHeader,
  StatusBadge,
} from '../../../shared/ui/workbench';
import { handleClientNavigation } from '../../../shared/routing/client-navigate';
import {
  quoteTime,
  usePlanReview,
  BuyScreeningNotice,
  screeningIncomplete,
  MorningTicketReview,
  NotificationChannel,
} from '../overview-feature-boundary';
import type {
  AccountStateResponse,
  DailyTradingPlanResponse,
  PublishedTicketSummary,
  ResearchSimulationPreview,
} from '../overview-feature-boundary';
import { overviewReview, reviewNotices } from '../model/overview-page-model';
import { OverviewResearchSimulationPreview } from './overview-research-simulation-preview';
import {
  RecommendationActionItem,
  recommendationColumns,
  type PresentationLevel,
} from './overview-recommendation-action';
import {
  SavedHistoricalComparison,
  forwardObservationLabel,
} from './overview-research-comparison';

type QueryState<T> = {
  data?: T;
  isLoading: boolean;
  isError: boolean;
};

function fallbackPresentationLevel(
  recommendation:
    DailyTradingPlanResponse['account_action_recommendation'] | undefined,
): PresentationLevel {
  switch (recommendation?.status) {
    case 'manual_review_required':
      return 'manual_review';
    case 'no_action':
      return 'no_action';
    case 'blocked':
      return 'blocked';
    case 'paper_shadow_required':
      return 'signal';
    case 'unavailable':
    default:
      return 'unavailable';
  }
}

function isMissingPromotedStrategy(
  recommendation:
    DailyTradingPlanResponse['account_action_recommendation'] | undefined,
): boolean {
  if (!recommendation) return false;
  return Boolean(
    recommendation.presentation?.configuration_blockers?.includes(
      'promoted_strategy_not_configured',
    ) ||
    recommendation.presentation?.configuration_blockers?.includes(
      'promoted_daily_candidate_strategy_missing',
    ) ||
    recommendation.reason_codes.includes(
      'promoted_daily_candidate_strategy_missing',
    ),
  );
}

function indicatorTone(
  plan: DailyTradingPlanResponse,
): 'success' | 'warning' | 'info' | 'neutral' {
  const recommendation = plan.account_action_recommendation;
  if (!recommendation) return 'neutral';
  if (isMissingPromotedStrategy(recommendation)) {
    return 'neutral';
  }
  switch (recommendation.status) {
    case 'no_action':
      return 'success';
    case 'paper_shadow_required':
      return 'info';
    case 'manual_review_required':
      return 'warning';
    case 'blocked':
    case 'unavailable':
    default:
      return 'neutral';
  }
}

function indicatorDotClass(tone: 'success' | 'warning' | 'info' | 'neutral') {
  switch (tone) {
    case 'success':
      return 'bg-[var(--app-success-indicator)]';
    case 'warning':
      return 'bg-[var(--app-warning-indicator)]';
    case 'info':
      return 'bg-[var(--app-info-indicator)]';
    case 'neutral':
    default:
      return 'bg-[var(--app-text-tertiary)]';
  }
}

function recommendationHeading(
  plan: DailyTradingPlanResponse,
  copy: ReturnType<typeof useCopy>,
) {
  const recommendation = plan.account_action_recommendation;
  const dashboard = copy.overview.dashboard;
  if (!recommendation) return dashboard.accountRecommendationUnavailable;
  if (isMissingPromotedStrategy(recommendation)) {
    return dashboard.strategyRecommendationConfigurationRequired;
  }
  switch (recommendation.status) {
    case 'no_action':
      return dashboard.accountRecommendationNoAction;
    case 'paper_shadow_required':
      return dashboard.accountRecommendationPaperShadow;
    case 'blocked':
      return dashboard.accountRecommendationBlocked;
    case 'manual_review_required':
      return dashboard.tradingPlanManualReady(recommendation.actions.length);
    case 'unavailable':
    default:
      return dashboard.accountRecommendationUnavailable;
  }
}

function statusLabel(
  level: PresentationLevel,
  dashboard: ReturnType<typeof useCopy>['overview']['dashboard'],
) {
  if (level === 'manual_review') return dashboard.strategyRecommendationReview;
  if (level === 'portfolio_preview') {
    return dashboard.strategyRecommendationPortfolioPreview;
  }
  return dashboard.strategyRecommendationSignal;
}

function statusTone(level: PresentationLevel) {
  if (level === 'manual_review') return 'warning' as const;
  if (level === 'portfolio_preview') return 'info' as const;
  return 'neutral' as const;
}

function HistoricalComparisonDetails({
  comparison,
  locale,
}: {
  comparison: NonNullable<
    DailyTradingPlanResponse['historical_research_comparison']
  >;
  locale: 'en' | 'zh';
}) {
  return (
    <details
      data-testid="overview-historical-research-comparison"
      className="mt-3 rounded-xl border border-[var(--app-divider)] bg-[var(--app-surface-raised)]/40 px-4 py-3 app-type-compact text-[var(--app-text-secondary)]"
    >
      <summary className="cursor-pointer font-semibold text-[var(--app-text)]">
        {locale === 'zh'
          ? '历史研究对比 · Gen7 与候选策略'
          : 'Historical research · Gen7 and candidate'}
      </summary>
      <div className="mt-3 space-y-2">
        <p>
          {locale === 'zh'
            ? '已保存的研究事实；账户建议资格、前向观测和人工确认分别核验。'
            : 'Saved research facts; account recommendation eligibility, forward observation and human confirmation are assessed separately.'}
        </p>
        <SavedHistoricalComparison
          comparison={comparison}
          locale={locale}
          testId="overview-historical-research-results"
        />
        <a
          href={`/backtest?id=${comparison.source_result_id}`}
          onClick={(event) =>
            handleClientNavigation(
              event,
              `/backtest?id=${comparison.source_result_id}`,
            )
          }
          className="inline-block font-semibold text-[var(--app-accent)] hover:underline"
        >
          {locale === 'zh' ? '公式来源' : 'Formula source'} #
          {comparison.source_result_id}
        </a>
        <div
          data-testid="overview-historical-forward-state"
          className="space-y-1"
        >
          <p className="font-semibold">
            {locale === 'zh'
              ? '前向观测（独立）'
              : 'Forward observation (separate)'}
          </p>
          {(
            [
              ['Gen7', comparison.forward.baseline],
              [
                locale === 'zh' ? '候选策略' : 'Candidate',
                comparison.forward.candidate,
              ],
            ] as const
          ).map(([label, forward]) => (
            <p key={label}>
              {label} #{forward.source_backtest_result_id}：
              {forwardObservationLabel(forward, locale)}
            </p>
          ))}
        </div>
      </div>
    </details>
  );
}

function ResearchSimulationSection({
  preview,
  query,
  onToggle,
  collapsible,
  locale,
}: {
  preview?: DailyTradingPlanResponse['research_simulation_preview'];
  query: QueryState<ResearchSimulationPreview>;
  onToggle: (open: boolean) => void;
  collapsible: boolean;
  locale: 'en' | 'zh';
}) {
  const current = preview ?? query.data;
  if (collapsible || !preview) {
    return (
      <details
        data-testid="overview-research-simulation-details"
        onToggle={(event) => onToggle(event.currentTarget.open)}
        className="mt-1 min-w-0 border-t border-[var(--app-divider)] app-type-compact text-[var(--app-text-secondary)]"
      >
        <summary className="min-h-9 cursor-pointer py-2 font-medium">
          {locale === 'zh'
            ? '账户研究／模拟预览'
            : 'Account research / simulation preview'}
        </summary>
        <div className="mt-3">
          {current ? (
            <OverviewResearchSimulationPreview preview={current} />
          ) : query.isError ? (
            <ExceptionBoundary
              tone="warning"
              title={
                locale === 'zh'
                  ? '研究预览暂时不可用'
                  : 'Research preview unavailable'
              }
            />
          ) : (
            <p role="status">
              {locale === 'zh'
                ? '正在核验研究数据…'
                : 'Verifying research data…'}
            </p>
          )}
        </div>
      </details>
    );
  }
  return <OverviewResearchSimulationPreview preview={preview} />;
}

function RecommendationList({
  plan,
  presentationActions,
  presentationLevel,
  positions,
  currentWeightBySymbol,
}: {
  plan: DailyTradingPlanResponse;
  presentationActions: NonNullable<
    DailyTradingPlanResponse['account_action_recommendation']
  >['actions'];
  presentationLevel: PresentationLevel;
  positions: AccountStateResponse['snapshot']['positions'];
  currentWeightBySymbol: Record<string, number>;
}) {
  const dashboard = useCopy().overview.dashboard;
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const showAmounts =
    presentationLevel === 'manual_review' ||
    (presentationLevel === 'portfolio_preview' &&
      presentationActions.some(
        (item) =>
          item.estimated_gross_amount != null || item.target_amount != null,
      ));
  const buyPending = screeningIncomplete(
    plan.buy_screening ?? plan.ticket_review?.buy_screening,
  );
  const buys = presentationActions.filter((item) => item.side === 'buy').length;
  const sells = presentationActions.filter(
    (item) => item.side === 'sell',
  ).length;
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 py-1 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge tone={statusTone(presentationLevel)}>
            {statusLabel(presentationLevel, dashboard)}
          </StatusBadge>
          {buys + sells === presentationActions.length ? (
            <span className="tabular-nums text-[var(--app-text-secondary)]">
              {dashboard.strategyRecommendationBuy}{' '}
              {buyPending && buys === 0 ? (zh ? '待核实' : 'unverified') : buys}{' '}
              <span className="mx-1 text-[var(--app-text-tertiary)]">·</span>{' '}
              {dashboard.strategyRecommendationSell} {sells}
            </span>
          ) : (
            <span className="tabular-nums">{presentationActions.length}</span>
          )}
        </div>
        <span className="text-[var(--app-text-tertiary)]">
          {zh ? '只读建议' : 'Read only'}
        </span>
      </div>
      <div
        aria-hidden="true"
        className={`${recommendationColumns} mt-1 border-b border-[var(--app-divider)] py-2 text-xs text-[var(--app-text-tertiary)]`}
      >
        <span>{zh ? '标的' : 'Instrument'}</span>
        <span className="text-center">{zh ? '方向' : 'Side'}</span>
        <span className="text-right">
          {showAmounts
            ? dashboard.strategyRecommendationAmount
            : presentationActions.every((item) => item.frozen_market_date)
              ? zh
                ? '信号收盘价'
                : 'Signal close'
              : dashboard.strategyRecommendationReferencePrice}
        </span>
      </div>
      <ul
        className="min-w-0 divide-y divide-[var(--app-divider)] border-b border-[var(--app-divider)]"
        aria-label={statusLabel(presentationLevel, dashboard)}
      >
        {presentationActions.map((action, index) => (
          <RecommendationActionItem
            key={[
              plan.plan_date,
              presentationLevel,
              action.action_id ?? action.strategy_id,
              action.symbol,
              action.side,
              index,
            ].join('-')}
            action={action}
            index={index}
            plan={plan}
            positions={positions}
            currentWeightBySymbol={currentWeightBySymbol}
            dashboard={dashboard}
            locale={locale}
            presentationLevel={presentationLevel}
            showAmounts={showAmounts}
          />
        ))}
      </ul>
    </>
  );
}

function TicketReviewNotice({
  notices,
  plan,
  planQuery,
}: {
  notices: ReturnType<typeof reviewNotices>;
  plan?: DailyTradingPlanResponse;
  planQuery?: QueryState<DailyTradingPlanResponse>;
}) {
  const { locale } = usePreferences();
  const dashboard = useCopy().overview.dashboard;
  const zh = locale === 'zh';
  if (!plan) {
    return (
      <p
        role="status"
        className="min-h-7 pb-1 text-xs leading-5 text-[var(--app-text-secondary)]"
      >
        {!planQuery
          ? zh
            ? '当前账户与行情尚未核验，暂不可人工复核。'
            : 'Account and quotes have not been verified. Manual review is unavailable.'
          : planQuery.isLoading
            ? zh
              ? '早盘票据仅供查看，正在核验当前账户与行情。'
              : 'Morning tickets are read only while account and quotes are checked.'
            : dashboard.accountRecommendationUnavailable}
      </p>
    );
  }
  const { warning, blockedReasons, blockedReasonSummary } = notices;
  return (
    <div
      role="status"
      className="flex flex-wrap items-baseline gap-x-2 gap-y-1 pb-1 text-xs leading-5 text-[var(--app-warning-text)]"
    >
      <StatusBadge tone="warning">
        {zh ? '当前不可确认' : 'Confirmation unavailable'}
      </StatusBadge>
      {warning && <span>{warning}</span>}
      {blockedReasonSummary && (
        <span
          data-testid="overview-account-recommendation-blockers"
          title={blockedReasons.join('\n')}
        >
          {blockedReasonSummary}
        </span>
      )}
    </div>
  );
}

export function OverviewStrategyRecommendation({
  marketClosed,
  nextTradingDate,
  planQuery,
  researchPreviewQuery,
  onResearchPreviewToggle,
  publicationQuery,
  marketDate,
  positions,
  currentWeightBySymbol,
  className,
}: {
  marketClosed: boolean;
  nextTradingDate?: string | null;
  planQuery?: QueryState<DailyTradingPlanResponse>;
  researchPreviewQuery: QueryState<ResearchSimulationPreview>;
  onResearchPreviewToggle: (open: boolean) => void;
  publicationQuery: QueryState<PublishedTicketSummary>;
  marketDate: string | null;
  positions: AccountStateResponse['snapshot']['positions'];
  currentWeightBySymbol: Record<string, number>;
  className?: string;
}) {
  const copy = useCopy();
  const { locale } = usePreferences();
  const dashboard = copy.overview.dashboard;

  const { plan, ticket, conflict, currentGeneration, channel } = overviewReview(
    marketClosed ? (planQuery?.data?.plan_date ?? null) : marketDate,
    planQuery?.isError ? undefined : planQuery?.data,
    marketClosed || publicationQuery.isError
      ? undefined
      : publicationQuery.data,
  );
  const { ready, expired } = usePlanReview(conflict ? undefined : plan);
  const recommendation = plan?.account_action_recommendation;
  const notices = reviewNotices(
    recommendation,
    conflict,
    expired,
    locale,
    dashboard.decisionReasonLabels,
  );
  const { warning, blockedReasons, blockedReasonSummary } = notices;
  const requestedLevel: PresentationLevel =
    recommendation?.presentation?.level ??
    fallbackPresentationLevel(recommendation);
  const presentationLevel =
    conflict || (requestedLevel === 'manual_review' && !ready)
      ? 'blocked'
      : requestedLevel;
  const presentationActions =
    presentationLevel === 'manual_review'
      ? (recommendation?.actions ?? [])
      : (recommendation?.presentation?.actions ?? []);
  const showDetailedActions =
    ['manual_review', 'portfolio_preview', 'signal'].includes(
      presentationLevel,
    ) && presentationActions.length > 0;
  const shouldCollapseResearch = !marketClosed && showDetailedActions;
  const canReview =
    presentationLevel === 'manual_review' && ready && showDetailedActions;
  const ticketBlocked = !marketClosed && !!ticket && !!plan && !canReview;

  const zh = locale === 'zh';
  const signalOnly = presentationLevel === 'signal';
  const firstDate = presentationActions[0]?.frozen_market_date;
  const sharedDate =
    firstDate &&
    presentationActions.every((item) => item.frozen_market_date === firstDate)
      ? formatDate(firstDate)
      : null;
  const selectionChanged = blockedReasons.includes(
    'signal_selection_changed_after_quote_freeze',
  );
  const recommendationDate = formatDate(
    ticket?.day ?? plan?.plan_date ?? recommendation?.decision_date,
  );
  const evidence =
    !marketClosed &&
    plan &&
    (currentGeneration ||
      !publicationQuery.isLoading ||
      (!ticketBlocked && blockedReasons.length > 0)) ? (
      <div
        data-testid="overview-recommendation-evidence"
        className="space-y-1 app-type-compact text-[var(--app-text-secondary)]"
      >
        {currentGeneration || !publicationQuery.isLoading ? (
          <p>
            {currentGeneration
              ? dashboard.strategyDailyGeneration[currentGeneration.status]
              : dashboard.strategyDailyGenerationUnavailable}
          </p>
        ) : null}
        {blockedReasons.length > 0 && !ticketBlocked ? (
          <p
            data-testid="overview-account-recommendation-blockers"
            title={blockedReasons.join('\n')}
          >
            {dashboard.accountRecommendationReason(blockedReasonSummary)}
          </p>
        ) : null}
      </div>
    ) : null;

  return (
    <section
      data-testid={
        planQuery
          ? 'overview-strategy-recommendation'
          : 'overview-published-tickets'
      }
      className={`flex min-w-0 flex-col ${ticket && !marketClosed ? 'order-first xl:order-none' : ''} ${className ?? ''}`}
      aria-label={dashboard.strategyRecommendationTitle}
    >
      <div className="mb-2 flex min-h-9 shrink-0 items-center border-b border-[var(--app-divider)]">
        <SectionHeader
          title={dashboard.strategyRecommendationTitle}
          meta={
            marketClosed || recommendationDate === '--'
              ? undefined
              : planQuery
                ? recommendationDate
                : `${zh ? '只读' : 'Read only'} · ${recommendationDate}`
          }
          className="overview-spotlight-heading w-full flex-row items-center justify-between [overflow-wrap:anywhere] sm:items-center"
          actions={
            <div className="flex items-center gap-3">
              <a
                href="/decision"
                onClick={(e) => handleClientNavigation(e, '/decision')}
                className="app-type-compact font-semibold text-[var(--app-accent)] hover:underline"
              >
                {(showDetailedActions || ticket) && !marketClosed
                  ? dashboard.viewDecision
                  : dashboard.strategyRecommendationViewAll}
              </a>
            </div>
          }
        />
      </div>

      {!marketClosed && canReview && (
        <p className="text-sm font-semibold tabular-nums">
          {zh ? '本次报价有效至' : 'Quote validity ends'}{' '}
          {quoteTime(plan?.review_expires_at)}
        </p>
      )}
      {!marketClosed && ticket && !canReview && (
        <TicketReviewNotice
          notices={notices}
          plan={plan}
          planQuery={planQuery}
        />
      )}
      {!marketClosed && !ticket && warning && (
        <p
          role="status"
          className="mb-1 text-xs leading-5 text-[var(--app-warning-text)]"
        >
          {warning}
        </p>
      )}
      {!marketClosed && !ticket && !conflict && (
        <BuyScreeningNotice screen={plan?.buy_screening} locale={locale} />
      )}
      {!marketClosed && ticket && (
        <MorningTicketReview
          ticket={ticket}
          plan={conflict ? undefined : plan}
          overview={{ channel }}
          locale={locale}
        />
      )}
      {!marketClosed && !ticket && (
        <NotificationChannel channel={channel} locale={locale} />
      )}
      {marketClosed ? (
        <div
          data-testid="overview-recommendation-market-closed"
          className="space-y-3 rounded-xl border border-[var(--app-divider)] bg-[var(--app-surface-raised)]/40 px-4 py-3"
        >
          <p
            role="status"
            className="app-type-subsection-title text-[var(--app-text)]"
          >
            {dashboard.strategyRecommendationMarketClosed}
          </p>
          <p className="app-type-compact text-[var(--app-text-secondary)]">
            {dashboard.strategyRecommendationClosedResearch}
          </p>
          {nextTradingDate ? (
            <p className="app-type-compact text-[var(--app-text-secondary)]">
              {dashboard.strategyRecommendationNextSession(
                formatDate(nextTradingDate),
              )}
            </p>
          ) : null}
          <a
            href="/ai-research"
            onClick={(e) => handleClientNavigation(e, '/ai-research')}
            className="app-type-compact inline-flex min-h-11 items-center font-semibold text-[var(--app-accent)] hover:underline"
          >
            {dashboard.strategyRecommendationResearchAction}
          </a>
        </div>
      ) : plan && showDetailedActions ? (
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-4">
          <details
            key={ticket?.scan_run_id ?? 'signals'}
            open={!ticket || presentationLevel === 'manual_review'}
            className="mt-1 min-w-0 open:w-full"
          >
            <summary
              className={
                ticket && presentationLevel !== 'manual_review'
                  ? 'cursor-pointer py-2 text-xs font-medium'
                  : 'hidden'
              }
            >
              {zh ? '策略信号与选股依据' : 'Signals and selection evidence'}
            </summary>
            <RecommendationList
              plan={plan}
              presentationActions={presentationActions}
              presentationLevel={presentationLevel}
              positions={positions}
              currentWeightBySymbol={currentWeightBySymbol}
            />
            {signalOnly && !ticket ? (
              <p className="mt-2 text-xs leading-5 text-[var(--app-text-secondary)]">
                {selectionChanged
                  ? dashboard.strategyRecommendationSelectionChanged
                  : dashboard.strategyRecommendationSignalOnly}
              </p>
            ) : presentationLevel === 'portfolio_preview' ? (
              <p className="mt-2 text-xs leading-5 text-[var(--app-text-secondary)]">
                {dashboard.strategyRecommendationRefreshForReview}
              </p>
            ) : null}
          </details>
          <div className="mt-1 flex min-w-0 grow flex-wrap items-baseline justify-between gap-x-3 text-xs text-[var(--app-text-secondary)]">
            {!ticket &&
            presentationLevel !== 'manual_review' &&
            sharedDate &&
            sharedDate !== '--' ? (
              <span className="tabular-nums">
                {zh ? '参考价取自' : 'Reference prices from'} {sharedDate}{' '}
                {zh ? '收盘' : 'close'}
              </span>
            ) : null}
            {canReview ? (
              <a
                href="/trading"
                onClick={(e) => handleClientNavigation(e, '/trading')}
                className="app-type-compact font-semibold text-[var(--app-accent)] hover:underline"
              >
                {dashboard.viewTrading}
              </a>
            ) : null}
            {evidence ? (
              <details className="min-w-0 open:w-full">
                <summary className="min-h-8 cursor-pointer py-2 font-medium">
                  {zh ? '生成与复核状态' : 'Generation and review status'}
                </summary>
                {evidence}
              </details>
            ) : null}
          </div>
        </div>
      ) : ticket ? null : planQuery?.isLoading && !plan ? (
        <div className="flex items-center gap-2.5 rounded-xl border border-[var(--app-divider)] bg-[var(--app-surface-raised)]/40 px-4 py-2.5 text-[var(--app-text-secondary)]">
          <span className="inline-block h-2 w-2 rounded-full bg-[var(--app-accent)] opacity-70" />
          <span className="app-type-compact font-medium">
            {zh
              ? '正在读取账户级推荐...'
              : 'Loading account recommendations...'}
          </span>
        </div>
      ) : !plan ? (
        <ExceptionBoundary
          tone="warning"
          title={dashboard.accountRecommendationUnavailable}
        />
      ) : (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-[var(--app-divider)] bg-[var(--app-surface-raised)]/40 px-4 py-2.5">
          <div className="flex items-center gap-2.5 min-w-0">
            <span
              className={(
                'inline-flex h-2 w-2 shrink-0 rounded-full ' +
                indicatorDotClass(indicatorTone(plan))
              ).trim()}
            />
            <p className="app-type-body font-semibold text-[var(--app-text)]">
              {conflict || (requestedLevel === 'manual_review' && !ready)
                ? copy.decision.tradingPlanReviewBlocked
                : recommendationHeading(plan, copy)}
            </p>
          </div>
          <a
            href="/decision"
            onClick={(e) => handleClientNavigation(e, '/decision')}
            className="app-type-compact font-semibold text-[var(--app-accent)] hover:underline shrink-0"
          >
            {dashboard.viewDecision}
          </a>
        </div>
      )}

      {plan ? (
        <ResearchSimulationSection
          preview={plan.research_simulation_preview}
          query={researchPreviewQuery}
          onToggle={onResearchPreviewToggle}
          collapsible={shouldCollapseResearch}
          locale={locale}
        />
      ) : null}

      {plan?.historical_research_comparison ? (
        <HistoricalComparisonDetails
          comparison={plan.historical_research_comparison}
          locale={locale}
        />
      ) : null}

      {!showDetailedActions && evidence ? (
        <div className="mt-2">{evidence}</div>
      ) : null}
    </section>
  );
}
