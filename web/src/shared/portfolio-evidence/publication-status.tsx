import { useSystemReadinessQuery } from '../api/system-readiness';
import { formatTimestamp, formatValuationTimestamp } from '../format';
import { useCopy } from '../i18n/context';

export function PublicationStatus({
  snapshotId,
  asOf,
  showAsOf = true,
}: {
  snapshotId?: string | null;
  asOf?: string | null;
  showAsOf?: boolean;
}) {
  const { common: copy, explainability } = useCopy();
  const query = useSystemReadinessQuery(Boolean(snapshotId));
  if (!snapshotId) return null;
  const state = query.data?.subsystems?.valuation_read;
  const sameSnapshot = query.data?.valuation_snapshot_id === snapshotId;
  if (sameSnapshot && state?.status === 'ready' && !query.isError) return null;

  // An unknown calendar also returns is_open=false. It cannot explain away a failed publication.
  const session = query.data?.market_session;
  const isClosedSession =
    sameSnapshot &&
    !query.isError &&
    session?.is_open !== true &&
    (session?.status === 'non_trading_day' ||
      session?.status === 'after_close' ||
      session?.status === 'closed' ||
      session?.status === 'holiday');

  const description = query.isError
    ? copy.publicationUnavailable
    : !state || !sameSnapshot
      ? copy.publicationChecking
      : isClosedSession
        ? copy.publicationMarketClosed
        : state.latest_attempt?.status === 'failed'
          ? copy.publicationFailed
          : copy.publicationDegraded;

  const containerClasses = isClosedSession
    ? 'flex flex-wrap items-center gap-x-4 gap-y-1 rounded-[var(--app-radius-control)] border border-[var(--app-divider)] bg-[color-mix(in_srgb,var(--app-surface-raised)_75%,transparent)] px-3 py-2 text-xs text-[var(--app-text)]'
    : 'flex flex-wrap items-center gap-x-4 gap-y-1 rounded-[var(--app-radius-control)] border border-[color-mix(in_srgb,var(--app-warning-indicator)_30%,transparent)] bg-[color-mix(in_srgb,var(--app-warning-indicator)_8%,transparent)] px-3 py-2 text-xs text-[var(--app-text)]';

  return (
    <aside role="status" className={containerClasses}>
      {showAsOf ? (
        <p className="font-medium">
          {copy.valuationAsOf}:{' '}
          <span className="font-mono">{formatValuationTimestamp(asOf)}</span>
        </p>
      ) : null}
      {isClosedSession ? (
        <span
          data-testid="market-closed-valuation-badge"
          className="inline-flex items-center gap-1 rounded-[var(--app-radius-control)] border border-[var(--app-divider)] bg-[var(--app-surface)] px-1.5 py-0.5 text-[length:var(--app-font-size-micro)] font-medium text-[var(--app-text-tertiary)]"
        >
          <span className="inline-block size-1.5 rounded-full bg-[var(--app-text-tertiary)] opacity-60" />
          {explainability.marketClosedShort}
        </span>
      ) : null}
      <p className="text-[var(--app-text-secondary)]">{description}</p>
      {sameSnapshot && state?.latest_attempt?.updated_at && !isClosedSession ? (
        <p className="text-[var(--app-text-tertiary)]">
          {copy.publicationAttempt}:{' '}
          <span className="font-mono">
            {formatTimestamp(state.latest_attempt.updated_at)}
          </span>
        </p>
      ) : null}
    </aside>
  );
}
