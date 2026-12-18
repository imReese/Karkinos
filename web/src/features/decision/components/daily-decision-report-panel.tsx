import {
  FreezeSelectionChanges,
  type SelectionChange,
} from './freeze-selection-changes';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { apiClient } from '../../../shared/api/client';
import { RecommendationScorecard } from './recommendation-scorecard';
import { BuyScreeningNotice, type BuyScreening } from './buy-screening';
import { notificationReceiptLabel } from './ticket-review';
import type { AccountReview, TicketMark } from '../ticket-review-contract';
import { formatPublicCode } from '../../../shared/public-labels';
import { formatInstrumentDisplayLabel } from '../../../shared/instrument-display';
import { StatusBadge } from '../../../shared/ui/workbench';

import {
  CandidateOutcomeView,
  TicketComparison,
  RankingComparison,
  CloseReview,
  type CloseSnapshot,
  OUTCOME_HORIZONS,
  outcomeReason,
  type CandidateOutcome,
  type RankingReview,
} from './daily-decision-outcomes';

const PAGE_SIZE = 20;
const BLOCKED_PAGE_SIZE = 25;
export type DailyReportCandidate = {
  last_observation?: TicketMark | null;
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

export type DailyReportBlockedSignal = {
  kind: 'account_blocked_signal';
  decision_date: string;
  symbol: string;
  strategy_id: string;
  board: string;
  reason: string;
  scan_run_id: string;
  source_ref: string | null;
  frozen_price: number | null;
  frozen_market_date: string | null;
  source_bound: boolean;
  report_authoritative: false;
};

export type DailyReportResearchOperation = {
  kind: 'research_preview';
  market_date: string;
  target_market_date: string | null;
  signal_date: string | null;
  symbol: string;
  operation: string;
  source_ref: string;
  dataset_snapshot_id: string | null;
  formula_fingerprint: string | null;
  frozen_price: number | null;
  research_only: true;
  report_authoritative: false;
};

export type DailyDecisionReport = {
  buy_screening?: BuyScreening | null;
  tracking_active?: boolean;
  close_review?: CloseSnapshot;
  schema_version: 'karkinos.decision.daily_report.v1';
  report_date: string;
  status:
    | 'missing_run'
    | 'failed'
    | 'blocked'
    | 'completed_no_signal'
    | 'formal_candidate';
  calendar_evidence_ref: string;
  preparations: Array<{
    run_id: string;
    status: string;
    reason_codes: string[];
  }>;
  attempts: Array<{
    notification_status?: string;
    run_id: string;
    status: string;
    failure_stage: string | null;
    failure_code: string | null;
    error_type: string | null;
    evidence_refs: string[];
  }>;
  morning_supplements?: Array<{
    selection_change?: SelectionChange;
    run_id: string;
    status: string;
    started_at: string | null;
    finished_at: string | null;
    raw_signal_count: number;
    selected_signals: Array<{
      symbol: string;
      direction: string;
      quote_timestamp: string | null;
    }>;
    blockers: string[];
    preview_only: true;
    authorizes_execution: false;
  }>;
  daily_evidence_runs: Array<{
    run_id: string;
    status: string;
    integrity_valid: boolean;
    decision_outcome: string | null;
    production_gate_status: string | null;
    scan_run_id: string | null;
  }>;
  scans: Array<{
    selection_change?: SelectionChange;
    run_id: string;
    status: string;
    integrity_valid: boolean;
    market_date: string | null;
    selected_signal_count: number;
    raw_signal_count: number;
    normal_no_signal: boolean;
    account_blocked_buys: Array<{
      symbol: string;
      board: string;
      reason: string;
    }>;
    reason_codes: string[];
  }>;
  candidates: DailyReportCandidate[];
  blocked_signals: DailyReportBlockedSignal[];
  blocked_signal_count: number;
  blocked_reason_counts?: Record<string, number>;
  research_previews: Array<{
    run_id: string;
    selection_id: string;
    status: string;
    normalized_research_status?: string;
    research_winner_candidate_id?: string | null;
    dataset_snapshot_id?: string | null;
    formula_fingerprint?: string | null;
    operations: DailyReportResearchOperation[];
    research_only: true;
  }>;
  research_history_status: 'complete' | 'unavailable';
  authoritative_candidate_count: number;
  reason_codes: string[];
  candidate_outcomes?: {
    limit_close_difference?: string | null;
    schema_version: 'karkinos.decision.candidate_outcomes.v1';
    items: CandidateOutcome[];
    ranking_review?: RankingReview | null;
    formal_authoritative_directional_hits: Record<
      (typeof OUTCOME_HORIZONS)[number],
      {
        observed_count: number;
        directional_hit_count: number;
        directional_hit_rate: number | null;
      }
    >;
  };
  read_only: true;
  authorizes_execution: false;
};

type DailyDecisionReportIndex = {
  schema_version: 'karkinos.decision.daily_report_index.v1';
  status: 'complete' | 'partial' | 'unavailable';
  reports: Array<
    Pick<
      DailyDecisionReport,
      | 'buy_screening'
      | 'report_date'
      | 'status'
      | 'authoritative_candidate_count'
      | 'blocked_signal_count'
      | 'reason_codes'
    > & { has_supplement: boolean }
  >;
  has_more: boolean;
  blockers: string[];
};

function useDailyDecisionReportsQuery(page: number) {
  return useQuery({
    queryKey: ['decision', 'daily-reports', page],
    queryFn: () =>
      apiClient<DailyDecisionReportIndex>(
        `/api/decision/daily-reports?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}&summary_only=true`,
      ),
    staleTime: 15_000,
    refetchOnWindowFocus: true,
  });
}

const statusLabels = {
  zh: {
    missing_run: '未形成当日报告',
    failed: '生成失败',
    blocked: '证据阻断',
    completed_no_signal: '完成扫描 · 无信号',
    formal_candidate: '正式候选',
  },
  en: {
    missing_run: 'No daily report',
    failed: 'Generation failed',
    blocked: 'Evidence blocked',
    completed_no_signal: 'Scan complete · no signal',
    formal_candidate: 'Formal candidate',
  },
} as const;

function statusTone(status: DailyDecisionReport['status']) {
  if (status === 'formal_candidate') return 'success';
  if (status === 'completed_no_signal') return 'neutral';
  return 'warning';
}

function MorningSupplementView({
  supplement,
  label,
  locale,
}: {
  supplement: NonNullable<DailyDecisionReport['morning_supplements']>[number];
  label: string;
  locale: 'zh' | 'en';
}) {
  return (
    <div>
      <div className="font-semibold text-[var(--app-text)]">{label}</div>
      <div>
        {supplement.status} ·{' '}
        {supplement.finished_at ?? supplement.started_at ?? '--'}
      </div>
      {supplement.selected_signals.map((signal) => (
        <div key={`${signal.symbol}:${signal.direction}`}>
          {signal.symbol} · {signal.direction} ·{' '}
          {signal.quote_timestamp ?? '--'}
        </div>
      ))}
      {supplement.selection_change && (
        <FreezeSelectionChanges
          change={supplement.selection_change}
          locale={locale}
        />
      )}
      {supplement.blockers.map((blocker) => (
        <div key={blocker}>{formatPublicCode(blocker, locale)}</div>
      ))}
    </div>
  );
}

function reportLabels(locale: 'zh' | 'en') {
  return locale === 'zh'
    ? {
        title: '每日决策记录',
        detail:
          '按当时保存的运行与信号复盘；失败、未运行和研究预览均单独保留。',
        loading: '正在读取每日记录…',
        error: '每日记录读取失败。',
        unavailable: '缺少已核验交易日历，无法确认历史覆盖范围。',
        partial: '更早交易日历未核验，历史覆盖范围不完整。',
        researchUnavailable: '研究记录不可核验，不能判定该日没有研究预览。',
        noCandidate: '当日没有已绑定最终报告的正式候选。',
        formal: '正式信号',
        orphan: '信号未绑定当日最终报告',
        research: '研究预览 · 不构成账户买入建议',
        attempt: '当日尝试',
        morningSupplement: '上午补充决策 · 仅供研究复核，不构成正式早盘候选',
        morningSupplementShort: '上午补跑',
        final: '最终证据',
        scan: '扫描',
        accountBlocked: '账户条件未通过',
        blockedSourceUnavailable: '原始信号未保存完整，无法核验后续表现。',
        reason: '原因',
        failure: '失败阶段',
        previous: '较新日期',
        next: '更早日期',
        source: '来源',
        frozen: '信号日收盘价',
        detailLoading: '正在核验当日复盘…',
        detailError: '当日复盘详情读取失败。',
        outcomeMethod:
          'T+1、5、20 从次一交易日开盘算至目标日收盘，未计费用和分红。冻结报价单独对照，均为模拟观察。受阻信号不计入正式命中率。',
        formalHits: '正式信号方向命中',
        formalCoverage: '正式候选',
        observed: '已评估',
      }
    : {
        title: 'Daily decision history',
        detail:
          'Replays persisted runs and signals. Failures, missing days, and research previews remain distinct.',
        loading: 'Reading daily reports…',
        error: 'Daily reports could not be read.',
        unavailable:
          'A verified trading calendar is needed for history coverage.',
        partial:
          'Older trading calendars are unverified; history coverage is incomplete.',
        researchUnavailable:
          'Research history could not be verified for this day.',
        noCandidate: 'No formal candidate is bound to a final daily report.',
        formal: 'Formal signal',
        orphan: 'Signal not bound to the final daily report',
        research: 'Research preview · not an account buy recommendation',
        attempt: 'Daily attempt',
        morningSupplement:
          'Morning supplemental decision · review-only, not a formal early-window candidate',
        morningSupplementShort: 'Morning supplement',
        final: 'Final evidence',
        scan: 'Scan',
        accountBlocked: 'Account eligibility blocked',
        blockedSourceUnavailable:
          'The frozen raw signal is incomplete, so its later price move cannot be verified.',
        reason: 'Reason',
        failure: 'Failure stage',
        previous: 'Newer dates',
        next: 'Older dates',
        source: 'Source',
        frozen: 'Signal session close',
        detailLoading: 'Verifying this daily report…',
        detailError: 'Daily report detail could not be read.',
        outcomeMethod:
          'T+ moves use the next open through the target close before fees and dividends. Frozen quotes are separate hypothetical marks. Blocked signals do not count as formal hits.',
        formalHits: 'Formal signal directional hits',
        formalCoverage: 'Formal candidates',
        observed: 'Observed',
      };
}

function DecisionRunEvidence({
  report,
  locale,
}: {
  report: DailyDecisionReport;
  locale: 'zh' | 'en';
}) {
  const labels = reportLabels(locale);
  return (
    <details className="min-w-0">
      <summary className="cursor-pointer">
        {locale === 'zh' ? '运行记录与核验依据' : 'Runs and evidence'}
      </summary>
      {report.attempts.map((attempt) => (
        <div key={attempt.run_id}>
          <div>
            {labels.attempt}: {attempt.status}
          </div>
          {attempt.notification_status && (
            <div>
              {notificationReceiptLabel(attempt.notification_status, locale)}
            </div>
          )}
          {attempt.failure_code ? (
            <div>
              {labels.failure}: {attempt.failure_stage ?? '--'} ·{' '}
              {formatPublicCode(attempt.failure_code, locale)}
            </div>
          ) : null}
          <div className="break-all font-mono">{attempt.run_id}</div>
        </div>
      ))}
      {(report.morning_supplements ?? []).map((supplement) => (
        <MorningSupplementView
          key={supplement.run_id}
          supplement={supplement}
          label={labels.morningSupplement}
          locale={locale}
        />
      ))}
      {report.daily_evidence_runs.map((run) => (
        <div key={run.run_id}>
          {labels.final}: {run.status} · {run.decision_outcome ?? '--'}
          <div className="break-all font-mono">{run.run_id}</div>
        </div>
      ))}
      {report.scans.map((scan) => (
        <div key={scan.run_id}>
          {labels.scan}: {scan.status} · {scan.selected_signal_count}
          <div className="break-all font-mono">{scan.run_id}</div>
        </div>
      ))}
    </details>
  );
}

function ReportBlockers({
  report,
  locale,
}: {
  report: DailyDecisionReport;
  locale: 'zh' | 'en';
}) {
  const labels = reportLabels(locale);
  return (
    <>
      {' '}
      {report.scans.map((scan) =>
        scan.integrity_valid && scan.selection_change ? (
          <FreezeSelectionChanges
            key={scan.run_id}
            change={scan.selection_change}
            locale={locale}
          />
        ) : null,
      )}
      {Array.from(
        new Set(
          report.reason_codes
            .filter((code) => !code.startsWith('account_buy_blocked:'))
            .map((code) =>
              outcomeReason(
                code.replace(/^promoted_strategy_universe_scan:/, ''),
                locale,
              ),
            ),
        ),
      )
        .slice(0, 5)
        .map((reason) => (
          <div key={reason} className="text-[var(--app-warning-text)]">
            {labels.reason} · {reason}
          </div>
        ))}
    </>
  );
}

export function DailyDecisionReportPanel({ locale }: { locale: 'zh' | 'en' }) {
  const [page, setPage] = useState(0);
  const reportsQuery = useDailyDecisionReportsQuery(page);
  const [expandedDate, setExpandedDate] = useState<string | null>(null);
  const [blockedOffset, setBlockedOffset] = useState(0);
  const detailQuery = useQuery({
    queryKey: ['decision', 'daily-report', expandedDate, blockedOffset],
    queryFn: () =>
      apiClient<DailyDecisionReport>(
        `/api/decision/daily-reports/${expandedDate}?blocked_limit=${BLOCKED_PAGE_SIZE}&blocked_offset=${blockedOffset}`,
      ),
    enabled: expandedDate !== null,
    staleTime: 15_000,
    refetchInterval: (query) =>
      query.state.data?.tracking_active ? 60_000 : false,
  });
  const labels = reportLabels(locale);

  return (
    <section data-testid="daily-decision-report-panel" className="min-w-0">
      <div className="app-product-mark">{labels.title}</div>
      <p className="app-muted mt-1 text-xs leading-5">{labels.detail}</p>
      <RecommendationScorecard locale={locale} />
      {reportsQuery.isLoading ? (
        <p role="status" className="app-muted mt-3 text-sm">
          {labels.loading}
        </p>
      ) : reportsQuery.isError || !reportsQuery.data ? (
        <p role="alert" className="app-error-text mt-3 text-sm">
          {labels.error}
        </p>
      ) : reportsQuery.data.status === 'unavailable' ? (
        <p role="status" className="app-muted mt-3 text-sm">
          {labels.unavailable}
        </p>
      ) : (
        <>
          {reportsQuery.data.status === 'partial' ? (
            <p role="status" className="app-muted mt-3 text-xs">
              {labels.partial}
            </p>
          ) : null}
          <div className="mt-3 max-h-[28rem] divide-y divide-[var(--app-divider)] overflow-y-auto border-y border-[var(--app-divider)] pr-1">
            {reportsQuery.data.reports.map((report) => {
              const expanded = expandedDate === report.report_date;
              const visible =
                expanded && detailQuery.data?.report_date === report.report_date
                  ? detailQuery.data
                  : null;
              const outcomes = new Map(
                visible?.candidate_outcomes?.items
                  .filter((item) => item.source_ref)
                  .map((item) => [item.source_ref, item]) ?? [],
              );
              return (
                <div key={report.report_date} className="py-2.5">
                  <button
                    type="button"
                    className="flex w-full min-w-0 items-center justify-between gap-3 text-left"
                    aria-expanded={expanded}
                    onClick={() => {
                      setBlockedOffset(0);
                      setExpandedDate(expanded ? null : report.report_date);
                    }}
                  >
                    <span className="font-mono text-xs tabular-nums text-[var(--app-text)]">
                      {report.report_date}
                    </span>
                    <span className="flex min-w-0 items-center gap-2">
                      {report.blocked_signal_count > 0 ? (
                        <span className="app-muted text-xs">
                          {labels.accountBlocked} ·{' '}
                          {report.blocked_signal_count}
                        </span>
                      ) : null}
                      {report.has_supplement ? (
                        <span className="text-xs text-[var(--app-text-secondary)]">
                          {labels.morningSupplementShort}
                        </span>
                      ) : null}
                      <StatusBadge
                        tone={statusTone(visible?.status ?? report.status)}
                      >
                        {statusLabels[locale][visible?.status ?? report.status]}
                      </StatusBadge>
                    </span>
                  </button>
                  <BuyScreeningNotice
                    screen={(visible ?? report).buy_screening}
                    detailed={Boolean(visible)}
                    locale={locale}
                  />
                  {expanded && detailQuery.isLoading ? (
                    <p role="status">{labels.detailLoading}</p>
                  ) : null}
                  {expanded && detailQuery.isError ? (
                    <p role="alert">{labels.detailError}</p>
                  ) : null}
                  {visible ? (
                    <div className="mt-3 space-y-3 text-xs leading-5 text-[var(--app-text-secondary)]">
                      <ReportBlockers report={visible} locale={locale} />
                      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
                        {visible.candidates.length > 0 ? (
                          <RankingComparison
                            day={visible.report_date}
                            locale={locale}
                          />
                        ) : null}
                        <details className="min-w-0 max-w-xl">
                          <summary className="cursor-pointer">
                            {locale === 'zh'
                              ? '观察口径'
                              : 'Observation method'}
                          </summary>
                          <p>{labels.outcomeMethod}</p>
                        </details>
                      </div>
                      <DecisionRunEvidence report={visible} locale={locale} />
                      <CloseReview
                        snapshot={visible.close_review}
                        difference={
                          visible.candidate_outcomes?.limit_close_difference
                        }
                        locale={locale}
                      />
                      {visible.candidates.length === 0 ? (
                        <p>{labels.noCandidate}</p>
                      ) : (
                        <div className="grid min-w-0 gap-3 lg:grid-cols-2">
                          {visible.candidates.map((candidate) => (
                            <div
                              key={candidate.source_ref}
                              className="min-w-0 border-t border-[var(--app-divider)] pt-2"
                            >
                              <span className="font-semibold text-[var(--app-text)]">
                                {formatInstrumentDisplayLabel(candidate)} ·{' '}
                                {locale === 'zh' &&
                                candidate.direction === 'buy'
                                  ? '买入'
                                  : locale === 'zh' &&
                                      candidate.direction === 'sell'
                                    ? '卖出'
                                    : candidate.direction}
                              </span>{' '}
                              ·{' '}
                              {candidate.report_authoritative
                                ? labels.formal
                                : labels.orphan}
                              {candidate.report_authoritative &&
                              candidate.account_review ? (
                                <TicketComparison
                                  referenceDate={candidate.frozen_market_date}
                                  referenceClose={candidate.frozen_price}
                                  review={candidate.account_review}
                                  observation={candidate.last_observation}
                                  difference={
                                    outcomes.get(candidate.source_ref)
                                      ?.limit_close_difference
                                  }
                                  locale={locale}
                                />
                              ) : typeof candidate.frozen_price === 'number' ? (
                                <div>
                                  {labels.frozen} (
                                  {candidate.frozen_market_date ?? '--'}):{' '}
                                  {candidate.frozen_price.toFixed(2)}
                                </div>
                              ) : null}
                              <details className="break-all">
                                <summary className="cursor-pointer">
                                  {labels.source}
                                </summary>
                                <span className="font-mono">
                                  {candidate.source_ref}
                                </span>
                              </details>
                              <CandidateOutcomeView
                                outcome={outcomes.get(candidate.source_ref)}
                                locale={locale}
                              />
                            </div>
                          ))}
                        </div>
                      )}
                      {visible.research_previews.flatMap((research) =>
                        research.operations.map((operation) => (
                          <div key={operation.source_ref}>
                            <span className="font-semibold text-[var(--app-text)]">
                              {formatInstrumentDisplayLabel(operation)} ·{' '}
                              {operation.operation}
                            </span>{' '}
                            · {labels.research}
                            <div className="break-all font-mono">
                              {labels.source}: {operation.source_ref}
                            </div>
                            <CandidateOutcomeView
                              outcome={outcomes.get(operation.source_ref)}
                              locale={locale}
                            />
                          </div>
                        )),
                      )}
                      {visible?.candidate_outcomes
                        ? OUTCOME_HORIZONS.map((horizon) => {
                            const hits =
                              visible.candidate_outcomes!
                                .formal_authoritative_directional_hits[horizon];
                            return hits &&
                              visible.authoritative_candidate_count ? (
                              <div key={horizon}>
                                {labels.formalHits} {horizon}:{' '}
                                {hits.directional_hit_count}/
                                {hits.observed_count} · {labels.formalCoverage}{' '}
                                {visible.authoritative_candidate_count} ·{' '}
                                {labels.observed} {hits.observed_count}
                              </div>
                            ) : null;
                          })
                        : null}
                      {visible.research_history_status === 'unavailable' ? (
                        <p>{labels.researchUnavailable}</p>
                      ) : null}
                      {visible.blocked_signal_count > 0 ? (
                        <section className="space-y-2 border-t border-[var(--app-divider)] pt-3">
                          <div className="font-semibold">
                            {labels.accountBlocked} ·{' '}
                            {visible.blocked_signal_count}
                          </div>
                          <div className="flex flex-wrap gap-3">
                            {Object.entries(
                              visible.blocked_reason_counts ?? {},
                            ).map(([reason, count]) => (
                              <span key={reason}>
                                {outcomeReason(reason, locale)} · {count}
                              </span>
                            ))}
                          </div>
                          {visible.blocked_signal_count > BLOCKED_PAGE_SIZE ? (
                            <div className="flex items-center gap-3">
                              <button
                                type="button"
                                className="app-button-secondary px-2 py-1 disabled:opacity-50"
                                disabled={blockedOffset === 0}
                                onClick={() =>
                                  setBlockedOffset(
                                    Math.max(
                                      0,
                                      blockedOffset - BLOCKED_PAGE_SIZE,
                                    ),
                                  )
                                }
                              >
                                {locale === 'zh' ? '上一页' : 'Previous'}
                              </button>
                              <span className="tabular-nums">
                                {blockedOffset + 1}–
                                {blockedOffset + visible.blocked_signals.length}{' '}
                                / {visible.blocked_signal_count}
                              </span>
                              <button
                                type="button"
                                className="app-button-secondary px-2 py-1 disabled:opacity-50"
                                disabled={
                                  blockedOffset + BLOCKED_PAGE_SIZE >=
                                  visible.blocked_signal_count
                                }
                                onClick={() =>
                                  setBlockedOffset(
                                    blockedOffset + BLOCKED_PAGE_SIZE,
                                  )
                                }
                              >
                                {locale === 'zh' ? '下一页' : 'Next'}
                              </button>
                            </div>
                          ) : null}
                          {visible.blocked_signals.map((item, index) => (
                            <div
                              key={`${item.scan_run_id}:${item.symbol}:${index}`}
                            >
                              <span className="font-semibold text-[var(--app-text)]">
                                {formatInstrumentDisplayLabel(item)}
                              </span>{' '}
                              · {labels.accountBlocked} · {item.board} ·{' '}
                              {outcomeReason(item.reason, locale)}
                              {typeof item.frozen_price === 'number' ? (
                                <div>
                                  {labels.frozen} (
                                  {item.frozen_market_date ?? '--'}
                                  ): {item.frozen_price.toFixed(2)}
                                </div>
                              ) : null}
                              {item.source_ref ? (
                                <div className="break-all font-mono">
                                  {labels.source}: {item.source_ref}
                                </div>
                              ) : null}
                              {!item.source_bound ? (
                                <div>{labels.blockedSourceUnavailable}</div>
                              ) : null}
                              <CandidateOutcomeView
                                outcome={outcomes.get(item.source_ref)}
                                locale={locale}
                              />
                            </div>
                          ))}
                        </section>
                      ) : null}
                      <div className="break-all font-mono">
                        {labels.source}: {visible.calendar_evidence_ref}
                      </div>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
          <div className="mt-3 flex justify-end gap-2">
            <button
              type="button"
              className="app-button-secondary rounded-[var(--app-radius-control)] px-3 py-1.5 text-xs disabled:opacity-50"
              disabled={page === 0}
              onClick={() => {
                setExpandedDate(null);
                setPage((value) => value - 1);
              }}
            >
              {labels.previous}
            </button>
            <button
              type="button"
              className="app-button-secondary rounded-[var(--app-radius-control)] px-3 py-1.5 text-xs disabled:opacity-50"
              disabled={!reportsQuery.data.has_more}
              onClick={() => {
                setExpandedDate(null);
                setPage((value) => value + 1);
              }}
            >
              {labels.next}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
