import {
  formatCurrency,
  formatPercent,
  formatQuantity,
} from '../../../shared/format';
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
  inline = false,
}: {
  inline?: boolean;
  channel: DailyTradingPlanResponse['notification'];
  locale: Locale;
}) {
  if (!channel) return null;
  const localOnly = channel.type === 'console';
  const zh = locale === 'zh';
  return (
    <p
      className={`flex flex-wrap items-baseline gap-x-2 text-xs leading-5 text-[var(--app-text-secondary)] ${inline ? '' : 'mt-2 justify-between'}`}
    >
      <span>
        {localOnly
          ? zh
            ? '仅本机日志，未开启手机推送'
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

function TicketPrice({
  label,
  value,
  stamp,
  align,
  primary = false,
}: {
  label?: string;
  value?: string | number | null;
  stamp: string;
  align: 'text-left' | 'text-center' | 'text-right';
  primary?: boolean;
}) {
  const amount = Number(value);
  const emphasis = primary ? 'font-semibold' : 'font-medium';
  return (
    <td className={label ? align : undefined}>
      {label && (
        <span aria-hidden="true" className="block">
          {label}
        </span>
      )}
      <span
        className={`block text-[var(--app-text)] ${emphasis} ${label ? 'leading-6' : ''} ${primary && label ? 'text-base' : 'text-sm'}`}
      >
        {Number.isFinite(amount) && amount > 0 ? formatCurrency(amount) : '—'}
      </span>
      {stamp}
    </td>
  );
}

function PublishedInstrument({
  item,
  name,
  zh,
}: {
  item: TicketReview['entries'][number];
  name?: string | null;
  zh: boolean;
}) {
  const buy = item.side === 'buy';
  const quantity = item.quantity;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-left">
      <span
        className={`shrink-0 rounded-[var(--app-radius-control)] px-2 py-0.5 font-semibold ${
          buy
            ? 'bg-[var(--app-accent-bg)] text-[var(--app-accent-text)]'
            : 'bg-[var(--app-info-bg)] text-[var(--app-info-text)]'
        }`}
      >
        {buy ? (zh ? '买入' : 'Buy') : zh ? '卖出' : 'Sell'}
      </span>
      <strong className="app-type-section-title min-w-0 text-[var(--app-text)] [overflow-wrap:anywhere]">
        {name || item.symbol}
      </strong>
      {name && name !== item.symbol && <span>{item.symbol}</span>}
      {quantity != null && Number.isSafeInteger(quantity) && quantity > 0 && (
        <span className="ml-auto whitespace-nowrap">
          {zh ? '早盘计划' : 'Planned'}{' '}
          <strong className="text-sm font-semibold text-[var(--app-text)]">
            {formatQuantity(quantity)} {zh ? '股' : 'shares'}
          </strong>
        </span>
      )}
    </div>
  );
}

export function MorningTicketReview({
  ticket,
  plan,
  locale,
  overview,
}: {
  ticket: TicketReview;
  plan?: DailyTradingPlanResponse;
  locale: Locale;
  overview?: { channel: DailyTradingPlanResponse['notification'] };
}) {
  const zh = locale === 'zh';
  const combinedReceipt =
    overview?.channel?.type === 'console' &&
    ticket.notification_status === 'console_only';
  const prices = [
    zh ? '信号收盘价' : overview ? 'Signal close' : 'Close',
    zh ? '早盘限价' : overview ? 'Morning limit' : 'Limit',
    zh ? '观察价' : overview ? 'Observed' : 'Mark',
  ];
  const actions =
    plan?.account_action_recommendation?.presentation?.actions ?? [];
  const noLinks = ticket.entries.every(
    (item) =>
      item.actual.status === 'no_linked_record' && !item.reported_status,
  );
  return (
    <div
      data-testid="morning-ticket-review"
      className="mt-2 min-w-0 text-xs leading-5 text-[var(--app-text-secondary)]"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 pb-1">
        <strong className="font-semibold text-[var(--app-text)]">
          {zh ? '早盘候选' : 'Morning tickets'} ·{' '}
          {quoteTime(ticket.published_at)}
        </strong>
        {combinedReceipt ? (
          <NotificationChannel
            channel={overview.channel}
            locale={locale}
            inline
          />
        ) : (
          <span>
            {notificationReceiptLabel(ticket.notification_status, locale)}
          </span>
        )}
      </div>
      {!overview && (
        <BuyScreeningNotice screen={ticket.buy_screening} locale={locale} />
      )}
      <table className="w-full table-fixed text-right tabular-nums [overflow-wrap:anywhere]">
        <thead
          className={overview ? 'sr-only' : 'text-[var(--app-text-secondary)]'}
        >
          <tr className="[&>th]:py-1 [&>th]:font-normal">
            {!overview && (
              <th scope="col" className="w-[28%] text-left">
                {zh ? '标的' : 'Stock'}
              </th>
            )}
            {prices.map((label) => (
              <th key={label} scope="col">
                {label}
              </th>
            ))}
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
              {overview && (
                <tr>
                  <th
                    colSpan={3}
                    scope="rowgroup"
                    className="pt-3 pb-1 font-normal"
                  >
                    <PublishedInstrument item={item} name={name} zh={zh} />
                  </th>
                </tr>
              )}
              <tr className="align-top [&>*]:pt-1.5">
                {!overview && (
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
                )}
                <TicketPrice
                  label={overview && prices[0]}
                  value={item.reference_close}
                  stamp={item.reference_date?.slice(5) ?? '—'}
                  align="text-left"
                />
                <TicketPrice
                  label={overview && prices[1]}
                  value={item.limit_price}
                  stamp={quoteTime(item.limit_quote_at)}
                  align="text-center"
                  primary
                />
                <TicketPrice
                  label={overview && prices[2]}
                  value={mark?.price}
                  stamp={quoteTime(mark?.timestamp)}
                  align="text-right"
                />
              </tr>
              <tr>
                <td
                  colSpan={overview ? 3 : 4}
                  className={overview ? 'py-2 text-left' : 'pb-1'}
                >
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
                        : item.reported_status === 'filled'
                          ? zh
                            ? '自报全部执行'
                            : 'Reported full'
                          : item.reported_status === 'partial'
                            ? zh
                              ? '自报部分执行'
                              : 'Reported partial'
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
      {overview && (
        <BuyScreeningNotice screen={ticket.buy_screening} locale={locale} />
      )}
      {overview && !combinedReceipt && (
        <NotificationChannel channel={overview.channel} locale={locale} />
      )}
    </div>
  );
}
