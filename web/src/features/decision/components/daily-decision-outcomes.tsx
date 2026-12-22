import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { apiClient } from '../../../shared/api/client';
import { formatCurrency, formatTimestamp } from '../../../shared/format';
import { quoteTime } from './ticket-review';
import { TicketAnalysis } from './ticket-analysis';
import type {
  AccountReview,
  TicketMark,
  TicketTiming,
  PriceAttribution,
} from '../ticket-review-contract';
import { formatPublicCode } from '../../../shared/public-labels';

export const OUTCOME_HORIZONS = ['T+1', 'T+5', 'T+20'] as const;

type CandidateHorizon = {
  status: 'observed' | 'pending' | 'unavailable';
  reason_code?: string;
  price_move_pct?: number;
  matched_market?: {
    matched_count: number;
    entry_count: number;
    mean_move_pct: number | null;
  };
  excess_pct_points?: number;
  close_drawdown_pct?: number;
  from_quote_pct?: number;
  from_decision_close_pct?: number;
  quote_cost_scenario?: {
    quantity: number;
    quantity_basis: 'one_lot' | 'scan_reservation';
    net_move_pct: number;
    slippage_bps_per_side: number;
  };
  entry_open?: string;
  horizon_close?: string;
  horizon_receipt_fingerprint?: string;
};

export type CandidateOutcome = {
  source_ref: string | null;
  limit_close_difference?: string | null;
  observation_group?: 'formal' | 'diagnostic';
  decision_quote?: {
    price: string;
    timestamp: string;
    provider: string;
    run_id: string;
    close_move_pct: number | null;
  };
  anchor_status: 'verified' | 'unavailable';
  reason_code?: string;
  anchor: { receipt_fingerprint: string } | null;
  horizons: Record<(typeof OUTCOME_HORIZONS)[number], CandidateHorizon>;
};

const executionLabels: Record<string, [string, string]> = {
  filled: ['全部成交', 'Filled'],
  reported_filled: ['自报全部执行', 'Reported full'],
  reported_partial: ['自报部分执行', 'Reported partial'],
  partial: ['部分成交', 'Partial'],
  over_plan: ['超计划成交', 'Over plan'],
  order_recorded_no_fill: ['有订单未关联成交', 'Orders without linked fills'],
  confirmed_not_executed: ['确认未操作', 'Confirmed skipped'],
  no_linked_record: ['暂无关联记录', 'No linked records'],
  review_changed: ['证据变化', 'Review changed'],
  unavailable: ['待核验', 'Unverified'],
};

export function executionLabel(status: string, locale: 'zh' | 'en') {
  return (executionLabels[status] ?? executionLabels.unavailable)[
    locale === 'zh' ? 0 : 1
  ];
}

export function executionSummary(
  counts: Record<string, number>,
  locale: 'zh' | 'en',
) {
  return Object.entries(counts)
    .map(([key, n]) => executionLabel(key, locale) + ' ' + n)
    .join(' · ');
}

export type CloseSnapshot = {
  as_of: string;
  limit_close_difference: string;
  execution_counts: Record<string, number>;
};
export function CloseReview({
  snapshot,
  difference,
  locale,
}: {
  snapshot?: CloseSnapshot;
  difference?: string | null;
  locale: 'zh' | 'en';
}) {
  const zh = locale === 'zh';
  return (
    <>
      {snapshot && (
        <p className="app-muted text-xs tabular-nums">
          {zh ? '自动收盘复盘' : 'Automatic close review'} ·{' '}
          {formatTimestamp(snapshot.as_of)} ·{' '}
          {executionSummary(snapshot.execution_counts, locale)}
          {snapshot.limit_close_difference !== difference && (
            <>
              {' '}
              · {zh
                ? '当时的假设差额'
                : 'Hypothetical difference at capture'}{' '}
              {formatCurrency(Number(snapshot.limit_close_difference), {
                signDisplay: 'exceptZero',
              })}
            </>
          )}
        </p>
      )}
      {difference != null && (
        <div className="my-3 border-l-2 border-[var(--app-accent)] pl-3 tabular-nums">
          <p className="font-semibold text-[var(--app-text)]">
            {zh
              ? '假设全部按限价成交，收盘较原仓位'
              : 'All at limit vs. unchanged holdings at close'}{' '}
            {formatCurrency(Number(difference), { signDisplay: 'exceptZero' })}
          </p>
          <p className="text-xs">
            {zh
              ? '已扣本次预计费用，仅供复盘。实际盈亏以账户账本为准。'
              : 'Includes estimated fees for these trades. See the ledger for actual P/L.'}
          </p>
        </div>
      )}
    </>
  );
}

