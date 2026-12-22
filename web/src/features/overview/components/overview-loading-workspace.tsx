import { useCopy } from '../../../shared/i18n/context';
import { usePreferences } from '../../../shared/preferences/context';
import { overviewPresentation } from '../model/overview-presentation';

export function RecommendationPlaceholder() {
  const copy = useCopy();
  return (
    <section className="order-first min-w-0 xl:order-none" aria-busy="true">
      <h2 className="app-type-section-title flex min-h-9 items-center border-b border-[var(--app-divider)]">
        {copy.overview.dashboard.strategyRecommendationTitle}
      </h2>
      <div aria-hidden="true" className="mt-4 space-y-4">
        <span className="overview-loading-block h-4 w-2/3" />
        <span className="overview-loading-block h-5 w-1/2" />
        <span className="overview-loading-block h-4 w-5/6" />
      </div>
    </section>
  );
}

export function HoldingsPlaceholder() {
  const { locale } = usePreferences();
  return (
    <section className="min-w-0" aria-busy="true">
      <h2 className="app-type-section-title mb-4">
        {overviewPresentation[locale].holdings}
      </h2>
      <div
        aria-hidden="true"
        className="divide-y divide-[var(--app-divider)] border-y border-[var(--app-divider)]"
      >
        {Array.from({ length: 3 }, (_, i) => (
          <div
            key={i}
            className="flex min-h-12 items-center justify-between gap-4"
          >
            <span className="overview-loading-block h-4 w-1/3" />
            <span className="overview-loading-block h-4 w-1/5" />
            <span className="overview-loading-block h-4 w-1/6" />
          </div>
        ))}
      </div>
    </section>
  );
}
