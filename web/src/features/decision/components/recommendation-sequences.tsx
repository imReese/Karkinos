import { useNavigate } from '@tanstack/react-router';
import { formatCurrency } from '../../../shared/format';
import type { PriceAttribution } from '../ticket-review-contract';
import {
  displayReturn,
  executionLabel,
  type OUTCOME_HORIZONS,
} from './daily-decision-outcomes';

export type Sample = {
  observed_count: number;
  directional_hit_count: number;
  directional_hit_rate: number | null;
  pending: number;
  unavailable: number;
  buy_mean_excess_pp: number | null;
  buy_excess_count: number;
  buy_mean_net_pct: number | null;
  buy_net_count: number;
  buy_net_win_rate?: number | null;
  sell_mean_avoided_move_pct?: number | null;
  sell_observed_count?: number;
  buy_payoff_ratio: number | null;
  worst_buy_drawdown_pct: number | null;
  buy_drawdown_count: number;
};
export type Horizons = Record<(typeof OUTCOME_HORIZONS)[number], Sample>;

type Topic = {
  metric: 'selection' | 'early_exit' | 'cost' | 'entry';
  horizon: string;
  adverse: number;
  observed: number;
  date: string;
  symbol: string;
  worst_value: number;
  sample_fingerprint: string;
  source_ref: string;
};
export type SequenceReview = {
  symbols: number;
  starts: number;
  start_horizons: Horizons;
  groups: Record<string, { tickets: number; horizons: Horizons }>;
  entries: {
    sequence: string;
    date: string;
    symbol: string;
    direction: 'sell' | 'buy';
    execution: string;
    source_ref: string;
    attribution: PriceAttribution;
  }[];
  research_topics: Topic[];
};

export function groupLabels(zh: boolean): Record<string, string> {
  return zh
    ? {
        all: '全部',
        starts: '每段首条',
        first: '窗口首次',
        restart: '重新出现',
        continuation: '延续',
        reminder: '重复提醒',
        unclassified: '无法分组',
      }
    : {
        all: 'All',
        starts: 'Sequence starts',
        first: 'First in window',
        restart: 'Restart',
        continuation: 'Continued',
        reminder: 'Reminder',
        unclassified: 'Unclassified',
      };
}

function money(value?: string) {
  return value == null
    ? '—'
    : formatCurrency(Number(value), { signDisplay: 'exceptZero' });
}

type Context = { asOf: string; strategy: string; zh: boolean };

