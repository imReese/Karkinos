import { formatCurrency } from '../../../shared/format';
import type {
  PriceAttribution,
  TicketTiming,
  VisibleQuote,
} from '../ticket-review-contract';
import { quoteTime } from './ticket-review';

type Locale = 'zh' | 'en';

function amount(value?: string | null) {
  return value == null
    ? '—'
    : formatCurrency(Number(value), { signDisplay: 'exceptZero' });
}

function QuotePoint({
  label,
  point,
  zh,
  pending = false,
}: {
  label: string;
  point?: VisibleQuote | null;
  zh: boolean;
  pending?: boolean;
}) {
  return (
    <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-2 border-b border-[var(--app-divider)] py-1.5">
      <dt>{label}</dt>
      <dd className="flex flex-wrap gap-x-2 text-right">
        {point ? (
          <>
            <time dateTime={point.visible_at}>
              {quoteTime(point.visible_at)}
            </time>
            <b className="text-[var(--app-text)]">
              {formatCurrency(Number(point.price))}
            </b>
            <span>
              {point.within_limit
                ? zh
                  ? '限价内'
                  : 'In limit'
                : zh
                  ? '限价外'
                  : 'Outside'}
            </span>
          </>
        ) : pending ? (
          zh ? (
            '未到观察时间'
          ) : (
            'Pending'
          )
        ) : zh ? (
          '未观察到'
        ) : (
          'Not observed'
        )}
      </dd>
    </div>
  );
}

export function TicketAnalysis({
  timing,
  attribution,
  locale,
}: {
  timing?: TicketTiming;
  attribution?: PriceAttribution;
  locale: Locale;
}) {
  const zh = locale === 'zh';
  const first = timing?.first_within;
  return (
    <>
      {attribution?.fill_vs_limit != null && (
        <p className="py-1 text-xs">
          {zh ? '关联成交较限价的价差贡献' : 'Linked fill improvement vs limit'}{' '}
          <b>{amount(attribution.fill_vs_limit)}</b>
          {' · '}
          {attribution.fill_improvement_bps?.toFixed(1)} bp{' · '}
          {zh ? '仅计已成交数量，未扣费' : 'Filled quantity only, before fees'}
        </p>
      )}
      {attribution?.execution_gross_vs_plan != null && (
        <p className="text-xs">
          {zh ? '收盘时较原计划' : 'At close vs. plan'} ·{' '}
          {attribution.execution_net_vs_plan != null
            ? (zh ? '扣费后 ' : 'After fees ') +
              amount(attribution.execution_net_vs_plan)
            : (zh ? '费用不全，扣费前 ' : 'Incomplete fees, gross ') +
              amount(attribution.execution_gross_vs_plan)}
          {' · '}
          {zh
            ? '含数量差异，仅供比较'
            : 'Includes size differences, for comparison only'}
        </p>
      )}
      {timing && (
        <details className="my-2 min-w-0 text-xs tabular-nums [overflow-wrap:anywhere]">
          <summary className="cursor-pointer py-2 font-medium text-[var(--app-text)]">
            {zh ? '早盘时机' : 'Morning timing'} ·{' '}
            {first
              ? (zh ? '首次限价内 ' : 'First in limit ') +
                quoteTime(first.visible_at)
              : timing.status === 'unavailable'
                ? zh
                  ? '缺参考证据'
                  : 'Reference unavailable'
                : zh
                  ? '暂无可核验触价'
                  : 'No verified touch'}
          </summary>
          {timing.status !== 'unavailable' && (
            <>
              <p className="app-muted">
                {zh ? '发布' : 'Published'} {quoteTime(timing.published_at)} ·{' '}
                {timing.reference_kind === 'scheduler_poll'
                  ? zh
                    ? '发布前轮询'
                    : 'Pre-publication poll'
                  : zh
                    ? '决策冻结报价'
                    : 'Decision freeze'}
              </p>
              <dl>
                <QuotePoint
                  zh={zh}
                  label={zh ? '首次可见' : 'First visible'}
                  point={timing.first}
                />
                <QuotePoint
                  zh={zh}
                  label={zh ? '发布后 5 分钟' : 'At +5 min'}
                  point={timing.five_minutes}
                  pending={timing.status === 'pending'}
                />
                <QuotePoint
                  zh={zh}
                  label={zh ? '首次限价内' : 'First in limit'}
                  point={first}
                />
                <QuotePoint
                  zh={zh}
                  label={zh ? '5 分钟后首次回价' : 'First return after +5 min'}
                  point={timing.return_after_five}
                  pending={timing.status === 'pending'}
                />
              </dl>
              <p className="mt-2">
                {zh ? '限价内采样' : 'In-limit samples'} {timing.within_samples}{' '}
                / {timing.samples}
                {first && (
                  <>
                    {' '}
                    · {zh ? '首次等待' : 'First wait'} {first.delay_seconds}{' '}
                    {zh ? '秒' : 's'}
                  </>
                )}
                {timing.bracketed_seconds != null && (
                  <>
                    {' '}
                    ·{' '}
                    {zh
                      ? '相邻限价内间隔合计'
                      : 'Adjacent in-limit intervals'}{' '}
                    {timing.bracketed_seconds} {zh ? '秒' : 's'}
                  </>
                )}
              </p>
              <p className="app-muted mt-1">
                {zh
                  ? '时间为本机可见时间。第五分钟采用该时刻已可见且仍有效的报价。仅合计相邻两次均在限价内的有效采样间隔，无法证明持续可交易或成交。'
                  : 'Local visibility times. The +5 min check uses the last quote still valid and already visible then. Intervals between consecutive in-limit samples do not prove continuous availability or execution.'}
              </p>
            </>
          )}
        </details>
      )}
    </>
  );
}

