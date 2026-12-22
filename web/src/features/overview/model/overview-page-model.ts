import { getErrorMessage } from '../../../shared/error-message';
import type { AppCopy } from '../../../shared/i18n/context';
import {
  currentTicket,
  tradingPlanBlockerLabel,
  publishedTicket,
  type DailyTradingPlanResponse,
  type PublishedTicketSummary,
} from '../overview-feature-boundary';

// The two requests complete independently. A publication can explain a
// decision while it is pending, but cannot authorize a matching plan.
export function overviewReview(
  marketDate: string | null,
  current?: DailyTradingPlanResponse,
  summary?: PublishedTicketSummary,
) {
  const plan = current?.plan_date === marketDate ? current : undefined;
  const publication =
    summary?.decision_date === marketDate ? summary : undefined;
  const morning = publishedTicket(publication);
  const reviewed = plan && currentTicket(plan);
  const generation = publication?.generation;
  const conflict = Boolean(
    morning &&
    plan &&
    (morning.scan_run_id !==
      plan.account_action_recommendation?.promoted_scan?.run_id ||
      (reviewed && reviewed.published_at !== morning.published_at)),
  );
  return {
    plan,
    conflict,
    ticket: morning ?? reviewed,
    channel: publication?.notification ?? plan?.notification,
    currentGeneration: generation?.run_date === marketDate ? generation : null,
  };
}

export function getEquityCurveErrorDetail(error: unknown, copy: AppCopy) {
  const detail = getErrorMessage(error);
  if (
    detail.includes(
      'Current valuation facts have not been published as an immutable snapshot',
    )
  ) {
    return copy.overview.curveSnapshotPending;
  }
  return `${copy.overview.curveError} ${detail}`;
}

export function reviewNotices(
  recommendation: DailyTradingPlanResponse['account_action_recommendation'],
  conflict: boolean,
  expired: boolean,
  locale: 'zh' | 'en',
  reasonLabels: Record<string, string>,
) {
  const codes = new Set(recommendation?.reason_codes);
  const stale = 'market_quote_too_old_for_decision';
  const cash = 'promoted_strategy_scan_current_cash_insufficient';
  const unallocated = 'reserved_buy_unallocated';
  const alerts: string[] = [];
  if (conflict)
    alerts.push(
      locale === 'zh'
        ? '早盘记录与当前计划不一致，暂停复核。'
        : 'Morning tickets and the current plan differ. Review paused.',
    );
  if (codes.delete(stale) || expired) {
    alerts.push(tradingPlanBlockerLabel(stale, locale));
    codes.delete('promoted_strategy_scan_current_inputs_not_replayed');
  }
  if (codes.delete(cash)) alerts.push(tradingPlanBlockerLabel(cash, locale));
  if (codes.delete(unallocated)) {
    alerts.push(tradingPlanBlockerLabel(unallocated, locale));
    codes.delete('promoted_strategy_scan_current_inputs_not_replayed');
  }
  if (codes.has('promoted_strategy_scan_market_receipts_changed')) {
    codes.delete('promoted_strategy_scan_current_inputs_not_replayed');
  }
  const blockedReasons =
    recommendation?.status === 'blocked' ||
    recommendation?.status === 'unavailable'
      ? [...codes]
      : [];
  const blockedReasonSummary = [
    ...new Set(
      blockedReasons.map(
        (code) =>
          reasonLabels[code] ??
          (locale === 'zh'
            ? '其他账户证据待核验，请查看决策证据'
            : 'Other account evidence needs verification; review decision evidence'),
      ),
    ),
  ].join(locale === 'zh' ? '；' : '; ');
  return { warning: alerts.join(' '), blockedReasons, blockedReasonSummary };
}