export function TicketComparison({
  timing,
  attribution,
  referenceClose,
  referenceDate,
  observation,
  review,
  difference,
  locale,
}: {
  observation?: TicketMark | null;
  referenceClose?: number | null;
  referenceDate?: string | null;
  review: AccountReview;
  timing?: TicketTiming;
  attribution?: PriceAttribution;
  difference?: string | null;
  locale: 'zh' | 'en';
}) {
  const zh = locale === 'zh';
  const { plan, actual } = review;
  const labels = {
    no_linked_record: zh ? '暂无关联记录' : 'No linked records',
    order_recorded_no_fill: zh
      ? '有订单，暂无关联成交'
      : 'Order recorded, no linked fills',
    confirmed_not_executed: zh ? '人工确认未操作' : 'Confirmed no action',
    review_changed: zh
      ? '复核证据已变化，请重新核对'
      : 'Review evidence changed',
    unavailable: zh ? '成交证据待核验' : 'Execution evidence unavailable',
  };
  return (
    <div className="my-2 space-y-1 text-sm tabular-nums">
      {referenceDate && referenceClose != null && (
        <p className="app-muted text-xs">
          {zh ? '信号收盘价' : 'Signal close'} · {referenceDate} ·{' '}
          {formatCurrency(referenceClose)}
        </p>
      )}
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span>
          {zh ? '早盘限价' : 'Morning limit'}{' '}
          {plan.quote_timestamp && quoteTime(plan.quote_timestamp)} ·{' '}
          {plan.quantity} {zh ? '股' : 'shares'} ×{' '}
          {formatCurrency(Number(plan.limit_price))}
        </span>
        <b className="text-[var(--app-text)]">
          {formatCurrency(Number(plan.gross_amount))}
        </b>
      </div>
      <div>
        {zh ? '账户' : 'Account'} ·{' '}
        {actual.status === 'fills_linked' ? (
          <span>
            {Number(actual.quantity) < plan.quantity
              ? zh
                ? '部分成交'
                : 'Partially filled'
              : Number(actual.quantity) > plan.quantity
                ? zh
                  ? '成交超出计划'
                  : 'Filled above plan'
                : zh
                  ? '已关联成交'
                  : 'Linked fills'}{' '}
            {Number(actual.quantity)} {zh ? '股' : 'shares'} ·{' '}
            {zh ? '均价' : 'Avg.'}{' '}
            {formatCurrency(Number(actual.average_price), {
              maximumFractionDigits: 4,
            })}
            {actual.commission != null && (
              <>
                {' '}
                · {zh ? '记录佣金' : 'Recorded commission'}{' '}
                {formatCurrency(Number(actual.commission))}
              </>
            )}
          </span>
        ) : (
          labels[actual.status]
        )}
      </div>
      {observation !== undefined && (
        <p className="app-muted text-xs">
          {observation ? (
            <>
              {zh ? '发布后观察价' : 'Post-publication mark'} ·{' '}
              {quoteTime(observation.timestamp)} ·{' '}
              {formatCurrency(Number(observation.price))} ·{' '}
              {zh ? '较原限价' : 'vs. original limit'}{' '}
              {displayReturn(observation.change_from_limit_pct)} ·{' '}
              {observation.provider}
            </>
          ) : zh ? (
            '暂无发布后可核验报价'
          ) : (
            'No verified post-publication quote'
          )}
        </p>
      )}
      <div className="flex flex-wrap justify-between gap-x-3 text-xs">
        <span>
          {zh ? '预计费用' : 'Est. fees'}{' '}
          {formatCurrency(Number(plan.estimated_fee))}
        </span>
        {difference != null && (
          <span>
            {zh ? '假设按限价成交，至收盘' : 'At limit, to close'}{' '}
            {formatCurrency(Number(difference), { signDisplay: 'exceptZero' })}
          </span>
        )}
      </div>
      <TicketAnalysis
        timing={timing}
        attribution={attribution}
        locale={locale}
      />
    </div>
  );
}

