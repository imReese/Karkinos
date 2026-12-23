import {
  formatCurrency,
  formatPercent,
  formatQuantity,
} from '../../../shared/format';
import { useQuoteExpired } from './decision-trading-plan-model';
import { handleClientNavigation } from '../../../shared/routing/client-navigate';
import type { Locale } from '../../../shared/preferences/context';
import type { DailyTradingPlanResponse } from '../api';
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
  const zh = locale === 'zh';
  if (!Number.isFinite(until) || expired || mark.within_limit == null)
    return <span>{zh ? '仅历史观察' : 'Past quote'} · </span>;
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

function ticketAmount(value?: string | number | null) {
  const amount = Number(value);
  return Number.isFinite(amount) && amount > 0 ? formatCurrency(amount) : '—';
}

function TicketPrice({
  value,
  stamp,
  primary = false,
}: {
  value?: string | number | null;
  stamp: string;
  primary?: boolean;
}) {
  return (
    <td>
      <span
        className={`block text-sm text-[var(--app-text)] ${primary ? 'font-semibold' : 'font-medium'}`}
      >
        {ticketAmount(value)}
      </span>
      {stamp}
    </td>
  );
}

export function TicketExecution({
  actual,
  quantity,
  zh,
  reported,
}: {
  actual: TicketReview['entries'][number]['actual'];
  quantity?: number;
  zh: boolean;
  reported?: TicketReview['entries'][number]['reported_status'];
}) {
  if (actual.status !== 'fills_linked') {
    if (reported === 'filled')
      return <span>{zh ? '自报全部执行' : 'Reported full'}</span>;
    if (reported === 'partial')
      return <span>{zh ? '自报部分执行' : 'Reported partial'}</span>;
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
    return labels[actual.status];
  }
  return (
    <span>
      {quantity != null && Number(actual.quantity) < quantity
        ? zh
          ? '部分成交'
          : 'Partially filled'
        : quantity != null && Number(actual.quantity) > quantity
          ? zh
            ? '成交超出计划'
            : 'Filled above plan'
          : zh
            ? '已关联成交'
            : 'Linked fills'}{' '}
      {Number(actual.quantity)} {zh ? '股' : 'shares'} · {zh ? '均价' : 'Avg.'}{' '}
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
    <tr className="border-t border-[var(--app-divider)] [&>*]:py-2">
      <td>
        <span
          className={`shrink-0 rounded-[var(--app-radius-control)] px-2 py-0.5 font-semibold ${
            buy
              ? 'bg-[var(--app-accent-bg)] text-[var(--app-accent-text)]'
              : 'bg-[var(--app-info-bg)] text-[var(--app-info-text)]'
          }`}
        >
          {buy ? (zh ? '买入' : 'Buy') : zh ? '卖出' : 'Sell'}
        </span>
      </td>
      <th
        scope="row"
        className="px-2 text-left text-sm font-semibold text-[var(--app-text)] [overflow-wrap:anywhere]"
      >
        {name || item.symbol}
      </th>
      <td className="text-right text-sm text-[var(--app-text)]">
        {quantity != null && Number.isSafeInteger(quantity) && quantity > 0
          ? formatQuantity(quantity) + (zh ? ' 股' : ' shares')
          : '—'}
      </td>
      <td className="pl-2 text-right text-base font-semibold text-[var(--app-text)]">
        {ticketAmount(item.limit_price)}
      </td>
    </tr>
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
  const actions =
    plan?.account_action_recommendation?.presentation?.actions ?? [];
  const noLinks = ticket.entries.every(
    (item) =>
      item.actual.status === 'no_linked_record' && !item.reported_status,
  );
  const rows = ticket.entries.map((item) => {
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

    const status = (unallocated || !noLinks) && (
      <>
        {unallocated && (
          <span className="mr-2 inline-block font-medium text-[var(--app-warning-text)]">
            {zh ? '当前分配 0 股' : '0 shares allocated'}
          </span>
        )}
        {!noLinks && (
          <TicketExecution
            actual={item.actual}
            quantity={item.quantity}
            zh={zh}
            reported={item.reported_status}
          />
        )}
      </>
    );
    return { item, name, status };
  });
  const details = (
    <>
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
      <table
        aria-label={zh ? '价格明细' : 'Price details'}
        className="w-full table-fixed text-right tabular-nums [overflow-wrap:anywhere]"
      >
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
        {rows.map(({ item, name, status }) => {
          const mark = item.last_observation;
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
                <TicketPrice
                  value={item.reference_close}
                  stamp={item.reference_date?.slice(5) ?? '—'}
                />
                <TicketPrice
                  value={item.limit_price}
                  stamp={quoteTime(item.limit_quote_at)}
                  primary
                />
                <TicketPrice
                  value={mark?.price}
                  stamp={quoteTime(mark?.timestamp)}
                />
              </tr>
              <tr>
                <td colSpan={4} className="pb-1">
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
                  {!overview && status && (
                    <span className="ml-2">{status}</span>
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
      {overview && !combinedReceipt && (
        <NotificationChannel channel={overview.channel} locale={locale} />
      )}
    </>
  );
  return (
    <div
      data-testid="morning-ticket-review"
      className="mt-2 min-w-0 text-xs leading-5 text-[var(--app-text-secondary)]"
    >
      {overview ? (
        <>
          <table className="w-full border-b border-[var(--app-divider)] text-left tabular-nums">
            <caption className="pb-1 text-left font-medium">
              {zh ? '早盘原计划' : 'Original morning plan'}
            </caption>
            <thead>
              <tr className="[&>th]:pb-1 [&>th]:font-normal">
                <th scope="col" className="w-10">
                  {zh ? '方向' : 'Side'}
                </th>
                <th scope="col" className="px-2">
                  {zh ? '股票' : 'Stock'}
                </th>
                <th scope="col" className="text-right">
                  {zh ? '数量' : 'Quantity'}
                </th>
                <th scope="col" className="pl-2 text-right">
                  {zh ? '参考价' : 'Reference price'}
                </th>
              </tr>
            </thead>
            {rows.map(({ item, name, status }) => (
              <tbody key={item.action_id}>
                <PublishedInstrument item={item} name={name} zh={zh} />
                {status && (
                  <tr>
                    <td colSpan={4} className="pb-2">
                      {status}
                    </td>
                  </tr>
                )}
              </tbody>
            ))}
          </table>
          <BuyScreeningNotice screen={ticket.buy_screening} locale={locale} />
          <details key={ticket.scan_run_id}>
            <summary className="cursor-pointer py-2 font-medium">
              {zh ? '价格与通知明细' : 'Prices and notifications'}
            </summary>
            <p className="pb-2">
              {zh
                ? '参考价取自早盘限价，买入为最高价，卖出为最低价。'
                : 'The reference price is the morning limit, the maximum for buys and minimum for sells.'}
            </p>
            {details}
          </details>
        </>
      ) : (
        details
      )}
    </div>
  );
}
