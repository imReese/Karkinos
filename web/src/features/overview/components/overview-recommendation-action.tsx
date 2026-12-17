import { ChevronDown } from 'lucide-react';
import {
  formatCurrency,
  formatDate,
  formatPercent,
  formatQuantity,
} from '../../../shared/format';
import type { useCopy } from '../../../shared/i18n/context';
import { handleClientNavigation } from '../../../shared/routing/client-navigate';
import {
  quoteTime,
  type AccountStateResponse,
  type DailyTradingPlanResponse,
} from '../overview-feature-boundary';
import {
  SavedHistoricalComparison,
  forwardObservationLabel,
} from './overview-research-comparison';

type AccountRecommendation = NonNullable<
  DailyTradingPlanResponse['account_action_recommendation']
>;
type RecommendationAction = AccountRecommendation['actions'][number];

export type PresentationLevel =
  | 'manual_review'
  | 'portfolio_preview'
  | 'signal'
  | 'no_action'
  | 'blocked'
  | 'unavailable';

function sideLabel(
  side: string | null,
  labels: Record<string, string>,
): string {
  if (!side) return '--';
  return labels[side] ?? side;
}

function actionName(
  action: RecommendationAction,
  positions: AccountStateResponse['snapshot']['positions'],
) {
  const symbol = action.symbol ?? '';
  const position = positions.find((item) => item.symbol === symbol);
  return (
    action.display_name ||
    action.symbol_name ||
    action.name ||
    position?.display_name ||
    position?.name ||
    symbol ||
    '--'
  );
}

function currentWeight(
  symbol: string | null,
  positions: AccountStateResponse['snapshot']['positions'],
  currentWeightBySymbol: Record<string, number>,
) {
  if (!symbol) return null;
  const weight = currentWeightBySymbol[symbol];
  if (typeof weight === 'number' && Number.isFinite(weight)) {
    return weight;
  }
  return positions.some((item) => item.symbol === symbol) ? null : 0;
}

function quantityUnit(assetClass: string | null, locale: 'en' | 'zh') {
  if (locale === 'en') {
    return assetClass === 'stock' ? 'shares' : 'units';
  }
  return assetClass === 'stock' ? '股' : '份';
}

function matchingIntent(
  action: RecommendationAction,
  plan: DailyTradingPlanResponse,
) {
  if (action.action_id == null) return undefined;
  const matches = plan.order_intents?.filter(
    (item) =>
      item.action_id === action.action_id &&
      item.symbol === action.symbol &&
      item.side === action.side &&
      (!action.asset_class || item.asset_class === action.asset_class),
  );
  return matches?.length === 1 ? matches[0] : undefined;
}

function firstNumber(...values: Array<number | null | undefined>) {
  return values.find(
    (value): value is number =>
      typeof value === 'number' && Number.isFinite(value),
  );
}

function actionPriceLabel(
  side: string | null,
  dashboard: ReturnType<typeof useCopy>['overview']['dashboard'],
): string {
  if (side === 'buy') return dashboard.strategyRecommendationBuyPrice;
  if (side === 'sell') return dashboard.strategyRecommendationSellPrice;
  return dashboard.strategyRecommendationReferencePrice;
}

export const recommendationColumns =
  'grid w-full min-w-0 grid-cols-[minmax(0,1fr)_minmax(3rem,22%)_minmax(0,1.1fr)_0.875rem] items-center gap-x-2';

function sideBadgeClass(side: string | null) {
  if (side === 'buy') {
    return 'bg-[color-mix(in_srgb,var(--app-success)_15%,transparent)] text-[var(--app-success-text)] border-[color-mix(in_srgb,var(--app-success)_35%,transparent)]';
  }
  if (side === 'sell') {
    return 'bg-[color-mix(in_srgb,var(--app-warning)_15%,transparent)] text-[var(--app-warning-text)] border-[color-mix(in_srgb,var(--app-warning)_35%,transparent)]';
  }
  return 'bg-[var(--app-surface-overlay)] text-[var(--app-text-secondary)] border-[var(--app-divider)]';
}

type RecommendationActionItemProps = {
  action: RecommendationAction;
  index: number;
  plan: DailyTradingPlanResponse;
  positions: AccountStateResponse['snapshot']['positions'];
  currentWeightBySymbol: Record<string, number>;
  dashboard: ReturnType<typeof useCopy>['overview']['dashboard'];
  locale: 'en' | 'zh';
  presentationLevel: PresentationLevel;
  showAmounts: boolean;
};