export function outcomeReason(code: string | undefined, locale: 'zh' | 'en') {
  const reasons = {
    signal_selection_changed_after_quote_freeze: {
      zh: '冻结报价前后扫描结果未通过一致性校验',
      en: 'Scan consistency check failed after quotes were frozen',
    },
    cash_or_lot_constraint: {
      zh: '预算不足以买入整手',
      en: 'Whole lot exceeds budget',
    },
    cost_quote_unavailable: { zh: '费用不可核验', en: 'Unverified fees' },
    horizon_session_not_reached: { zh: '待到期', en: 'Pending' },
    formal_scan_evidence_unverified: {
      zh: '原始扫描未通过核验',
      en: 'Scan evidence unverified',
    },
    round_trip_cost_exceeds_limit: {
      zh: '预计往返成本过高',
      en: 'Round-trip cost exceeds limit',
    },
    insufficient_cash_for_one_lot: {
      zh: '剩余资金不足一手',
      en: 'Insufficient cash for one lot',
    },
    board_permission_unknown: {
      zh: '板块权限未确认',
      en: 'Board access unverified',
    },
    position_value_evidence_missing: {
      zh: '持仓估值不完整',
      en: 'Incomplete holding values',
    },
    position_limit: { zh: '已达持仓上限', en: 'Position limit reached' },
    research_snapshot_source_unbound: {
      zh: '历史研究快照未绑定行情来源',
      en: 'Historical research snapshot has no market source binding',
    },
    verified_horizon_calendar_missing: {
      zh: '交易日历待核验',
      en: 'Unverified calendar',
    },
    next_verified_session_unavailable: {
      zh: '下一交易日待核验',
      en: 'Next session unverified',
    },
    ranking_no_cash: { zh: '无可用资金', en: 'No available cash' },
    ranking_entry_over_budget: { zh: '入场超预算', en: 'Over entry budget' },
    entry_bar_unavailable: { zh: '缺入场行情', en: 'Entry price unavailable' },
    horizon_bar_unavailable: { zh: '缺到期行情', en: 'Exit price unavailable' },
    symbol_session_not_traded: { zh: '当日无成交', en: 'No trade that day' },
    symbol_absent_from_verified_receipt: {
      zh: '缺少标的日线',
      en: 'No daily bar',
    },
    horizon_receipt_missing: {
      zh: '目标日缺少同源行情收据',
      en: 'Target session has no receipt from the same source',
    },
    daily_receipt_unverified: {
      zh: '行情收据校验失败',
      en: 'Market receipt verification failed',
    },
    historical_price_basis_unverified: {
      zh: '旧版行情收据缺少价格基准证明',
      en: 'Legacy market receipt has no verified price basis',
    },
  } as const;
  if (code && code in reasons) {
    return reasons[code as keyof typeof reasons][locale];
  }
  return formatPublicCode(code ?? 'candidate_outcome_unavailable', locale);
}

export function displayReturn(value: number | undefined | null, suffix = '%') {
  if (value == null || !Number.isFinite(value)) return '—';
  return (value > 0 ? '+' : '') + value.toFixed(2) + suffix;
}

type RankingPeriod = {
  reason_code?: string;
  status: 'observed' | 'pending' | 'unavailable';
  net_pct?: number;
};
type RankedEntry = { symbol: string; shares: number };
function entryNames(entries: RankedEntry[]) {
  return (
    entries.map((row) => row.symbol + ' × ' + row.shares).join(' · ') || '—'
  );
}

type RankingResult = {
  entry_review?: {
    status: 'verified' | 'pending' | 'unavailable';
    reason_code?: string;
    shortfall?: string;
  };
  entries?: RankedEntry[];
  max_entry_correlation?: number | null;
  entry_count: number;
  'T+5': RankingPeriod;
  'T+20': RankingPeriod;
};
export type RankingReview = {
  available_cash?: string;
  total_slots?: number;
  held_slots?: number;
  reserve_ratio?: string;
  board_excluded_count?: number;
  targets?: Record<string, string | null>;
  funding_scenarios?: Array<{ extra_cash: number; entries: RankedEntry[] }>;
  market_date: string;
  comparable: number;
  permitted: number;
  entry: string;
  liquidity: RankingResult;
  risk_adjusted_momentum: RankingResult;
};

