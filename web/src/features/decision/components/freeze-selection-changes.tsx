import { outcomeReason } from './daily-decision-outcomes';

type Values = {
  reason?: string;
  allocation_quantity?: number;
  frozen_close?: number;
};
type Delta = {
  count: number;
  order_only: boolean;
  sample: Array<{
    symbol: string;
    direction: string;
    change: 'added' | 'removed' | 'changed';
    before?: Values;
    after?: Values;
  }>;
};
export type SelectionChange =
  | { status: 'unavailable' }
  | {
      status: 'compared';
      selected: Delta;
      raw: Delta;
      excluded: Delta;
      changed_inputs: string[];
      portfolio_fields: string[];
      equity_changed: boolean;
    };

const fields: Record<string, [string, string]> = {
  available_cash: ['可用现金', 'Available cash'],
  cash_buffer_ratio: ['现金预留比例', 'Cash buffer'],
  board_buy_permissions_fingerprint: ['板块权限', 'Board permissions'],
  ledger_fingerprint: ['账本', 'Ledger'],
  ledger_cutoff_id: ['账本截止点', 'Ledger cutoff'],
  held_symbol_fingerprint: ['持仓标的', 'Holdings'],
  held_stock_count: ['持仓数量', 'Holding count'],
  valuation_status: ['估值状态', 'Valuation status'],
  fact_authority: ['估值来源', 'Valuation source'],
  strategy_bindings: ['策略或资格', 'Strategy or qualification'],
  market_date: ['行情日期', 'Market date'],
  market_universe_snapshot_id: ['股票池', 'Stock universe'],
  receipt_fingerprints: ['日线回执', 'Daily receipts'],
  safety_gate_fingerprint: ['风控开关', 'Safety settings'],
  evaluation_policy_fingerprint: ['筛选规则', 'Selection policy'],
  signal_selection_policy: ['排序规则', 'Ranking policy'],
};

export function FreezeSelectionChanges({
  change,
  locale,
}: {
  change: SelectionChange;
  locale: 'zh' | 'en';
}) {
  const zh = locale === 'zh';
  if (change.status !== 'compared')
    return (
      <p>
        {zh
          ? '缺少可核验的冻结前快照。'
          : 'Verified pre-freeze snapshot unavailable.'}
      </p>
    );
  const keys = [
    ...change.portfolio_fields,
    ...change.changed_inputs.filter((k) => k !== 'portfolio_binding'),
  ];
  const names = [
    ...new Set(
      keys.map(
        (k) => fields[k]?.[zh ? 0 : 1] ?? (zh ? '其他输入' : 'Other input'),
      ),
    ),
  ];
  function value(row?: Values) {
    if (!row) return '—';
    if (row.reason) return outcomeReason(row.reason, locale);
    return (
      [
        row.allocation_quantity != null
          ? zh
            ? `${row.allocation_quantity} 股`
            : `${row.allocation_quantity} shares`
          : null,
        row.frozen_close != null ? `¥${row.frozen_close}` : null,
      ]
        .filter(Boolean)
        .join(' · ') || (zh ? '在列' : 'Present')
    );
  }
  return (
    <section
      aria-label={zh ? '报价冻结差异' : 'Quote freeze changes'}
      className="min-w-0 space-y-1 border-l-2 border-[var(--app-divider)] pl-3"
    >
      <div className="font-semibold">
        {zh ? '报价冻结前后' : 'Before and after quote freeze'}
      </div>
      {names.length > 0 && <p>{names.join(' · ')}</p>}
      {change.equity_changed && (
        <p>
          {zh
            ? '估值总额也有变化，仅作对照。'
            : 'Equity changed. Shown for context.'}
        </p>
      )}
      {(['selected', 'excluded', 'raw'] as const).map((key, i) => {
        const delta = change[key];
        if (!delta.count && !delta.order_only) return null;
        const label = (
          zh
            ? ['入选标的', '买入排除原因', '原始信号']
            : ['Selected', 'Exclusions', 'Source signals']
        )[i];
        if (delta.order_only)
          return (
            <p key={key}>
              {label} · {zh ? '仅顺序变化' : 'Order changed'}
            </p>
          );
        return (
          <details key={key} open={key === 'selected'}>
            <summary className="cursor-pointer">
              {label} · {delta.count}
              {delta.count > delta.sample.length &&
                (zh ? '（显示前 8 条）' : ' (first 8)')}
            </summary>
            {delta.sample.map((item, j) => (
              <p key={j} className="tabular-nums">
                {item.symbol} ·{' '}
                {item.direction === 'buy'
                  ? zh
                    ? '买入'
                    : 'Buy'
                  : zh
                    ? '卖出'
                    : 'Sell'}{' '}
                ·{' '}
                {item.change === 'added'
                  ? zh
                    ? '新增'
                    : 'Added'
                  : item.change === 'removed'
                    ? zh
                      ? '移出'
                      : 'Removed'
                    : zh
                      ? '变更'
                      : 'Changed'}{' '}
                · {value(item.before)} → {value(item.after)}
              </p>
            ))}
          </details>
        );
      })}
    </section>
  );
}
