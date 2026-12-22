import type {
  AccountReview,
  TicketMark,
  TicketTiming,
  PriceAttribution,
} from '../ticket-review-contract';
import { TicketFeedback } from './ticket-feedback';
import { formatInstrumentDisplayLabel } from '../../../shared/instrument-display';
import {
  CandidateOutcomeView,
  TicketComparison,
  type CandidateOutcome,
} from './daily-decision-outcomes';

export type DailyReportCandidate = {
  last_observation?: TicketMark | null;
  timing?: TicketTiming;
  attribution?: PriceAttribution;
  account_review?: AccountReview | null;
  kind: 'formal_signal';
  decision_date: string;
  frozen_market_date: string | null;
  symbol: string;
  direction: string;
  scan_run_id: string;
  signal_id: number;
  action_id: number;
  source_ref: string;
  frozen_price: number | null;
  report_authoritative: boolean;
};

export function DailyCandidateList({
  candidates,
  outcomes,
  labels,
  locale,
}: {
  candidates: DailyReportCandidate[];
  outcomes: ReadonlyMap<CandidateOutcome['source_ref'], CandidateOutcome>;
  labels: Record<
    'noCandidate' | 'formal' | 'orphan' | 'frozen' | 'source',
    string
  >;
  locale: 'zh' | 'en';
}) {
  if (!candidates.length) return <p>{labels.noCandidate}</p>;
  return (
    <div className="grid min-w-0 gap-3 lg:grid-cols-2">
      {candidates.map((candidate) => (
        <div
          key={candidate.source_ref}
          className="min-w-0 border-t border-[var(--app-divider)] pt-2"
        >
          <span className="font-semibold text-[var(--app-text)]">
            {formatInstrumentDisplayLabel(candidate)} ·{' '}
            {locale === 'zh' && candidate.direction === 'buy'
              ? '买入'
              : locale === 'zh' && candidate.direction === 'sell'
                ? '卖出'
                : candidate.direction}
          </span>{' '}
          · {candidate.report_authoritative ? labels.formal : labels.orphan}
          {candidate.report_authoritative && candidate.account_review ? (
            <TicketComparison
              referenceDate={candidate.frozen_market_date}
              referenceClose={candidate.frozen_price}
              review={candidate.account_review}
              timing={candidate.timing}
              attribution={candidate.attribution}
              observation={candidate.last_observation}
              difference={
                outcomes.get(candidate.source_ref)?.limit_close_difference
              }
              locale={locale}
            />
          ) : typeof candidate.frozen_price === 'number' ? (
            <div>
              {labels.frozen} ({candidate.frozen_market_date ?? '--'}):{' '}
              {candidate.frozen_price.toFixed(2)}
            </div>
          ) : null}
          {candidate.report_authoritative &&
            candidate.account_review?.feedback_target && (
              <TicketFeedback
                key={[
                  candidate.account_review.feedback_target.previous_review_id,
                  candidate.account_review.feedback_target.target_fingerprint,
                  candidate.account_review.feedback_target.ticket_fingerprint,
                ].join(':')}
                signalId={candidate.signal_id}
                day={candidate.decision_date}
                review={candidate.account_review}
                target={candidate.account_review.feedback_target}
                locale={locale}
              />
            )}
          <details className="break-all">
            <summary className="cursor-pointer">{labels.source}</summary>
            <span className="font-mono">{candidate.source_ref}</span>
          </details>
          <CandidateOutcomeView
            outcome={outcomes.get(candidate.source_ref)}
            locale={locale}
          />
        </div>
      ))}
    </div>
  );
}
