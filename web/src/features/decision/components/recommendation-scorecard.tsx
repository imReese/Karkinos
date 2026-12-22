import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import {
  SequenceDetail,
  type SequenceReview,
  type Sample,
  type Horizons,
  groupLabels,
} from './recommendation-sequences';
import { ExecutionBreakdown, type TicketResults } from './ticket-analysis';
import { apiClient } from '../../../shared/api/client';
import { isShadowStrategy } from '../../../shared/strategy-display';
import {
  displayReturn,
  executionSummary,
  OUTCOME_HORIZONS,
} from './daily-decision-outcomes';

type Locale = 'zh' | 'en';
type Scorecard = {
  status: string;
  start_date: string | null;
  as_of_date: string;
  session_count: number;
  sessions: Record<string, number>;
  ticket_count: number;
  ticket_results?: TicketResults;
  buy_screening_counts?: Record<string, number>;
  blocked_buy_counts?: Record<string, number>;
  execution_counts: Record<string, number>;
  strategies: {
    strategy_id: string;
    tickets: number;
    horizons: Horizons;
    sequences?: SequenceReview;
  }[];
  ranking: Record<
    string,
    {
      paired_days: number;
      mean_delta_pp: number | null;
      over_budget_days?: number;
      pending_days?: number;
      unavailable_days?: number;
    }
  >;
};

function measured(value: number | null, n: number, unit = '%') {
  return value == null ? '—' : displayReturn(value, unit) + ' (' + n + ')';
}

