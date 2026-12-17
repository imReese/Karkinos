import { getErrorMessage } from '../../../shared/error-message';
import type { AppCopy } from '../../../shared/i18n/context';
import {
  currentTicket,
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
