import { useState } from 'react';

import { useCopy } from '../../../shared/i18n/context';
import {
  useAccountStateQuery,
  useEquityCurveSeriesQuery,
  useExplainabilityQuery,
  useMarketCalendarQuery,
  useDailyTradingPlanQuery,
  useResearchSimulationPreviewQuery,
  usePublishedTicketsQuery,
  publishedTicket,
  type EquityCurveRange,
} from '../overview-feature-boundary';

export type OverviewAnalysisView = 'curve' | 'calendar';

export function useOverviewPageController() {
  const copy = useCopy();
  const [analysisView, setAnalysisView] =
    useState<OverviewAnalysisView>('curve');
  const [equityCurveRange, setEquityCurveRange] =
    useState<EquityCurveRange>('all');
  const [researchPreviewOpen, setResearchPreviewOpen] = useState(false);
  const account = useAccountStateQuery({ includePlan: true });
  const accountReady = Boolean(account.data);
  const marketSession = account.data?.overview.market_session;
  const marketClosed =
    marketSession?.calendar_verified === true &&
    marketSession.status === 'non_trading_day';
  const equityCurve = useEquityCurveSeriesQuery(equityCurveRange, accountReady);
  const explainability = useExplainabilityQuery(
    undefined,
    accountReady && analysisView === 'calendar',
  );
  const calendarYear =
    marketSession?.market_date?.slice(0, 4) ||
    new Date().getFullYear().toString();
  const marketCalendar = useMarketCalendarQuery(
    calendarYear,
    'SSE',
    accountReady && analysisView === 'calendar',
  );
  const publication = usePublishedTicketsQuery(!marketClosed);
  const earlyTicket =
    !accountReady && !publication.isError
      ? publishedTicket(publication.data)
      : null;
  const tradingPlan = useDailyTradingPlanQuery(accountReady);
  const researchPreview = useResearchSimulationPreviewQuery(
    accountReady &&
      researchPreviewOpen &&
      !tradingPlan.data?.research_simulation_preview,
  );
  return {
    copy,
    account,
    equityCurve,
    explainability,
    marketCalendar,
    tradingPlan,
    researchPreview,
    setResearchPreviewOpen,
    publication,
    earlyTicket,
    marketClosed,
    analysisView,
    setAnalysisView,
    equityCurveRange,
    setEquityCurveRange,
  };
}