export function RankingComparison({
  day,
  locale,
}: {
  day: string;
  locale: 'zh' | 'en';
}) {
  const zh = locale === 'zh';
  const [open, setOpen] = useState(false);
  const result = useQuery({
    queryKey: ['decision', 'ranking-review', day],
    queryFn: () =>
      apiClient<{
        candidate_outcomes?: { ranking_review?: RankingReview | null };
      }>(
        '/api/decision/daily-reports/' +
          day +
          '?blocked_limit=1&compare_priority=true',
      ),
    enabled: open,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
  const data = result.data?.candidate_outcomes?.ranking_review;
  function value(period: RankingPeriod) {
    if (period.reason_code) return outcomeReason(period.reason_code, locale);
    if (period.status === 'pending') return zh ? '待到期' : 'Pending';
    return displayReturn(period.net_pct);
  }
  return (
    <div className="w-full min-w-0 max-w-2xl py-1">
      <button
        type="button"
        className="app-button-secondary px-3 py-1 text-xs"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {zh ? '比较选股排序' : 'Compare rankings'} {open ? '−' : '+'}
      </button>
      {open &&
        (result.isLoading ? (
          <p role="status">
            {zh ? '正在重放历史候选…' : 'Replaying historical candidates…'}
          </p>
        ) : result.isError || !data ? (
          <p>
            {zh
              ? '该日缺少可比的单次扫描、持仓或行情证据。'
              : 'No comparable single scan, book or market history.'}
          </p>
        ) : (
          <div className="mt-2 min-w-0 space-y-1.5">
            <p>
              {zh
                ? '研究对照 · 两组共用同一账户约束'
                : 'Research only · identical account constraints'}{' '}
              · {zh ? '可比标的' : 'Matched'} {data.comparable} /{' '}
              {data.permitted}
            </p>
            {(['liquidity', 'risk_adjusted_momentum'] as const).map((key) => {
              const entry = data[key].entry_review;
              if (entry?.status !== 'unavailable') return null;
              const label =
                key === 'liquidity'
                  ? zh
                    ? '流动性组'
                    : 'Liquidity'
                  : zh
                    ? '动量组'
                    : 'Momentum';
              return (
                <p key={key} className="text-[var(--app-warning-text)]">
                  {label} · {outcomeReason(entry.reason_code, locale)}
                  {entry.shortfall &&
                    ' ' + formatCurrency(Number(entry.shortfall))}
                  {zh
                    ? '，不计入配对收益。'
                    : ' · excluded from paired returns.'}
                </p>
              );
            })}
            <table className="w-full text-right tabular-nums [overflow-wrap:anywhere]">
              <thead>
                <tr className="border-b border-[var(--app-divider)]">
                  <th className="text-left">{zh ? '排序依据' : 'Priority'}</th>
                  <th>{zh ? '入选' : 'Entries'}</th>
                  <th>T+5</th>
                  <th>T+20</th>
                </tr>
              </thead>
              <tbody>
                {(['liquidity', 'risk_adjusted_momentum'] as const).map(
                  (key) => (
                    <tr
                      key={key}
                      className="border-b border-[var(--app-divider)]"
                    >
                      <td className="py-1.5 text-left">
                        {key === 'liquidity'
                          ? zh
                            ? '流动性'
                            : 'Liquidity'
                          : zh
                            ? '风险调整动量'
                            : 'Risk-adjusted momentum'}
                      </td>
                      <td>{data[key].entry_count}</td>
                      <td>{value(data[key]['T+5'])}</td>
                      <td>{value(data[key]['T+20'])}</td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
            {data.targets && (
              <p className="app-muted">
                {zh ? '主要观察日' : 'Primary checkpoint'} · T+5{' '}
                {data.targets['T+5'] ??
                  (zh ? '日历待核验' : 'Calendar pending')}{' '}
                · T+20{' '}
                {data.targets['T+20'] ??
                  (zh ? '日历待核验' : 'Calendar pending')}
              </p>
            )}
            {data.liquidity.entries && (
              <details className="py-1 [overflow-wrap:anywhere]">
                <summary className="cursor-pointer py-1.5 font-medium">
                  {zh ? '入选明细与资金情景' : 'Selections and cash scenarios'}
                </summary>
                <p className="app-muted">
                  {zh
                    ? '仅研究 · 原有持仓占用席位，未成交卖单不释放现金。'
                    : 'Research only. Held positions occupy slots. Pending exits release no cash.'}
                </p>
                <p>
                  {zh ? '占用席位' : 'Slots used'} {data.held_slots} /{' '}
                  {data.total_slots} · {zh ? '预留后现金' : 'After reserve'}{' '}
                  {formatCurrency(Number(data.available_cash))} ·{' '}
                  {zh ? '板块限制' : 'Board restrictions'}{' '}
                  {data.board_excluded_count}
                </p>
                {(['liquidity', 'risk_adjusted_momentum'] as const).map(
                  (key) => (
                    <div className="my-2" key={key}>
                      <b>
                        {key === 'liquidity'
                          ? zh
                            ? '流动性'
                            : 'Liquidity'
                          : zh
                            ? '风险调整动量'
                            : 'Risk-adjusted momentum'}
                      </b>
                      <p>{entryNames(data[key].entries ?? [])}</p>
                      <p className="app-muted">
                        {zh
                          ? '新仓间最高相关系数（20 日）'
                          : 'Highest pair correlation (20 sessions)'}{' '}
                        {data[key].max_entry_correlation?.toFixed(2) ?? '—'}
                      </p>
                    </div>
                  ),
                )}
                {data.funding_scenarios?.length ? (
                  <>
                    <p className="font-semibold">
                      {zh
                        ? '假设追加现金 · 原流动性排序'
                        : 'Extra cash · original liquidity priority'}
                    </p>
                    {data.funding_scenarios.map((row) => (
                      <p
                        className="flex flex-wrap justify-between gap-x-3 py-1"
                        key={row.extra_cash}
                      >
                        <span>+{formatCurrency(row.extra_cash)}</span>
                        <span>{entryNames(row.entries)}</span>
                      </p>
                    ))}
                    <p className="app-muted">
                      {zh
                        ? '仅在原可比股票池内按冻结收盘价重新分配整手，未纳入新增标的或实际成交。不会改变账户或正式票据。'
                        : 'Reallocates whole lots at frozen closes within the same comparable pool. No additional names, actual fills or account changes.'}
                    </p>
                  </>
                ) : null}
              </details>
            )}
            <details>
              <summary className="cursor-pointer">
                {zh ? '查看收益计算口径' : 'How returns are calculated'}
              </summary>
              <p>
                {zh
                  ? '使用截至 ' +
                    data.market_date +
                    ' 的 20 日动量和波动率。以 ' +
                    data.entry +
                    ' 开盘为假设买点，按当前费率与滑点估算新仓对可用资金的净贡献，余款收益按零计。缺价或资金不足显示 —。不代表实盘或晋级结果。'
                  : '20-session momentum and volatility through ' +
                    data.market_date +
                    '. Modeled net contribution on available cash at the ' +
                    data.entry +
                    ' open, using current fees and slippage. Idle cash earns zero. Missing prices or insufficient funds show —. No execution or promotion.'}
              </p>
            </details>
          </div>
        ))}
    </div>
  );
}

export function CandidateOutcomeView({
  outcome,
  locale,
}: {
  outcome: CandidateOutcome | undefined;
  locale: 'zh' | 'en';
}) {
  if (!outcome) return null;
  const zh = locale === 'zh';
  const quote = outcome.decision_quote;
  const verified = outcome.anchor_status === 'verified';
  const scenario = OUTCOME_HORIZONS.map(
    (h) => outcome.horizons[h]?.quote_cost_scenario,
  ).find(Boolean);
  return (
    <div className="mt-1 min-w-0 space-y-1 text-xs tabular-nums">
      {quote ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>
            {zh ? '扫描冻结报价' : 'Frozen scan quote'}{' '}
            {quoteTime(quote.timestamp)}{' '}
            <b>¥{Number(quote.price).toFixed(2)}</b>
          </span>
          <span>
            {zh ? '至当日收盘' : 'To close'}{' '}
            {displayReturn(quote.close_move_pct)}
          </span>
        </div>
      ) : outcome.observation_group ? (
        <span>
          {zh ? '缺少可核验的当日冻结报价' : 'No verified decision quote'}
        </span>
      ) : null}
      {!verified ? (
        <span>
          {zh ? '不可评估' : 'Unavailable'} ·{' '}
          {outcomeReason(outcome.reason_code, locale)}
        </span>
      ) : (
        <div className="grid grid-cols-3 gap-2 border-y border-[var(--app-divider)] py-1.5">
          {OUTCOME_HORIZONS.map((h) => {
            const value = outcome.horizons[h];
            return (
              <div key={h} className="min-w-0 break-words">
                <div className="font-medium">{h}</div>
                <div className="font-semibold text-[var(--app-text)]">
                  {value.status === 'observed'
                    ? displayReturn(value.price_move_pct)
                    : value.status === 'pending'
                      ? zh
                        ? '待到期'
                        : 'Pending'
                      : outcomeReason(value.reason_code, locale)}
                </div>
              </div>
            );
          })}
        </div>
      )}
      <details className="min-w-0">
        <summary className="cursor-pointer">
          {verified
            ? zh
              ? '收据已核验 · 查看对照与费用'
              : 'Verified receipt · comparison and costs'
            : zh
              ? '查看缺失原因'
              : 'Missing evidence'}
        </summary>
        {OUTCOME_HORIZONS.map((h) => {
          const v = outcome.horizons[h];
          const market = v.matched_market;
          return (
            <div key={h} className="flex flex-wrap gap-x-3 py-1">
              <b>{h}</b>
              {v.status === 'observed' ? (
                <>
                  {market && (
                    <span>
                      {zh ? '同期等权' : 'Matched mean'}{' '}
                      {displayReturn(market.mean_move_pct)} (
                      {market.matched_count}/{market.entry_count})
                    </span>
                  )}
                  {v.excess_pct_points != null && (
                    <span>
                      {zh ? '超额' : 'Excess'}{' '}
                      {displayReturn(
                        v.excess_pct_points,
                        zh ? ' 个百分点' : ' pp',
                      )}
                    </span>
                  )}
                  {v.close_drawdown_pct != null && (
                    <span>
                      {zh ? '收盘最大回撤' : 'Close drawdown'}{' '}
                      {displayReturn(v.close_drawdown_pct)}
                    </span>
                  )}
                  {v.from_decision_close_pct != null && (
                    <span>
                      {zh ? '从决策日收盘起' : 'From decision close'}{' '}
                      {displayReturn(v.from_decision_close_pct)}
                    </span>
                  )}
                  {v.from_quote_pct != null && (
                    <span>
                      {zh ? '从冻结报价起' : 'From frozen quote'}{' '}
                      {displayReturn(v.from_quote_pct)}
                    </span>
                  )}
                  {v.quote_cost_scenario && (
                    <span>
                      {zh ? '报价起算扣费后' : 'Net from quote'}{' '}
                      {displayReturn(v.quote_cost_scenario.net_move_pct)}
                    </span>
                  )}
                </>
              ) : v.status === 'pending' ? (
                zh ? (
                  '待到期'
                ) : (
                  'Pending'
                )
              ) : (
                outcomeReason(v.reason_code, locale)
              )}
            </div>
          );
        })}
        {scenario && (
          <p>
            {zh
              ? '按当前配置估算买卖费用'
              : 'Current modeled buy and sell fees'}{' '}
            ·{' '}
            {scenario.quantity_basis === 'one_lot'
              ? zh
                ? '假设一手'
                : 'One lot'
              : zh
                ? '扫描预留'
                : 'Reserved'}{' '}
            {scenario.quantity} {zh ? '股' : 'shares'} ·{' '}
            {zh ? '单边滑点' : 'Slippage per side'}{' '}
            {scenario.slippage_bps_per_side} bp
          </p>
        )}
        {outcome.anchor?.receipt_fingerprint && (
          <p className="break-all font-mono">
            {zh ? '锚点收据' : 'Anchor receipt'} ·{' '}
            {outcome.anchor.receipt_fingerprint}
          </p>
        )}
        {quote && (
          <p className="break-all font-mono">
            {quote.provider} · {quote.run_id}
          </p>
        )}
        <p>
          {zh
            ? '价格按未复权行情计算。等权对照仅含同源两端有交易的股票，未核验精确信息可用时间。'
            : 'Unadjusted prices. The equal-weight reference uses stocks traded at both endpoints from the same feed. Exact availability is unverified.'}
        </p>
      </details>
    </div>
  );
}