type SideSummary = {
  tickets: number;
  paired: number;
  pending: number;
  unavailable: number;
  first_within: number;
  five_within: number;
  returned_after_five: number;
  freeze_pairs: number;
  modeled_count: number;
  modeled_net: string | null;
  modeled_gross: string | null;
  modeled_fee: string | null;
  linked_count: number;
  fill_vs_limit: string | null;
};
export type TicketResults = Record<'buy' | 'sell', SideSummary>;

export function ExecutionBreakdown({
  results,
  locale,
}: {
  results: TicketResults;
  locale: Locale;
}) {
  const zh = locale === 'zh';
  return (
    <div className="space-y-2 border-y border-[var(--app-divider)] py-3">
      <h4 className="font-semibold">
        {zh ? '执行时机与价差归因' : 'Execution timing and attribution'}
      </h4>
      <div className="grid gap-3 sm:grid-cols-2">
        {(['buy', 'sell'] as const).map((side) => {
          const s = results[side];
          const ratio = (n: number) => (s.paired ? n + ' / ' + s.paired : '—');
          return (
            <section
              key={side}
              className="min-w-0 space-y-1 [overflow-wrap:anywhere]"
            >
              <b>
                {side === 'buy'
                  ? zh
                    ? '买入'
                    : 'Buys'
                  : zh
                    ? '卖出'
                    : 'Sells'}{' '}
                · {s.tickets} {zh ? '张' : 'tickets'}
              </b>
              <p>
                {zh ? '首次限价内' : 'First in limit'} {ratio(s.first_within)} ·{' '}
                {zh ? '第五分钟' : 'At +5 min'} {ratio(s.five_within)}
              </p>
              <p>
                {zh ? '5 分钟后回价' : 'Later return'}{' '}
                {ratio(s.returned_after_five)}
              </p>
              <p className="app-muted">
                {zh ? '已配对' : 'Paired'} {s.paired} ·{' '}
                {zh ? '其中冻结报价' : 'From freeze'} {s.freeze_pairs} ·{' '}
                {zh ? '待观察' : 'Pending'} {s.pending} ·{' '}
                {zh ? '缺证据' : 'Missing'} {s.unavailable}
              </p>
              <p>
                {zh ? '成交价差贡献' : 'Fill improvement'}{' '}
                {amount(s.fill_vs_limit)} ({s.linked_count})
              </p>
              <p>
                {zh ? '假设限价至收盘' : 'Modeled limit to close'}{' '}
                <b>{amount(s.modeled_net)}</b> ({s.modeled_count})
              </p>
              {s.modeled_fee != null && (
                <p className="app-muted">
                  {zh ? '毛价差' : 'Gross'} {amount(s.modeled_gross)} ·{' '}
                  {zh ? '预计费用' : 'Est. fees'}{' '}
                  {formatCurrency(Number(s.modeled_fee))}
                </p>
              )}
            </section>
          );
        })}
      </div>
      <p className="app-muted">
        {zh
          ? '时机仅统计两个时点均有合格报价的票据。成交价差按实际数量计算，买低或卖高为正。假设按原限价成交的收盘差额已扣预计费用，独立于实际账户盈亏。'
          : 'Timing uses matched samples. Lower buys and higher sells improve the fill price, before fees. The modeled close difference includes estimated ticket costs and is separate from account P&L.'}
      </p>
    </div>
  );
}
