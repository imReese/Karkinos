import { formatCurrency, formatPercent } from '../../../shared/format';
import { useQuoteExpired } from './decision-trading-plan-model';
import { handleClientNavigation } from '../../../shared/routing/client-navigate';
import type { Locale } from '../../../shared/preferences/context';
import type { DailyTradingPlanResponse, PublishedTicketSummary } from '../api';
import type { TicketMark, TicketReview } from '../ticket-review-contract';

import { BuyScreeningNotice } from './buy-screening';

const receipts: Record<string, [string, string]> = {
  console_only: ['仅写入本机日志', 'Logged locally only'],
  provider_accepted: [
    '渠道已受理，送达未确认',
    'Provider accepted, delivery unconfirmed',
  ],
  failed: ['通知发送失败', 'Notification failed'],
  not_configured: ['缺少推送配置', 'Push is not configured'],
  notifier_unavailable: ['通知渠道不可用', 'Channel unavailable'],
  skipped_duplicate_evidence: ['重复记录，未再发送', 'Duplicate skipped'],
};

export function notificationReceiptLabel(status: string, locale: Locale) {
  return (
    receipts[status]?.[locale === 'zh' ? 0 : 1] ??
    (locale === 'zh' ? '通知回执未核实' : 'Notification unverified')
  );
}

export function NotificationChannel({
  channel,
  locale,
}: {
  channel: DailyTradingPlanResponse['notification'];
  locale: Locale;
}) {
  if (!channel) return null;
  const localOnly = channel.type === 'console';
  const zh = locale === 'zh';
  return (
    <p className="mt-2 flex flex-wrap items-baseline justify-between gap-x-2 text-xs leading-5 text-[var(--app-text-secondary)]">
      <span>
        {localOnly
          ? zh
            ? '当前仅写本机日志，未开启手机推送'
            : 'Local log only. Phone notifications are off.'
          : channel.configured
            ? [
                channel.type,
                channel.intraday_ticket_alerts
                  ? zh
                    ? '盘中提醒已开启'
                    : 'Intraday alerts on'
                  : zh
                    ? '盘中提醒仅本机'
                    : 'Intraday alerts local only',
              ].join(' · ')
            : zh
              ? '当前推送缺少凭据'
              : 'Push credentials missing'}
      </span>
      <a
        className="font-medium text-[var(--app-accent)] hover:underline"
        href="/settings#settings-notifications-disclosure"
        onClick={(e) =>
          handleClientNavigation(
            e,
            '/settings#settings-notifications-disclosure',
          )
        }
      >
        {zh ? '通知设置' : 'Notifications'}
      </a>
    </p>
  );
}

function boundTicket(
  review: TicketReview | null | undefined,
  day: string | null,
  scanId?: string | null,
) {
  return review?.read_only === true &&
    review.authorizes_execution === false &&
    review.day === day &&
    review.scan_run_id === scanId &&
    review.entries.length
    ? review
    : null;
}

export function publishedTicket(summary?: PublishedTicketSummary) {
  const generation = summary?.generation;
  return summary?.read_only === true &&
    summary.authorizes_execution === false &&
    generation?.status === 'completed_with_candidates' &&
    generation.run_date === summary.decision_date
    ? boundTicket(
        summary.ticket_review,
        summary.decision_date,
        generation.scan_run_id,
      )
    : null;
}

export function currentTicket(plan: DailyTradingPlanResponse) {
  const recommendation = plan.account_action_recommendation;
  return recommendation?.decision_date === plan.plan_date
    ? boundTicket(
        plan.ticket_review,
        plan.plan_date,
        recommendation.promoted_scan?.run_id,
      )
    : null;
}

const time = new Intl.DateTimeFormat('en-GB', {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  timeZone: 'Asia/Shanghai',
});

export function quoteTime(value: string | null | undefined) {
  if (!value || !Number.isFinite(Date.parse(value))) return '—';
  return time.format(new Date(value));
}

