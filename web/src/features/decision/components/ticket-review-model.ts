import type { DailyTradingPlanResponse, PublishedTicketSummary } from '../api';
import type { TicketReview } from '../ticket-review-contract';

function boundTicket(
  review: TicketReview | null | undefined,
  day: string | null,
  scanId?: string | null,
) {
  return review?.read_only === true &&
    review.authorizes_execution === false &&
    review.day === day &&
    review.scan_run_id === scanId &&
    scanId &&
    review.entries?.length
    ? review
    : null;
}

export function publishedTicket(summary?: PublishedTicketSummary) {
  const generation = summary?.generation;
  return summary?.read_only === true &&
    summary.authorizes_execution === false &&
    generation?.status === 'completed_with_candidates' &&
    generation.run_date === summary.decision_date
    ? boundTicket(
        summary.ticket_review,
        summary.decision_date,
        generation.scan_run_id,
      )
    : null;
}

export function currentTicket(plan: DailyTradingPlanResponse) {
  const recommendation = plan.account_action_recommendation;
  return recommendation?.decision_date === plan.plan_date
    ? boundTicket(
        plan.ticket_review,
        plan.plan_date,
        recommendation.promoted_scan?.run_id,
      )
    : null;
}

// Compare frozen fields only. Quotes and execution evidence advance independently.
function samePublication(a: TicketReview, b: TicketReview) {
  return (
    a.day === b.day &&
    a.scan_run_id === b.scan_run_id &&
    a.published_at === b.published_at &&
    a.entries.length === b.entries.length &&
    new Set(a.entries.map((row) => row.action_id)).size === a.entries.length &&
    a.entries.every((row) =>
      b.entries.some(
        (other) =>
          row.action_id === other.action_id &&
          row.symbol === other.symbol &&
          row.strategy_id === other.strategy_id &&
          row.side === other.side &&
          row.quantity === other.quantity &&
          row.limit_price === other.limit_price &&
          row.limit_quote_at === other.limit_quote_at,
      ),
    )
  );
}

function matchesManualPlan(
  ticket: TicketReview,
  plan: DailyTradingPlanResponse,
) {
  const actions = plan.account_action_recommendation?.actions ?? [];
  const intents = (plan.order_intents ?? []).filter(
    (item) => item.submission_status === 'manual_confirmation_required',
  );
  // Repricing can resize an order. Match current size to the reviewed intent,
  // never copy it onto the original publication.
  return (
    intents.length === plan.manual_ready_count &&
    intents.length > 0 &&
    new Set(intents.map((item) => item.action_id)).size === intents.length &&
    actions.length === intents.length &&
    new Set(ticket.entries.map((row) => row.action_id)).size ===
      ticket.entries.length &&
    intents.every((intent) => {
      const row = ticket.entries.find(
        (item) => item.action_id === intent.action_id,
      );
      const action = actions.find(
        (item) => item.action_id === intent.action_id,
      );
      return (
        row &&
        action &&
        intent.action_id != null &&
        Number.isSafeInteger(intent.action_id) &&
        intent.action_id > 0 &&
        !!row.symbol &&
        (row.side === 'buy' || row.side === 'sell') &&
        intent.asset_class === 'stock' &&
        action.asset_class === intent.asset_class &&
        row.symbol === intent.symbol &&
        action.symbol === row.symbol &&
        row.side === intent.side &&
        action.side === row.side &&
        (action.strategy_id == null ||
          action.strategy_id === row.strategy_id) &&
        action.submission_status === intent.submission_status &&
        Number.isSafeInteger(row.quantity) &&
        (row.quantity ?? 0) > 0 &&
        Number.isSafeInteger(intent.estimated_quantity) &&
        intent.estimated_quantity > 0 &&
        action.estimated_quantity === intent.estimated_quantity
      );
    })
  );
}

export function resolveTicketReview(
  plan?: DailyTradingPlanResponse,
  summary?: PublishedTicketSummary,
  decisionDate = plan?.plan_date,
) {
  if (
    decisionDate &&
    summary?.decision_date &&
    summary.decision_date !== decisionDate
  )
    return { ticket: plan && currentTicket(plan), conflict: true };
  const morning = publishedTicket(summary);
  const reviewed = plan && currentTicket(plan);
  const ticket = morning ?? reviewed;
  if (!plan) return { ticket, conflict: false };
  if (
    decisionDate !== plan.plan_date &&
    (ticket || plan.conclusion_status === 'manual_confirmation_ready')
  )
    return { ticket: morning, conflict: true };

  // Never combine an independently refreshed publication with an older plan.
  if (morning && (!reviewed || !samePublication(morning, reviewed)))
    return { ticket, conflict: true };
  const needsMatch =
    plan.conclusion_status === 'manual_confirmation_ready' &&
    !!(summary?.ticket_review || plan.ticket_review);
  const mismatch =
    needsMatch &&
    (!reviewed ||
      (!!summary?.ticket_review && !morning) ||
      !matchesManualPlan(reviewed, plan));
  return { ticket, conflict: mismatch };
}
