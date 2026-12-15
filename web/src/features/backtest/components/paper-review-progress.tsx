import { formatCurrency, formatPercent } from '../../../shared/format';
import type { ResearchPaperBook } from '../paper-book-contracts';

type Progress = NonNullable<ResearchPaperBook['review_progress']>;
const rate = (value: string | null) =>
  formatPercent(value == null ? null : Number(value), {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

export function PaperReviewProgress({
  progress,
  zh,
}: {
  progress: Progress;
  zh: boolean;
}) {
  const remaining =
    progress.next_review == null
      ? null
      : progress.next_review - progress.sessions;
  const messages: Record<string, string> = zh
    ? {
        no_fills: '暂无成交',
        blocked_orders: '有未成交指令',
        benchmark_unavailable: '缺少参考组合',
        negative_net_return: '净收益为负',
        negative_excess: '落后参考组合',
        maximum_drawdown: '回撤超限',
        minimum_net_excess_return: '超额收益低于规则下限',
      }
    : {
        no_fills: 'No fills',
        blocked_orders: 'Blocked orders',
        benchmark_unavailable: 'Reference unavailable',
        negative_net_return: 'Negative return',
        negative_excess: 'Behind reference',
        maximum_drawdown: 'Drawdown limit breached',
        minimum_net_excess_return: 'Excess below rule',
      };
  return (
    <section
      aria-label={zh ? '阶段复盘' : 'Interim reviews'}
      className="min-w-0 border-y border-[var(--app-divider)] py-3"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h5 className="text-sm font-semibold">
          {zh ? '模拟账本 · 阶段复盘' : 'Paper book · Interim reviews'}
        </h5>
        <span className="app-muted text-xs tabular-nums">
          {remaining == null
            ? zh
              ? '持续跟踪中'
              : 'Monitoring continues'
            : zh
              ? `距下一次复盘还需 ${remaining} 个有效结算日`
              : `${remaining} more settled sessions until review`}
        </span>
      </div>
      <ol className="mt-3 grid grid-cols-3 gap-2 text-xs">
        {[5, 10, 20].map((n, i) => {
          const review = progress.reviews.find((item) => item.sessions === n);
          return (
            <li
              key={n}
              aria-current={n === progress.next_review ? 'step' : undefined}
              className="min-w-0 space-y-1 border-t-2 border-[var(--app-divider)] pt-2 aria-[current=step]:border-[var(--app-accent)]"
            >
              <strong className="block">
                {zh ? `第 ${n} 日` : `Day ${n}`}
              </strong>
              <span className="app-muted block">
                {
                  (zh
                    ? ['信号与成交', '成本与风险', '净收益与对比']
                    : ['Execution', 'Costs & risk', 'Net results'])[i]
                }
              </span>
              <span className="block font-mono tabular-nums">
                {review?.through_session ?? `${progress.sessions}/${n}`}
              </span>
            </li>
          );
        })}
      </ol>
      {progress.reviews.map((review) => (
        <details
          key={review.sessions}
          className="mt-3 border-t border-[var(--app-divider)] pt-2 text-xs"
        >
          <summary className="cursor-pointer font-semibold tabular-nums">
            {zh
              ? `第 ${review.sessions} 日 · 净收益 `
              : `Day ${review.sessions} · Net `}
            {rate(review.net_return)}
            {(review.health_breaches.length > 0 || review.flags.length > 0) && (
              <span className="ml-2 text-[var(--app-warning-text)]">
                {zh ? '需复核' : 'Review needed'}
              </span>
            )}
          </summary>
          <dl className="mt-3 grid grid-cols-2 gap-3 tabular-nums sm:grid-cols-4">
            {[
              [zh ? '模拟成交' : 'Fills', review.fill_count],
              [zh ? '受阻指令' : 'Blocked orders', review.blocked_count],
              [zh ? '费用' : 'Fees', formatCurrency(Number(review.fees_paid))],
              [
                zh ? '滑点' : 'Slippage',
                formatCurrency(Number(review.slippage_cost)),
              ],
              [
                zh ? '成交额 / 本金' : 'Turnover / capital',
                rate(review.turnover),
              ],
              [zh ? '最大回撤' : 'Max drawdown', rate(review.max_drawdown)],
              [
                zh ? '账本参考收益' : 'Book reference',
                rate(review.benchmark_net_return),
              ],
              [
                zh ? '净超额收益' : 'Net excess',
                rate(review.net_excess_return),
              ],
            ].map(([label, value]) => (
              <div key={label}>
                <dt className="app-muted">{label}</dt>
                <dd className="mt-1 font-semibold">{value}</dd>
              </div>
            ))}
          </dl>
          {[...review.health_breaches, ...review.flags].map((flag) => (
            <p key={flag} className="mt-2 text-[var(--app-warning-text)]">
              {messages[flag] ?? (zh ? '请复核' : 'Review needed')}
            </p>
          ))}
        </details>
      ))}
      <p className="app-muted mt-3 text-xs leading-5">
        {zh
          ? `首次接受目标前的 ${progress.waiting_sessions} 个结算日不计入进度。各阶段均从同一账本起算，已含成本。账本参考收益只供复盘，正式检验使用冻结的主基准。`
          : `${progress.waiting_sessions} pre-target sessions excluded. Each review starts from the same book and includes costs. Final testing uses its frozen primary comparator.`}
      </p>
    </section>
  );
}