export function RecommendationScorecard({ locale }: { locale: Locale }) {
  const zh = locale === 'zh';
  const [open, setOpen] = useState(false);
  const { data, isLoading, isError } = useQuery({
    queryKey: ['decision', 'recommendation-scorecard'],
    queryFn: () =>
      apiClient<Scorecard>('/api/decision/recommendation-scorecard'),
    enabled: open,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
  const s = data?.sessions;
  const pp = zh ? ' 个百分点' : ' pp';
  return (
    <div className="mt-3 min-w-0 text-xs leading-5">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="app-button-secondary px-3 py-1"
      >
        {zh
          ? '策略成绩单 · 近 40 个交易日'
          : 'Strategy scorecard · Last 40 sessions'}{' '}
        {open ? '−' : '+'}
      </button>
      {open &&
        (isLoading ? (
          <p role="status">
            {zh
              ? '正在核验行情与成交关联…'
              : 'Verifying prices and fill links…'}
          </p>
        ) : isError || !data || !s || !data.session_count ? (
          <p role="alert">
            {zh
              ? '成绩单暂不可用，仍可查看每日记录。'
              : 'Scorecard unavailable. Daily reports remain accessible.'}
          </p>
        ) : (
          <div className="mt-2 space-y-2 tabular-nums">
            <p>
              {data.start_date} — {data.as_of_date} · {data.session_count}{' '}
              {zh ? '个交易日' : 'sessions'}
              {data.status === 'partial' &&
                (zh ? ' · 日历不完整' : ' · Partial calendar')}
            </p>
            <p>
              {zh ? '正式候选日' : 'Ticket days'} {s.formal_candidate ?? 0} ·{' '}
              {zh ? '无信号' : 'No signal'} {s.completed_no_signal ?? 0} ·{' '}
              {zh ? '阻断' : 'Blocked'} {s.blocked ?? 0} ·{' '}
              {zh ? '失败' : 'Failed'} {s.failed ?? 0} ·{' '}
              {zh ? '无记录' : 'Missing'} {s.missing_run ?? 0}
            </p>
            <p>
              {zh ? '正式候选' : 'Tickets'} {data.ticket_count}{' '}
              {data.ticket_count > 0 && (
                <>· {executionSummary(data.execution_counts, locale)}</>
              )}
            </p>
            {data.buy_screening_counts && (
              <p>
                {zh ? '买入筛选不完整' : 'Incomplete buy screens'}{' '}
                {(data.buy_screening_counts.incomplete ?? 0) +
                  (data.buy_screening_counts.partial ?? 0)}{' '}
                {zh ? '日' : 'days'} ·{' '}
                {zh ? '板块权限未确认' : 'Unverified board permissions'}{' '}
                {data.blocked_buy_counts?.board_permission_unknown ?? 0}{' '}
                {zh ? '条' : 'signals'}
              </p>
            )}
            {data.ticket_results && data.ticket_count > 0 && (
              <ExecutionBreakdown
                results={data.ticket_results}
                locale={locale}
              />
            )}
            {data.strategies.length === 0 && (
              <p className="app-muted">
                {zh
                  ? '暂无可核验的正式票据。'
                  : 'No verified tickets to evaluate.'}
              </p>
            )}
            {data.strategies.map((strategy) => (
              <StrategyTable
                key={strategy.strategy_id}
                strategy={strategy}
                locale={locale}
                asOf={data.as_of_date}
              />
            ))}
            <p className="app-muted">
              {zh
                ? '括号内为样本数。方向、同源市场超额与单票收盘回撤从次日开盘算起。卖出后下跌记为正。假设买入从冻结报价起算，按当前费率和滑点估算双边成本。区间可能重叠，不能当作账户收益。'
                : 'Counts in parentheses. Direction, matched-market excess and per-ticket close drawdown start at the next open. A decline after a sell is positive. Modeled buys use frozen quotes and current round-trip costs. Overlapping windows do not measure account returns.'}
            </p>
            <div className="border-t border-[var(--app-divider)] pt-2">
              <p className="font-semibold">
                {zh
                  ? '排序对照 · 风险调整动量相对流动性'
                  : 'Ranking comparison · Risk-adjusted momentum vs. liquidity'}
              </p>
              {Object.entries(data.ranking).map(([h, r]) => (
                <p key={h}>
                  {h} · {r.paired_days} {zh ? '个配对日' : 'paired days'} ·{' '}
                  {r.paired_days
                    ? displayReturn(r.mean_delta_pp, pp)
                    : zh
                      ? '暂无到期配对'
                      : 'No mature pairs'}
                  {r.pending_days != null && (
                    <span className="app-muted">
                      {' '}
                      · {zh ? '待到期' : 'Pending'} {r.pending_days} ·{' '}
                      {zh ? '超预算' : 'Over budget'} {r.over_budget_days} ·{' '}
                      {zh ? '缺证据' : 'Unavailable'} {r.unavailable_days}
                    </span>
                  )}
                </p>
              ))}
              <p className="app-muted">
                {zh
                  ? '按次日开盘与可用资金估算新仓净收益差，仅统计两组均可复算且股票范围完整的日期。'
                  : 'Mean modeled net difference on available cash at the next open. Requires full scope and both rankings.'}
              </p>
            </div>
          </div>
        ))}
    </div>
  );
}

function StrategyTable({
  strategy,
  locale,
  asOf,
}: {
  strategy: Scorecard['strategies'][number];
  locale: Locale;
  asOf: string;
}) {
  const { strategy_id: id, tickets, sequences } = strategy;
  const zh = locale === 'zh';
  const pp = zh ? ' 个百分点' : ' pp';
  const [scope, setScope] = useState('all');
  const groups = sequences?.groups ?? {};
  const horizons =
    (scope === 'starts'
      ? sequences?.start_horizons
      : groups[scope]?.horizons) ?? strategy.horizons;
  const labels = groupLabels(zh);
  return (
    <div className="space-y-2 border-t border-[var(--app-divider)] pt-2">
      <p className="font-semibold [overflow-wrap:anywhere]" title={id}>
        {isShadowStrategy(id)
          ? (zh ? '影子策略 ' : 'Shadow strategy ') + id.slice(-8)
          : id}
        {' · '}
        {tickets} {zh ? '条可核验票据' : 'verified tickets'}
        {sequences && (
          <>
            {' '}
            · {sequences.symbols} {zh ? '只标的' : 'symbols'} ·{' '}
            {sequences.starts} {zh ? '段建议' : 'sequences'}
          </>
        )}
      </p>
      {sequences && (
        <>
          <div
            className="flex flex-wrap gap-1"
            role="group"
            aria-label={zh ? '样本范围' : 'Sample'}
          >
            {Object.entries({
              all: tickets,
              starts: sequences.starts,
              ...Object.fromEntries(
                Object.entries(groups).map(([k, v]) => [k, v.tickets]),
              ),
            }).map(([key, n]) => (
              <button
                type="button"
                key={key}
                onClick={() => setScope(key)}
                aria-pressed={scope === key}
                className={
                  (scope === key
                    ? 'app-button-primary'
                    : 'app-button-secondary') + ' px-2 min-h-8'
                }
              >
                {labels[key]} {n}
              </button>
            ))}
          </div>
          <p className="app-muted">
            {zh
              ? '同策略、标的、方向和目标权重连续出现，第 2 次记为延续，第 3 次起为提醒。中断、目标改变或已关联足额成交后另起一段。首条按窗口内计算，不代表独立交易。'
              : 'Same strategy, symbol, side and weight on consecutive sessions. The second is a continuation, later ones reminders. Gaps, target changes and linked full fills restart a sequence. Window starts are not independent trades.'}
          </p>
        </>
      )}
      <table className="w-full table-fixed text-right [overflow-wrap:anywhere]">
        <caption className="sr-only" title={id}>
          {isShadowStrategy(id)
            ? (zh ? '影子策略 ' : 'Shadow strategy ') + id.slice(-8)
            : id}{' '}
          · {tickets} {zh ? '条可核验票据' : 'verified tickets'}
        </caption>
        <thead>
          <tr>
            <th className="w-1/3 text-left">{zh ? '观察期' : 'Horizon'}</th>
            {OUTCOME_HORIZONS.map((k) => (
              <th key={k}>{k}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {(
            [
              [
                zh ? '方向命中 / 已观察' : 'Hits / observed',
                (v: Sample) =>
                  v.observed_count && v.directional_hit_rate != null
                    ? v.directional_hit_count +
                      ' / ' +
                      v.observed_count +
                      ' · ' +
                      (v.directional_hit_rate * 100).toFixed(1) +
                      '%'
                    : '—',
              ],
              [
                zh ? '待到期 / 缺证据' : 'Pending / unavailable',
                (v: Sample) => v.pending + ' / ' + v.unavailable,
              ],
              [
                zh ? '买入平均超额' : 'Mean buy excess',
                (v: Sample) =>
                  measured(v.buy_mean_excess_pp, v.buy_excess_count, pp),
              ],
              [
                zh ? '买入最深回撤' : 'Worst buy drawdown',
                (v: Sample) =>
                  measured(v.worst_buy_drawdown_pct, v.buy_drawdown_count),
              ],
              [
                zh ? '假设买入平均净收益' : 'Mean modeled buy return',
                (v: Sample) => measured(v.buy_mean_net_pct, v.buy_net_count),
              ],
              [
                zh ? '假设买入净胜率' : 'Modeled buy win rate',
                (v: Sample) =>
                  measured(
                    v.buy_net_win_rate == null
                      ? null
                      : v.buy_net_win_rate * 100,
                    v.buy_net_count,
                  ),
              ],
              [
                zh ? '卖出后平均避跌' : 'Mean decline after sell',
                (v: Sample) =>
                  measured(
                    v.sell_mean_avoided_move_pct ?? null,
                    v.sell_observed_count ?? 0,
                  ),
              ],
              [
                zh ? '假设买入盈亏比' : 'Modeled buy payoff ratio',
                (v: Sample) => v.buy_payoff_ratio?.toFixed(2) ?? '—',
              ],
            ] as const
          ).map(([label, value]) => (
            <tr key={label} className="border-t border-[var(--app-divider)]">
              <th className="py-1 text-left font-normal">{label}</th>
              {OUTCOME_HORIZONS.map((k) => (
                <td key={k}>{value(horizons[k])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {sequences && (
        <SequenceDetail data={sequences} asOf={asOf} strategy={id} zh={zh} />
      )}
    </div>
  );
}
