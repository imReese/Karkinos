import { MorningTicketReview } from './ticket-review';
import {
  DecisionCockpitContent,
  DecisionHistoryDisclosure,
} from './decision-cockpit-content';
import {
  DecisionCockpitError,
  DecisionCockpitLoading,
} from './decision-cockpit-states';
import { useDecisionCockpitWorkspace } from './use-decision-cockpit-workspace';

export function DecisionCockpitPage() {
  const model = useDecisionCockpitWorkspace();
  if (model.loading || model.error || model.publicationChanged) {
    return (
      <>
        {model.ticket && (
          <section className="app-workbench-route min-w-0">
            <p role="status" className="text-sm font-medium">
              {model.locale === 'zh'
                ? '仅展示已发布票据 · 完整复核前不可确认'
                : 'Published tickets only · confirmation requires a current review'}
            </p>
            <MorningTicketReview ticket={model.ticket} locale={model.locale} />
          </section>
        )}
        {model.loading && <DecisionCockpitLoading />}
        {model.error && <DecisionCockpitError error={model.error} />}
        {model.publicationChanged && (
          <section className="app-workbench-route space-y-3">
            <p role="status" className="text-[var(--app-warning-text)]">
              {model.locale === 'zh'
                ? '最新发布记录与当前计划不一致，已暂停人工确认。'
                : 'The latest publication and plan differ. Manual confirmation is paused.'}
            </p>
            <button
              type="button"
              className="app-button-secondary"
              disabled={model.today.isFetching}
              onClick={() => void model.today.refetch()}
            >
              {model.locale === 'zh' ? '重新核验计划' : 'Recheck plan'}
            </button>
          </section>
        )}
        {!model.loading && <DecisionHistoryDisclosure locale={model.locale} />}
      </>
    );
  }
  return <DecisionCockpitContent model={model} />;
}