export function SequenceDetail({
  data,
  asOf,
  strategy,
  zh,
}: Context & { data: SequenceReview }) {
  const labels = groupLabels(zh);
  return (
    <>
      <details>
        <summary className="cursor-pointer py-1 font-semibold">
          {zh ? '逐笔归因 · 全部推荐' : 'Attribution · All tickets'}
        </summary>
        <p className="app-muted">
          {zh
            ? '假设按原限价全部成交，与维持原仓位对比。正数表示到收盘时更有利。'
            : 'Assumes full execution at limit. Positive means better than unchanged holdings at close.'}
        </p>
        <table className="w-full table-fixed text-right [overflow-wrap:anywhere]">
          <thead>
            <tr>
              <th className="w-2/5 text-left">
                {zh ? '日期与标的' : 'Date and symbol'}
              </th>
              <th>{zh ? '价差' : 'Gross'}</th>
              <th>{zh ? '预计费用' : 'Est. fees'}</th>
              <th>{zh ? '净差额' : 'Net'}</th>
            </tr>
          </thead>
          <tbody>
            {data.entries.map((row) => (
              <tr
                key={row.source_ref}
                className="border-t border-[var(--app-divider)]"
              >
                <th
                  className="py-1 text-left font-normal"
                  title={row.source_ref}
                >
                  {row.date} · {row.symbol}{' '}
                  {zh
                    ? row.direction === 'buy'
                      ? '买入'
                      : '卖出'
                    : row.direction}
                  <span className="app-muted block">
                    {labels[row.sequence]} ·{' '}
                    {executionLabel(row.execution, zh ? 'zh' : 'en')}
                  </span>
                </th>
                <td>{money(row.attribution.modeled_gross)}</td>
                <td>
                  {row.attribution.modeled_fee == null
                    ? '—'
                    : formatCurrency(Number(row.attribution.modeled_fee))}
                </td>
                <td className="font-semibold">
                  {money(row.attribution.modeled_net)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
      <details>
        <summary className="cursor-pointer py-1 font-semibold">
          {zh ? '待验证的研究问题' : 'Research questions'} ·{' '}
          {data.research_topics.length}
        </summary>
        <p className="app-muted">
          {zh
            ? '仅用每段首条已到期且有对应证据的样本。列出不利次数、可比次数和差异最大的一例。只生成草稿，需人工创建任务并在后续新样本验证。'
            : 'Only observed starts with comparable evidence. Shows adverse counts, sample sizes and the worst example. Drafts require manual review and prospective testing.'}
        </p>
        {data.research_topics.map((topic) => (
          <ResearchQuestion
            key={topic.metric + topic.horizon}
            topic={topic}
            asOf={asOf}
            strategy={strategy}
            zh={zh}
          />
        ))}
      </details>
    </>
  );
}

function ResearchQuestion({
  topic: t,
  asOf,
  strategy,
  zh,
}: Context & { topic: Topic }) {
  const navigate = useNavigate();
  const [label, question] = (
    zh
      ? {
          selection: [
            '买入跑输同源市场',
            '短期追涨是否导致选股落后？按信号日前五日涨幅分组，对照同源市场，比较次日开盘起的超额。',
          ],
          cost: [
            '买入毛收益为正、扣费后为负',
            '小额成交是否因最低佣金失去优势？对照原方案检验过滤高成本占比交易后的净收益，保留未用现金。',
          ],
          entry: [
            '冻结报价起算低于次日开盘起算',
            '早盘溢价是否会回落？比较原报价与次日开盘两种假设入场，按相同退出日和可成交约束配对。',
          ],
          early_exit: [
            '卖出日收盘后继续上涨',
            '退出信号是否早于趋势结束？比较当日退出与延后一个交易日退出，计入持有期回撤和未成交。',
          ],
        }
      : {
          selection: [
            'Buy lagged matched market',
            'Does chasing recent gains weaken selection? Group by prior five-session returns and compare excess from the next open.',
          ],
          cost: [
            'Positive gross buy turned negative after costs',
            'Do minimum fees erode small trades? Compare filtering high cost shares against baseline with unused cash retained.',
          ],
          entry: [
            'Frozen quote lagged next-open entry',
            'Does a morning premium fade? Pair frozen-quote and next-open scenarios at a shared exit with execution constraints.',
          ],
          early_exit: [
            'Price rose after sell-day close',
            'Does the exit signal lead the trend reversal? Compare next-session exits with original exits including drawdown and unfilled orders.',
          ],
        }
  )[t.metric];
  const unit =
    t.metric === 'entry' || t.metric === 'selection'
      ? zh
        ? ' 个百分点'
        : ' pp'
      : '%';
  const title = t.horizon + ' · ' + label;
  const evidence =
    t.adverse +
    ' / ' +
    t.observed +
    ' · ' +
    t.date +
    ' · ' +
    t.symbol +
    ' · ' +
    displayReturn(t.worst_value, unit);
  const validation = zh
    ? '先冻结范围、费用、滑点及试验记录。仅用截止日之后的新样本做样本外配对验证，净改善不为正则不支持假设。'
    : 'Freeze scope, fees, slippage and trials first. Use only new paired observations after cutoff. Nonpositive net improvement fails the hypothesis.';
  const draft = {
    title,
    question: [
      question,
      validation,
      strategy + ' · ' + t.horizon + ' · ' + asOf,
      label + ' · ' + evidence,
      t.source_ref,
      t.sample_fingerprint,
    ].join('\n'),
  };
  return (
    <div className="border-t border-[var(--app-divider)] py-2">
      <p className="font-medium">{title}</p>
      <p>{evidence}</p>
      <p className="app-muted">{question}</p>
      <button
        type="button"
        className="app-button-secondary mt-1 min-h-8 px-2"
        onClick={() =>
          void navigate({
            to: '/ai-research',
            hash: 'ai-research-composer-title',
            state: { ticketResearchDraft: draft },
          })
        }
      >
        {zh ? '带入研究草稿' : 'Open research draft'}
      </button>
    </div>
  );
}
