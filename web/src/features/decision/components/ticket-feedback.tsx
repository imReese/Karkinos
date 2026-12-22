import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useRecordDecisionOutcomeReviewMutation } from '../api-hooks';
import type {
  AccountReview,
  ReportedExecution,
} from '../ticket-review-contract';
import { quoteTime } from './ticket-review';

const amount = /^[0-9]{1,10}(?:[.][0-9]{1,8})?$/;
const field =
  'app-field w-full min-w-0 rounded-[var(--app-radius-control)] px-2 py-2';

export function TicketFeedback({
  signalId,
  day,
  review,
  target,
  locale,
}: {
  signalId: number;
  day: string;
  review: AccountReview;
  target: NonNullable<AccountReview['feedback_target']>;
  locale: 'zh' | 'en';
}) {
  const zh = locale === 'zh';
  const labels = {
    filled: zh ? '全部执行' : 'Fully executed',
    partial: zh ? '部分执行' : 'Partially executed',
    not_executed: zh ? '未执行' : 'Not executed',
  };
  const { plan, feedback, broker_suggestions: suggestions } = review;
  const queryClient = useQueryClient();
  const record = useRecordDecisionOutcomeReviewMutation();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ReportedExecution['status'] | ''>('');
  const [qty, setQty] = useState('');
  const [price, setPrice] = useState('');
  const [fee, setFee] = useState('');
  const [note, setNote] = useState('');
  const [key] = useState(
    () =>
      'ticket-review:' +
      signalId +
      ':' +
      (globalThis.crypto?.randomUUID?.() ?? Date.now()),
  );
  const skip = status === 'not_executed';
  const shares = status === 'filled' ? plan.quantity : Number(qty);
  const valid =
    status &&
    note.trim() &&
    (skip ||
      (Number.isSafeInteger(shares) &&
        shares > 0 &&
        (status === 'filled' || shares < plan.quantity) &&
        amount.test(price) &&
        Number(price) > 0 &&
        (!fee || amount.test(fee))));
  const save = () => {
    if (!valid || !status || record.isPending) return;
    record.mutate({
      signalId,
      idempotency_key: key,
      reviewed_by: 'local-operator',
      user_decision: skip ? 'ignored' : 'acted',
      outcome: skip ? 'not_executed' : 'inconclusive',
      note: note.trim(),
      expected_target_fingerprint: target.target_fingerprint,
      ticket_feedback: {
        report_date: day,
        ticket_fingerprint: target.ticket_fingerprint,
        previous_review_id: target.previous_review_id,
        status,
        ...(!skip && {
          quantity: shares,
          average_price: price,
          total_fee: fee || null,
        }),
      },
    });
  };
  return (
    <div className="my-2 space-y-2 text-xs leading-5 [overflow-wrap:anywhere]">
      {feedback && (
        <div
          role="status"
          className="border-l-2 border-[var(--app-accent)] pl-2"
        >
          <b>
            {zh ? '人工反馈' : 'Self-report'} · {labels[feedback.status]}
          </b>
          {feedback.quantity != null && (
            <>
              {' '}
              · {feedback.quantity} × ¥{feedback.average_price} ·{' '}
              {zh ? '总费用' : 'Total fees'} {feedback.total_fee ?? '—'}
            </>
          )}
          <p>{feedback.note}</p>
        </div>
      )}
      <button
        type="button"
        className="app-button-secondary min-h-8 px-3"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {open
          ? zh
            ? '收起反馈'
            : 'Close feedback'
          : feedback
            ? zh
              ? '更正反馈'
              : 'Correct feedback'
            : zh
              ? '记录实际操作'
              : 'Report action'}
      </button>
      {open && (
        <fieldset
          disabled={record.isPending || record.isSuccess}
          className="grid min-w-0 gap-2 border-t border-[var(--app-divider)] pt-2"
        >
          {suggestions?.length ? (
            <div>
              <p>
                {zh
                  ? '以下是同日同方向的券商流水候选。请核对账户和成交，点击仅填入该笔量价。'
                  : 'Same-day broker candidates. Check account and trade. Select one to prefill only its quantity and price.'}
              </p>
              {suggestions.map((row) => (
                <button
                  type="button"
                  key={row.row_fingerprint}
                  className="app-button-secondary mr-1 my-1 min-h-8 px-2"
                  onClick={() => {
                    setStatus(
                      row.quantity === plan.quantity ? 'filled' : 'partial',
                    );
                    setQty(String(row.quantity));
                    setPrice(row.price);
                    setFee('');
                  }}
                >
                  {quoteTime(row.occurred_at)} · {row.quantity} × ¥{row.price} ·{' '}
                  {row.row_fingerprint.slice(-6)}
                </button>
              ))}
            </div>
          ) : null}
          <label>
            {zh ? '当日执行情况' : 'Execution that day'}
            <select
              className={field}
              value={status}
              onChange={(e) => setStatus(e.target.value as typeof status)}
            >
              <option value="">{zh ? '请选择' : 'Choose an action'}</option>
              <option value="filled">
                {labels.filled} · {plan.quantity}
              </option>
              {plan.quantity > 1 && (
                <option value="partial">{labels.partial}</option>
              )}
              {target.allow_skip && (
                <option value="not_executed">{labels.not_executed}</option>
              )}
            </select>
          </label>
          {status && !skip && (
            <div className="grid gap-2 sm:grid-cols-2">
              {status === 'partial' && (
                <label>
                  {zh ? '成交股数' : 'Shares'} (1–{plan.quantity - 1})
                  <input
                    className={field}
                    type="number"
                    min={1}
                    max={plan.quantity - 1}
                    value={qty}
                    onChange={(e) => setQty(e.target.value)}
                  />
                </label>
              )}
              <label>
                {zh ? '实际成交均价' : 'Average fill price'}
                <input
                  className={field}
                  inputMode="decimal"
                  value={price}
                  onChange={(e) => setPrice(e.target.value)}
                />
              </label>
              <label>
                {zh ? '总费用（未知留空）' : 'All fees (blank if unknown)'}
                <input
                  className={field}
                  inputMode="decimal"
                  value={fee}
                  onChange={(e) => setFee(e.target.value)}
                />
              </label>
            </div>
          )}
          <label>
            {skip
              ? zh
                ? '未执行原因'
                : 'Reason for skipping'
              : zh
                ? '反馈说明'
                : 'Note'}
            <textarea
              className={field}
              maxLength={4000}
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <p className="app-muted">
            {zh
              ? '仅追加复盘记录。请填写当日累计成交，不会下单或修改账本。'
              : 'Use the day’s cumulative fills. This appends a review only, with no order or ledger change.'}
          </p>
          <button
            type="button"
            className="app-button-primary min-h-9 px-3 disabled:opacity-50"
            disabled={!valid}
            onClick={save}
          >
            {zh ? '确认保存反馈' : 'Confirm feedback'}
          </button>
        </fieldset>
      )}
      {(record.isError ||
        (record.data && !record.data.target_binding_valid)) && (
        <p role="alert">
          {zh
            ? '反馈未能核验，请刷新证据再确认。'
            : 'Could not verify. Refresh evidence and check again.'}
          <button
            type="button"
            className="app-button-secondary px-2"
            onClick={() =>
              void queryClient.invalidateQueries({
                queryKey: ['decision', 'daily-report', day],
              })
            }
          >
            {zh ? '刷新证据' : 'Refresh'}
          </button>
        </p>
      )}
    </div>
  );
}
