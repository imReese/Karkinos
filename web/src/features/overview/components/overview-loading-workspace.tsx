import type { AppCopy } from '../../../shared/i18n/context';
import { formatDate } from '../../../shared/format';
import { usePreferences } from '../../../shared/preferences/context';
import { EvidenceState } from '../../../shared/ui/workbench';
import {
  MorningTicketReview,
  NotificationChannel,
  type PublishedTicketSummary,
} from '../overview-feature-boundary';

export function PendingTicketReview({
  ticket,
  channel,
}: {
  ticket: NonNullable<PublishedTicketSummary['ticket_review']>;
  channel: PublishedTicketSummary['notification'];
}) {
  const { locale } = usePreferences();
  return (
    <section
      className="mx-auto max-w-xl py-4"
      data-testid="overview-published-tickets"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
        <h2 className="font-semibold">
          {locale === 'zh' ? '早盘记录 · 只读' : 'Morning review · Read only'}
        </h2>
        <span className="app-muted tabular-nums">{formatDate(ticket.day)}</span>
      </div>
      <p
        role="status"
        className="mt-1 text-xs text-[var(--app-text-secondary)]"
      >
        {locale === 'zh'
          ? '当前账户与行情尚未核验，暂不可人工复核。'
          : 'Current account and quote checks are pending. Manual review is unavailable.'}
      </p>
      <MorningTicketReview ticket={ticket} locale={locale} />
      <NotificationChannel channel={channel} locale={locale} />
    </section>
  );
}

export function OverviewLoadingWorkspace({ copy }: { copy: AppCopy }) {
  return (
    <div
      className="min-w-0 space-y-6 pt-4"
      data-testid="overview-loading-workspace"
      aria-busy="true"
    >
      <EvidenceState kind="loading" title={copy.overview.loading} />

      <div aria-hidden="true" className="min-w-0 space-y-6">
        <section className="min-w-0 border-b border-[var(--app-divider)] pb-6">
          <div className="space-y-4 py-2">
            <span className="overview-loading-block h-3 w-24" />
            <div className="flex flex-wrap items-end gap-4">
              <span className="overview-loading-block h-12 w-56 max-w-full sm:w-72" />
              <span className="overview-loading-block h-6 w-28 rounded-full" />
              <span className="overview-loading-block h-6 w-36 rounded-full" />
            </div>
            <span className="overview-loading-block h-3 w-48 max-w-full" />
            <div className="grid grid-cols-2 divide-x divide-y divide-[var(--app-divider)] overflow-hidden rounded-xl border border-[var(--app-divider)] sm:grid-cols-4 sm:divide-y-0">
              {Array.from({ length: 4 }, (_, index) => (
                <div key={index} className="min-w-0 space-y-2 px-3 py-3">
                  <span className="overview-loading-block h-2 w-16" />
                  <span className="overview-loading-block h-4 w-24 max-w-full" />
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="min-w-0 border-b border-[var(--app-divider)] pb-6">
          <div className="grid min-w-0 items-start gap-6 xl:grid-cols-[minmax(0,2fr)_minmax(320px,1fr)]">
            <div className="min-w-0">
              <div className="flex gap-4 border-b border-[var(--app-divider)] pb-3">
                <span className="overview-loading-block h-4 w-20" />
                <span className="overview-loading-block h-4 w-20" />
              </div>
              <div className="flex h-56 min-w-0 flex-col justify-between py-5 sm:h-72 xl:h-96">
                <span className="overview-loading-block h-3 w-28" />
                <span className="overview-loading-block h-2 w-full opacity-60" />
                <span className="overview-loading-block h-2 w-full opacity-60" />
                <span className="overview-loading-block h-2 w-full opacity-60" />
                <span className="overview-loading-block h-2 w-2/3 opacity-60" />
              </div>
            </div>

            <div className="min-w-0">
              <div className="flex justify-between border-b border-[var(--app-divider)] pb-3">
                <span className="overview-loading-block h-4 w-24" />
                <span className="overview-loading-block h-4 w-16" />
              </div>
              <div className="mt-4 space-y-4 rounded-xl border border-[var(--app-divider)] p-4">
                <span className="overview-loading-block h-5 w-20 rounded" />
                <div className="space-y-3">
                  <span className="overview-loading-block h-4 w-40" />
                  <span className="overview-loading-block h-4 w-28" />
                </div>
              </div>
            </div>
          </div>
        </section>

        <section className="min-w-0 border-b border-[var(--app-divider)] pb-6">
          <span className="overview-loading-block mb-4 h-5 w-28" />
          <div className="divide-y divide-[var(--app-divider)] border-y border-[var(--app-divider)]">
            {Array.from({ length: 3 }, (_, index) => (
              <div
                key={index}
                className="flex min-h-12 min-w-0 items-center justify-between gap-4 py-3"
              >
                <span className="overview-loading-block h-4 w-32 max-w-[55%]" />
                <span className="overview-loading-block h-4 w-20" />
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