export function RecommendationActionItem({
  action,
  index,
  plan,
  positions,
  currentWeightBySymbol,
  dashboard,
  locale,
  presentationLevel,
  showAmounts,
}: RecommendationActionItemProps) {
  const symbol = action.symbol ?? '';
  const name = actionName(action, positions);
  const signalOnly = presentationLevel === 'signal';
  const weight = currentWeight(symbol, positions, currentWeightBySymbol);
  // A signal may share its ticker with an unrelated order. Only a bound
  // manual-review action can inherit sizing and costs from that order.
  const intent =
    presentationLevel === 'manual_review'
      ? matchingIntent(action, plan)
      : undefined;
  const price = signalOnly
    ? firstNumber(action.estimated_price)
    : firstNumber(
        intent?.estimated_price,
        action.target_price,
        action.estimated_execution_price,
        action.estimated_price,
        action.limit_price,
      );
  const quantity = signalOnly
    ? undefined
    : firstNumber(
        intent?.estimated_quantity,
        action.estimated_quantity,
        action.target_quantity,
      );
  const grossAmount = signalOnly
    ? undefined
    : firstNumber(
        intent?.estimated_gross_amount,
        action.estimated_gross_amount,
        action.target_amount,
      );
  const fee = signalOnly
    ? undefined
    : firstNumber(intent?.estimated_total_fee, action.estimated_total_fee);
  const netCash = signalOnly
    ? undefined
    : firstNumber(
        intent?.estimated_net_cash_impact,
        action.estimated_net_cash_impact,
      );
  const positionEffect = intent?.position_effect;
  const constraintChecks = intent?.constraint_checks ?? [];
  const target = firstNumber(action.target_allocation, action.target_weight);
  const zh = locale === 'zh';
  const priceLabel =
    presentationLevel !== 'manual_review'
      ? dashboard.strategyRecommendationReferencePrice
      : actionPriceLabel(action.side, dashboard);
  const strategyContext = action.strategy_id
    ? plan.account_action_recommendation?.strategy_context?.[action.strategy_id]
    : undefined;
  const isBuy = action.side === 'buy';
  const isSell = action.side === 'sell';
  const hasDetail = Boolean(
    !signalOnly || strategyContext || action.frozen_market_date,
  );
  const row = (
    <>
      <span className="min-w-0 text-left">
        <span
          className="block truncate text-sm font-semibold text-[var(--app-text)]"
          title={name}
        >
          {name}
        </span>
        {symbol && name !== symbol ? (
          <span className="block truncate font-mono text-xs tabular-nums text-[var(--app-text-tertiary)]">
            {symbol}
          </span>
        ) : null}
      </span>
      <span className="flex min-w-0 flex-col items-center gap-0.5">
        <span
          className={`inline-flex items-center justify-center rounded border px-1.5 py-0.5 text-xs font-semibold ${sideBadgeClass(action.side)}`}
        >
          {sideLabel(action.side, dashboard.decisionActionLabels)}
        </span>
        {quantity != null ? (
          <span className="max-w-full text-xs tabular-nums text-[var(--app-text-secondary)] [overflow-wrap:anywhere]">
            <span className="sr-only">
              {dashboard.strategyRecommendationQuantity}{' '}
            </span>
            {formatQuantity(quantity)}{' '}
            {quantityUnit(action.asset_class ?? null, locale)}
          </span>
        ) : null}
      </span>
      <span className="min-w-0 text-right tabular-nums [overflow-wrap:anywhere]">
        {showAmounts ? (
          <span
            data-testid="recommendation-amount"
            className="block text-sm font-semibold text-[var(--app-text)]"
          >
            <span className="sr-only">
              {dashboard.strategyRecommendationAmount}{' '}
            </span>
            {grossAmount != null ? formatCurrency(grossAmount) : '—'}
          </span>
        ) : null}
        {showAmounts && price == null ? null : (
          <span
            className={
              showAmounts
                ? 'block text-xs text-[var(--app-text-secondary)]'
                : 'block text-sm font-semibold text-[var(--app-text)]'
            }
            data-testid="recommendation-price"
          >
            <span className="sr-only">{priceLabel} </span>
            {showAmounts ? (
              <span aria-hidden="true">{zh ? '估价 ' : 'Est. '}</span>
            ) : null}
            {price != null ? formatCurrency(price) : '—'}
            {intent?.market_quote_timestamp &&
              price === intent.market_quote_price && (
                <span className="block">
                  {quoteTime(intent.market_quote_timestamp)}
                </span>
              )}
          </span>
        )}
        {presentationLevel === 'portfolio_preview' && target != null ? (
          <span className="block text-xs text-[var(--app-text-secondary)]">
            {dashboard.strategyRecommendationTargetWeight}{' '}
            {formatPercent(target)}
          </span>
        ) : null}
      </span>
      {hasDetail ? (
        <ChevronDown
          aria-hidden="true"
          className="size-3.5 text-[var(--app-text-tertiary)] transition-transform group-open/row:rotate-180"
        />
      ) : (
        <span />
      )}
    </>
  );

  return (
    <li
      className="min-w-0"
      data-testid={`overview-recommendation-item-${symbol || index}`}
    >
      {hasDetail ? (
        <details className="group/row min-w-0">
          <summary
            className={`${recommendationColumns} min-h-12 cursor-pointer list-none py-1.5 hover:bg-[var(--app-surface-raised)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden`}
          >
            {row}
          </summary>
          <div
            className="min-w-0 space-y-3 pb-3 text-xs leading-5 [overflow-wrap:anywhere]"
            data-testid="overview-recommendation-detail"
          >
            {!signalOnly ? (
              <div className="flex flex-wrap justify-between gap-2 border-t border-[var(--app-divider)] pt-2 tabular-nums">
                <span className="text-[var(--app-text-secondary)]">
                  {zh ? '建议仓位' : 'Target allocation'}
                </span>
                <span>
                  {weight == null ? '—' : formatPercent(weight)} →{' '}
                  <strong className="text-[var(--app-accent)]">
                    {target == null ? '—' : formatPercent(target)}
                  </strong>
                </span>
              </div>
            ) : null}
            {!strategyContext && action.frozen_market_date ? (
              <p>
                {zh ? '行情日期' : 'Market date'} ·{' '}
                {formatDate(action.frozen_market_date)}
              </p>
            ) : null}
            {strategyContext ? (
              <StrategyEvidence
                action={action}
                locale={locale}
                strategyContext={strategyContext}
                presentationLevel={presentationLevel}
              />
            ) : null}
            {netCash != null ||
            fee != null ||
            positionEffect != null ||
            constraintChecks.length > 0 ? (
              <div className="mt-2 rounded-lg border border-[var(--app-divider)] bg-[var(--app-surface-overlay)]/40 p-2">
                <div className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-2 2xl:grid-cols-4">
                  {netCash != null ? (
                    <div>
                      <span className="text-[var(--app-text-tertiary)]">
                        {dashboard.strategyRecommendationNetCash}:{' '}
                      </span>
                      <span
                        className={`font-mono font-medium tabular-nums ${isBuy ? 'text-[var(--app-warning-text)]' : isSell ? 'text-[var(--app-success-text)]' : 'text-[var(--app-text)]'}`}
                      >
                        {netCash > 0
                          ? `+${formatCurrency(netCash)}`
                          : formatCurrency(netCash)}
                      </span>
                    </div>
                  ) : null}
                  {fee != null ? (
                    <div>
                      <span className="text-[var(--app-text-tertiary)]">
                        {dashboard.strategyRecommendationFee}:{' '}
                      </span>
                      <span className="font-mono font-medium tabular-nums text-[var(--app-text)]">
                        {formatCurrency(fee)}
                      </span>
                    </div>
                  ) : null}
                  {positionEffect ? (
                    <div>
                      <span className="text-[var(--app-text-tertiary)]">
                        {dashboard.strategyRecommendationPositionAfter}:{' '}
                      </span>
                      <span className="font-mono font-medium tabular-nums text-[var(--app-text)]">
                        {formatQuantity(positionEffect.current_quantity)}
                        {' → '}
                        {formatQuantity(
                          positionEffect.estimated_quantity_after,
                        )}{' '}
                        {quantityUnit(action.asset_class ?? null, locale)}
                      </span>
                    </div>
                  ) : null}
                  {positionEffect ? (
                    <div>
                      <span className="text-[var(--app-text-tertiary)]">
                        {dashboard.strategyRecommendationAvgCostAfter}:{' '}
                      </span>
                      <span className="font-mono font-medium tabular-nums text-[var(--app-text)]">
                        {positionEffect.current_avg_cost == null
                          ? dashboard.strategyRecommendationPositionNew
                          : positionEffect.estimated_avg_cost_after == null
                            ? '--'
                            : `${formatCurrency(positionEffect.current_avg_cost)} → ${formatCurrency(positionEffect.estimated_avg_cost_after)}`}
                      </span>
                    </div>
                  ) : null}
                </div>

                {constraintChecks.length > 0 ? (
                  <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-[var(--app-divider)]/40 pt-2">
                    <span className="app-type-micro text-[var(--app-text-tertiary)] font-medium">
                      {constraintChecks.every(
                        (check) => check.status === 'passed',
                      )
                        ? dashboard.strategyRecommendationRiskPassed
                        : zh
                          ? '风控检查'
                          : 'Risk checks'}
                    </span>
                    {constraintChecks.map((check) => {
                      const isPassed = check.status === 'passed';
                      return (
                        <span
                          key={check.id}
                          className={`inline-flex items-center rounded px-1.5 py-0.5 app-type-micro font-medium border ${
                            isPassed
                              ? 'border-[color-mix(in_srgb,var(--app-success)_30%,transparent)] bg-[color-mix(in_srgb,var(--app-success)_10%,transparent)] text-[var(--app-success-text)]'
                              : 'border-[color-mix(in_srgb,var(--app-danger)_30%,transparent)] bg-[color-mix(in_srgb,var(--app-danger)_10%,transparent)] text-[var(--app-danger-text)]'
                          }`}
                        >
                          {check.id === 'cash_buffer'
                            ? isPassed
                              ? dashboard.strategyRecommendationCashBufferSufficient
                              : dashboard.strategyRecommendationCashBufferBreached
                            : check.id === 'single_symbol_weight'
                              ? locale === 'zh'
                                ? '单标的限额'
                                : 'Single asset limit'
                              : check.id}
                        </span>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        </details>
      ) : (
        <div className={`${recommendationColumns} min-h-12 py-1.5`}>{row}</div>
      )}
    </li>
  );
}

function StrategyEvidence({
  action,
  locale,
  strategyContext,
  presentationLevel,
}: {
  action: RecommendationAction;
  locale: 'zh' | 'en';
  strategyContext: NonNullable<
    AccountRecommendation['strategy_context']
  >[string];
  presentationLevel: PresentationLevel;
}) {
  const triggerCondition =
    action.side === 'buy'
      ? strategyContext.entry_conditions
      : action.side === 'sell'
        ? strategyContext.exit_conditions
        : null;
  return (
    <div
      className="space-y-2 border-t border-[var(--app-divider)] pt-2 text-xs text-[var(--app-text-secondary)]"
      data-testid="overview-account-strategy-evidence"
    >
      {strategyContext.strategy_stage === 'paper_shadow' ? (
        <p className="app-type-label text-[var(--app-warning-text)]">
          {locale === 'zh'
            ? presentationLevel === 'signal'
              ? '研究／模拟策略 · 只读信号 · 尚未形成账户配置'
              : '研究／模拟策略 · 账户级建议 · 待人工确认'
            : presentationLevel === 'signal'
              ? 'Research / simulation strategy · Read-only signal · Account sizing pending'
              : 'Research / simulation strategy · Account recommendation · Human confirmation required'}
        </p>
      ) : null}
      <p>
        <span className="font-semibold">
          {locale === 'zh' ? '触发条件：' : 'Condition: '}
        </span>
        {triggerCondition ||
          (locale === 'zh'
            ? '条件证据不可用'
            : 'Condition evidence unavailable')}
      </p>
      <p>
        <span className="font-semibold">
          {locale === 'zh'
            ? '策略假设（冻结文本）：'
            : 'Strategy hypothesis (saved text): '}
        </span>
        {strategyContext.economic_hypothesis ||
          (locale === 'zh'
            ? '理由证据不可用'
            : 'Rationale evidence unavailable')}
      </p>
      <p>
        <span className="font-semibold">
          {locale === 'zh'
            ? '风险说明（冻结文本）：'
            : 'Risk explanation (saved text): '}
        </span>
        {strategyContext.risk_impact ||
          (locale === 'zh' ? '风险说明不可用' : 'Risk explanation unavailable')}
      </p>
      {strategyContext.failure_conditions.length > 0 ? (
        <details>
          <summary className="cursor-pointer app-type-compact">
            {locale === 'zh' ? '失效条件' : 'Invalidation conditions'}
          </summary>
          <ul className="mt-1 list-disc space-y-1 pl-4">
            {strategyContext.failure_conditions.map((condition) => (
              <li key={condition}>{condition}</li>
            ))}
          </ul>
        </details>
      ) : null}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 app-type-compact">
        {action.frozen_market_date ? (
          <span>
            {locale === 'zh' ? '已核验行情：' : 'Verified market date: '}
            {formatDate(action.frozen_market_date)}
          </span>
        ) : null}
        {Number.isSafeInteger(strategyContext.saved_backtest_id) &&
        strategyContext.saved_backtest_id! > 0 ? (
          <a
            href={`/backtest?id=${strategyContext.saved_backtest_id}`}
            onClick={(e) =>
              handleClientNavigation(
                e,
                `/backtest?id=${strategyContext.saved_backtest_id}`,
              )
            }
            className="font-semibold text-[var(--app-accent)] hover:underline"
          >
            {locale === 'zh' ? '查看真实回测' : 'View saved backtest'} #
            {strategyContext.saved_backtest_id}
          </a>
        ) : null}
      </div>
      {strategyContext.historical_comparison ? (
        <SavedHistoricalComparison
          comparison={strategyContext.historical_comparison}
          locale={locale}
          testId="overview-account-historical-comparison"
        />
      ) : null}
      <p data-testid="overview-account-forward-state">
        {locale === 'zh'
          ? '前向观测（独立）：'
          : 'Forward observation (separate): '}
        {forwardObservationLabel(strategyContext.forward, locale)}
      </p>
    </div>
  );
}