function markChange(value: number) {
  return formatPercent(value / 100, {
    signDisplay: 'exceptZero',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function LimitObservation({
  mark,
  locale,
}: {
  mark: TicketMark;
  locale: Locale;
}) {
  const until = Date.parse(mark.valid_until ?? '');
  const expired = useQuoteExpired(until);
  if (!Number.isFinite(until) || mark.within_limit == null) return null;
  const zh = locale === 'zh';
  if (expired) return <span>{zh ? '仅历史观察' : 'Past quote'} · </span>;
  return (
    <span className="font-medium">
      {mark.within_limit
        ? zh
          ? '在原限价内'
          : 'Within original limit'
        : zh
          ? '超出原限价'
          : 'Outside original limit'}{' '}
      ·{' '}
    </span>
  );
}

export function MorningTicketReview({
  ticket,
  plan,
  locale,
}: {
  ticket: TicketReview;
  plan?: DailyTradingPlanResponse;
  locale: Locale;
}) {
  const zh = locale === 'zh';
  const actions =
    plan?.account_action_recommendation?.presentation?.actions ?? [];
  const noLinks = ticket.entries.every(
    (item) => item.actual.status === 'no_linked_record',
  );
  return (
    <div
      data-testid="morning-ticket-review"
      className="mt-2 min-w-0 text-xs leading-5 text-[var(--app-text-secondary)]"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 border-b border-[var(--app-divider)] pb-1">
        <strong className="font-semibold text-[var(--app-text)]">
          {zh ? '早盘候选' : 'Morning tickets'} ·{' '}
          {quoteTime(ticket.published_at)}
        </strong>
        <span>
          {notificationReceiptLabel(ticket.notification_status, locale)}
        </span>
      </div>
      <BuyScreeningNotice screen={ticket.buy_screening} locale={locale} />
      <table className="w-full table-fixed text-right tabular-nums">
        <thead className="text-[var(--app-text-secondary)]">
          <tr className="[&>th]:py-1 [&>th]:font-normal">
            <th scope="col" className="w-[28%] text-left">
              {zh ? '标的' : 'Stock'}
            </th>
            <th scope="col">{zh ? '信号收盘价' : 'Close'}</th>
            <th scope="col">{zh ? '早盘限价' : 'Limit'}</th>
            <th scope="col">{zh ? '观察价' : 'Mark'}</th>
          </tr>
        </thead>
        {ticket.entries.map((item) => {
          const mark = item.last_observation;
          const match = actions.find(
            (action) =>
              action.symbol === item.symbol &&
              action.side === item.side &&
              action.strategy_id === item.strategy_id &&
              (action.action_id == null || action.action_id === item.action_id),
          );
          const name = item.display_name || match?.display_name;
          const unallocated =
            item.side === 'buy' &&
            plan?.blockers?.some(
              (blocker) =>
                blocker.action_id === item.action_id &&
                blocker.symbol === item.symbol &&
                blocker.reason === 'no_buy_capacity_or_target_delta',
            );
          return (
            <tbody
              key={item.action_id}
              className="border-t border-[var(--app-divider)]"
            >
              <tr className="align-top [&>*]:pt-1.5">
                <th className="text-left font-normal" scope="row">
                  <span className="block truncate text-sm font-semibold text-[var(--app-text)]">
                    {name || item.symbol}
                  </span>
                  {item.side === 'buy'
                    ? zh
                      ? '买'
                      : 'Buy'
                    : zh
                      ? '卖'
                      : 'Sell'}{' '}
                  {name && name !== item.symbol ? item.symbol : null}
                </th>
                <td>
                  <span className="block">
                    {item.reference_close == null
                      ? '—'
                      : formatCurrency(item.reference_close)}
                  </span>
                  {item.reference_date?.slice(5) ?? '—'}
                </td>
                <td>
                  <b className="block text-sm text-[var(--app-text)]">
                    {formatCurrency(Number(item.limit_price))}
                  </b>
                  {quoteTime(item.limit_quote_at)}
                </td>
                <td>
                  <span className="block text-sm font-medium text-[var(--app-text)]">
                    {mark ? formatCurrency(Number(mark.price)) : '—'}
                  </span>
                  {quoteTime(mark?.timestamp ?? null)}
                </td>
              </tr>
              <tr>
                <td colSpan={4} className="pb-1">
                  {unallocated && (
                    <span className="mr-2 inline-block font-medium text-[var(--app-warning-text)]">
                      {zh ? '当前分配 0 股' : '0 shares allocated'}
                    </span>
                  )}
                  {mark ? (
                    <span className="inline-block">
                      <LimitObservation mark={mark} locale={locale} />
                      {zh && mark.provider === 'tencent'
                        ? '腾讯'
                        : mark.provider}{' '}
                      ·{' '}
                      {zh
                        ? item.side === 'buy'
                          ? '较买入限价'
                          : '较卖出限价'
                        : 'vs limit'}{' '}
                      {markChange(mark.change_from_limit_pct)}
                    </span>
                  ) : zh ? (
                    '暂无发布后可核验报价'
                  ) : (
                    'No verified post-publication quote'
                  )}
                  {!noLinks && (
                    <span>
                      {' '}
                      ·{' '}
                      {item.actual.status === 'fills_linked'
                        ? (zh ? '成交均价 ' : 'Fill avg. ') +
                          formatCurrency(Number(item.actual.average_price), {
                            maximumFractionDigits: 4,
                          })
                        : item.actual.status === 'confirmed_not_executed'
                          ? zh
                            ? '已确认未操作'
                            : 'Confirmed no action'
                          : zh
                            ? '暂无可核验成交'
                            : 'No verified fills'}
                    </span>
                  )}
                </td>
              </tr>
            </tbody>
          );
        })}
      </table>
      <p className="border-t border-[var(--app-divider)] pt-1">
        {noLinks
          ? zh
            ? '账户暂无关联记录 · '
            : 'No linked account records · '
          : null}
        {zh
          ? '价差仅供观察，不计为账户收益'
          : 'Price change only. No account return is implied.'}
      </p>
    </div>
  );
}
