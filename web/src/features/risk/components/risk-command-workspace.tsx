import {
  formatValuationTimestamp,
  selectValuationTimestamp,
} from '../../../shared/format';
import { formatPublicStatus } from '../../../shared/public-labels';
import {
  EvidenceIdentityDisclosure,
  ExceptionList,
} from '../../../shared/ui/workbench';
import { formatRiskNextStep } from '../model/risk-presentation';
import type { RiskPageController } from '../model/use-risk-page-controller';
import { riskExceptionLabels } from './risk-loading-workspace';

export function RiskCommandWorkspace({
  controller,
}: {
  controller: RiskPageController;
}) {
  const { copy, locale, state } = controller;
  if (!state.data) return null;

  return (
    <section
      data-testid="risk-blocking-register"
      className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-3"
    >
      <div>
        <h2 className="app-type-section-title text-[var(--app-text)]">
          {copy.riskPage.blockingRegister}
        </h2>
        <p className="sr-only">{copy.riskPage.blockingRegisterDetail}</p>
      </div>
      <div className="col-span-full min-w-0">
        <ExceptionList
          ariaLabel={copy.riskPage.blockingRegister}
          emptyState={copy.riskPage.noBlockingItems}
          density="compact"
          labels={riskExceptionLabels(locale)}
          items={controller.activeRiskItems}
          className="[&>li>dl]:grid-cols-2 2xl:[&>li>dl]:grid-cols-4"
        />
        {controller.activeRiskItems.length > 0 ? (
          <dl
            data-testid="risk-resolution-guidance"
            className="grid grid-cols-2 gap-3 border-b border-[var(--app-divider)] px-3 py-2.5 text-xs"
          >
            <div className="min-w-0">
              <dt className="app-type-overline text-[var(--app-text-tertiary)]">
                {locale === 'zh' ? '统一解除条件' : 'Shared unblock condition'}
              </dt>
              <dd className="app-type-compact mt-0.5 text-[var(--app-text-secondary)] [overflow-wrap:anywhere]">
                {copy.riskPage.clearsWithNewProjection}
              </dd>
            </div>
            <div className="min-w-0">
              <dt className="app-type-overline text-[var(--app-text-tertiary)]">
                {locale === 'zh' ? '安全下一步' : 'Safe next step'}
              </dt>
              <dd className="app-type-compact mt-0.5 text-[var(--app-text-secondary)] [overflow-wrap:anywhere]">
                {formatRiskNextStep(state.data.next_step, locale)}
              </dd>
            </div>
          </dl>
        ) : null}
      </div>
      <div className="col-start-2 row-start-1 justify-self-end">
        <EvidenceIdentityDisclosure
          triggerLabel={copy.common.viewEvidenceIdentity}
          title={copy.common.evidenceIdentityTitle}
          description={copy.common.evidenceIdentityDescription}
          closeLabel={copy.common.closeEvidenceIdentity}
          copyLabel={copy.common.copyEvidenceValue}
          copiedLabel={copy.common.evidenceValueCopied}
          fields={[
            {
              label: copy.common.valuationSnapshot,
              value: state.data.summary.valuation_snapshot_id ?? '--',
              mono: true,
            },
            {
              label: copy.common.ledgerCutoff,
              value: state.data.summary.ledger_cutoff_id ?? '--',
              mono: true,
            },
            {
              label: copy.common.valuationAsOf,
              value: formatValuationTimestamp(
                selectValuationTimestamp(state.data.summary),
              ),
              mono: true,
            },
            {
              label: copy.common.valuationStatus,
              value: formatPublicStatus(
                state.data.summary.valuation_status ??
                  state.data.summary.quote_status,
                locale,
              ),
            },
          ]}
        />
      </div>
    </section>
  );
}
