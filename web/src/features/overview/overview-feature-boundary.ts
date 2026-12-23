/** Read projections and presentation owned by adjacent features. */
export {
  BuyScreeningNotice,
  screeningSummary,
  screeningIncomplete,
  type BuyScreening,
} from '../decision/components/buy-screening';
export {
  MorningTicketReview,
  NotificationChannel,
  quoteTime,
} from '../decision/components/ticket-review';
export {
  publishedTicket,
  resolveTicketReview,
} from '../decision/components/ticket-review-model';
export {
  usePlanReview,
  tradingPlanBlockerLabel,
} from '../decision/components/decision-trading-plan-model';
export {
  useAccountStateQuery,
  useEquityCurveSeriesQuery,
  useExplainabilityQuery,
} from '../account/api';
export type {
  AccountOverview,
  AccountStateResponse,
  EquityCurveRange,
  ExplainabilityResponse,
} from '../account/api';
export { EquityCurveSkeleton } from '../account/components/equity-curve-card';
export { OverviewEquityCurve } from '../account/components/overview-equity-curve';
export { ReturnCalendarCard } from '../account/components/return-calendar-card';
export type { PortfolioSnapshot } from '../portfolio/api';
export { PositionsTable } from '../portfolio/components/positions-table';
export { resolvePositionAssetClass } from '../portfolio/components/positions-table-model';
export {
  useMarketCalendarQuery,
  type MarketCalendarSnapshot,
} from '../market/api';
export {
  useDailyTradingPlanQuery,
  useResearchSimulationPreviewQuery,
  usePublishedTicketsQuery,
} from '../decision/api';
export type {
  DailyTradingPlanResponse,
  DecisionResponse,
  PublishedTicketSummary,
  ResearchSimulationPreview,
} from '../decision/api';
export {
  operationsSubsystemLabel,
  operationsNextActionLabel,
  operationsTargetHref,
} from '../operations/presentation';
export {
  useEtfRotationDashboardQuery,
  useExecuteEtfRotationOrdersMutation,
} from '../trading/api-etf-rotation';
export type {
  EtfRotationDashboardResponse,
  EtfStrategyMetrics,
  EtfRebalanceOrder,
  EtfPaperBookSummary,
} from '../trading/api-etf-rotation';
