import { useQuery } from '@tanstack/react-query';
import { Activity, ChevronRight, RefreshCw } from 'lucide-react';
import { useState } from 'react';

import { formatTimestamp } from '../../../shared/format';
import { apiClient } from '../../../shared/api/client';
import { usePreferences } from '../../../shared/preferences/context';
import { formatPublicCode } from '../../../shared/public-labels';
import { EvidenceDrawer } from '../../../shared/ui/workbench';

type Section = {
  status?: string;
  as_of?: string | null;
  reason?: string | null;
  last_success_at?: string | null;
  next_at?: string | null;
};

type DailyDiagnostics = {
  as_of: string;
  runtime: Section & { components?: Record<string, Section> };
  account: Section & { manual_action?: string };
  daily_bars: Section & {
    trade_date?: string;
    expected_date?: string;
    row_count?: number;
    provider?: string;
  };
  history: Section & {
    trade_date?: string;
    uncovered?: number;
    exchanges?: Record<string, number>;
    halted?: number;
  };
  budget: Section & {
    sdk?: {
      enforcing: boolean;
      endpoints: Record<
        string,
        {
          used: number;
          limits: { daily?: number };
          retry_at?: string | null;
          background_retry_at?: string | null;
        }
      >;
    };
    delayed?: { count: number; next_at: string | null };
    groups?: Record<string, { used: number; limit: number; remaining: number }>;
    reset_at?: string;
  };
  rehearsal?: Section & {
    phase?: string;
    decision_date?: string;
    buy_count?: number;
    sell_count?: number;
    raw_signal_count?: number;
    holding_count?: number;
    required_quote_count?: number;
    required_quote_symbols?: string[];
    pending_fund_nav_count?: number;
    excluded_counts?: Record<string, number>;
    blockers?: string[];
  };
  research: Section & {
    run_date?: string;
    attempts?: number;
    first_blocker?: string;
    start_before?: string;
  };
  new_forward_window?: {
    status: string;
    checkpoint?: string;
    minimum_observations?: number;
    remaining_weekdays?: number;
    available_sessions?: number;
    calendar_verified?: boolean;
  };
  decision: Section & { candidates?: number; supplement?: string };
  window: Section & {
    window_start?: string;
    window_end?: string;
    official_calendar_verified?: boolean;
  };
};

type Locale = 'zh' | 'en';
const statusCopy: Record<string, [string, string]> = {
  ready: ['就绪', 'Ready'],
  signals: ['预演有信号', 'Signals'],
  no_signal: ['无信号', 'No signals'],
  filtered: ['已筛除', 'Filtered'],
  available: ['已排期', 'Scheduled'],
  failed: ['失败', 'Failed'],
  expired: ['已过期', 'Expired'],
  blocked: ['已阻断', 'Blocked'],
  pending: ['排队中', 'Queued'],
  leased: ['运行中', 'Running'],
  completed: ['已完成', 'Completed'],
  degraded: ['部分可用', 'Degraded'],
  stale: ['已过期', 'Stale'],
  missing: ['缺少记录', 'Missing'],
  claim_in_progress: ['已开始', 'In progress'],
  claim_unresolved_after_window: ['待核实', 'Unresolved'],
  formal_candidate: ['已生成候选', 'Candidates ready'],
  completed_no_signal: ['无信号', 'No signal'],
  waiting_for_decision_window: ['等待窗口', 'Scheduled'],
  due: ['窗口已开', 'Due'],
  missed_decision_window: ['已错过', 'Missed'],
  not_trading_day: ['休市', 'Market closed'],
  exhausted: ['部分用尽', 'At capacity'],
  disabled: ['未启用', 'Disabled'],
};
const reasons: Record<string, [string, string]> = {
  full_market_universe_snapshot_missing: [
    '当日股票池尚未就绪',
    'Market roster unavailable',
  ],
  full_market_daily_receipt_replay_failed: [
    '全市场日线回执核验失败',
    'Market receipts could not be verified',
  ],
  rehearsal_inputs_unavailable: [
    '预演输入暂不可用',
    'Preview inputs unavailable',
  ],
  rehearsal_valuation_changed: [
    '预演估值快照不一致',
    'Valuation changed during preview',
  ],
  rehearsal_integrity_invalid: ['预演记录校验失败', 'Invalid preview record'],
  rehearsal_preparation_invalid: ['准备证据不完整', 'Incomplete preparation'],
  rehearsal_scan_boundary_invalid: [
    '扫描结果无法核验',
    'Scan could not be verified',
  ],
  board_permission_disabled: ['板块权限未开通', 'Board unavailable'],
  board_permission_unknown: ['板块权限待确认', 'Board permission unknown'],
  insufficient_cash_for_one_lot: [
    '资金不足一手',
    'Insufficient cash for a lot',
  ],
  signal_selection_changed_after_quote_freeze: [
    '冻结行情后选集发生变化',
    'Signal selection changed after quote capture',
  ],
  forward_seed_verified_job_failed: [
    '历史行情核验失败，需检查失败批次',
    'Historical verification failed. Inspect the failed batch.',
  ],
  deepseek_off_peak_runway_insufficient: [
    '剩余低峰时段不足',
    'Insufficient off-peak time',
  ],
  research_worker_job_deadline_elapsed: [
    '研究任务已超过截止时间',
    'Research deadline elapsed',
  ],
  market_daily_provider_call_budget_exhausted: [
    '等待数据源额度重置',
    'Waiting for provider budget reset',
  ],
  full_market_daily_symbol_coverage_unverified: [
    '历史证券覆盖不完整',
    'Incomplete historical coverage',
  ],
  forward_seed_verified_jobs_incomplete: [
    '等待历史行情验证',
    'Waiting for verified history',
  ],
  market_daily_ingestion_receipt_drift: [
    '行情回执校验失败',
    'Market receipt failed verification',
  ],
  daily_candidate_background_window_missed: [
    '未在正式窗口内运行',
    'Reviewed window elapsed',
  ],
  awaiting_verified_research_inputs: [
    '等待研究数据',
    'Waiting for verified inputs',
  ],
  awaiting_independent_validation: [
    '等待独立验证',
    'Awaiting independent validation',
  ],
  simulation_policy_disabled: [
    '独立模拟已停用，账户推荐照常运行',
    'Independent simulation disabled. Account recommendations run separately.',
  ],
};

function localTime(value?: string | null) {
  if (!value) return '—';
  if (!/(Z|[+-]\d\d:\d\d)$/.test(value))
    return value.slice(0, 16).replace('T', ' ');
  const at = new Date(value);
  if (!Number.isFinite(at.getTime())) return '—';
  return formatTimestamp(value);
}

function status(value: string | undefined, locale: Locale) {
  const key = value ?? 'unavailable';
  return (
    statusCopy[key]?.[locale === 'zh' ? 0 : 1] ??
    (locale === 'zh' ? '待核实' : 'Unknown')
  );
}

function tone(value?: string) {
  if (
    [
      'ready',
      'available',
      'completed',
      'formal_candidate',
      'completed_no_signal',
    ].includes(value ?? '')
  )
    return 'success';
  if (
    ['blocked', 'failed', 'expired', 'missed_decision_window'].includes(
      value ?? '',
    )
  )
    return 'danger';
  if (
    [
      'pending',
      'leased',
      'due',
      'waiting_for_decision_window',
      'not_trading_day',
      'disabled',
      'claim_in_progress',
    ].includes(value ?? '')
  )
    return 'neutral';
  return 'warning';
}

function reasonLabel(code: string, locale: Locale) {
  const key = code.replace(/^promoted_strategy_universe_scan:/, '');
  return (
    reasons[key]?.[locale === 'zh' ? 0 : 1] ?? formatPublicCode(key, locale)
  );
}

type DiagnosticItem = {
  title: string;
  state: Section;
  summary: string;
  details?: Array<string | null | undefined>;
  action: string | null;
};

function diagnosticsRows(
  data: DailyDiagnostics,
  locale: Locale,
): Array<{ title: string; rows: DiagnosticItem[] }> {
  const zh = locale === 'zh';
  const {
    runtime,
    account,
    daily_bars: bars,
    rehearsal,
    history,
    budget,
    research,
    new_forward_window: forward,
    decision,
    window,
  } = data;
  const components: Record<string, string> = {
    api: 'API',
    database: zh ? '数据库' : 'Database',
    background_worker: zh ? '数据进程' : 'Data worker',
    research_worker: zh ? '研究进程' : 'Research worker',
    valuation_read: zh ? '估值' : 'Valuation',
  };
  const quotas = Object.entries(budget.groups ?? {});
  const exhausted = quotas.filter(([, group]) => group.remaining === 0);
  const operations = Object.entries(budget.sdk?.endpoints ?? {});
  const cooled = operations.filter(
    ([, item]) => item.retry_at || item.background_retry_at,
  );
  const windowText =
    window.official_calendar_verified &&
    window.window_start &&
    window.window_end
      ? localTime(window.window_start) +
        ' – ' +
        localTime(window.window_end).slice(-5)
      : '—';
  return [
    {
      title: zh ? '决策与研究' : 'Decisions and research',
      rows: [
        {
          title: zh ? '今日正式决策' : 'Daily decision',
          state: decision,
          summary: decision.reason
            ? reasonLabel(decision.reason, locale)
            : decision.candidates != null
              ? (zh ? '正式候选 ' : 'Candidates ') + decision.candidates
              : '—',
          details:
            decision.supplement && decision.supplement !== 'not_due'
              ? [
                  (zh ? '补充预览 · ' : 'Morning preview · ') +
                    formatPublicCode(decision.supplement, locale),
                ]
              : [],
          action: [
            'failed',
            'blocked',
            'claim_unresolved_after_window',
          ].includes(decision.status ?? '')
            ? zh
              ? '查看决策页的当日记录'
              : 'Inspect the daily decision report'
            : null,
        },
        ...(rehearsal && rehearsal.status !== 'pending'
          ? [
              {
                title: zh
                  ? '次日预演 · 只读'
                  : 'Next-session preview · Read only',
                state: rehearsal,
                summary: rehearsal.blockers?.length
                  ? reasonLabel(rehearsal.blockers[0], locale)
                  : rehearsal.decision_date
                    ? zh
                      ? `${rehearsal.decision_date} · 买入 ${rehearsal.buy_count ?? 0} · 卖出 ${rehearsal.sell_count ?? 0}`
                      : `${rehearsal.decision_date} · Buy ${rehearsal.buy_count ?? 0} · Sell ${rehearsal.sell_count ?? 0}`
                    : '—',
                details: [
                  rehearsal.phase
                    ? (zh
                        ? rehearsal.phase === 'nav'
                          ? '净值复查'
                          : '收盘后检查'
                        : rehearsal.phase === 'nav'
                          ? 'NAV review'
                          : 'Close review') +
                      ' · ' +
                      rehearsal.decision_date
                    : null,
                  rehearsal.raw_signal_count != null
                    ? (zh ? '原始信号 ' : 'Raw signals ') +
                      rehearsal.raw_signal_count
                    : null,
                  rehearsal.holding_count != null
                    ? (zh ? '持仓股票 ' : 'Held stocks ') +
                      rehearsal.holding_count
                    : null,
                  rehearsal.pending_fund_nav_count
                    ? (zh ? '待确认基金净值 ' : 'Pending fund NAVs ') +
                      rehearsal.pending_fund_nav_count
                    : null,
                  rehearsal.required_quote_symbols?.length
                    ? (zh ? '明早需报价 · ' : 'Quotes needed · ') +
                      rehearsal.required_quote_symbols.join(' · ')
                    : null,
                  ...Object.entries(rehearsal.excluded_counts ?? {}).map(
                    ([key, n]) => reasonLabel(key, locale) + ' · ' + n,
                  ),
                  ...(rehearsal.blockers ?? [])
                    .slice(1, 5)
                    .map((key) => reasonLabel(key, locale)),
                ],
                action: zh
                  ? '预演不产生订单。仍需次日核对账户、实时报价和逐单风控。'
                  : 'No orders. Account, live quotes and risk still need a fresh check.',
              },
            ]
          : []),
        {
          title: zh ? '下次正式窗口' : 'Next reviewed window',
          state:
            windowText === '—' && window.status === 'available'
              ? { ...window, status: 'unavailable' }
              : window,
          summary: windowText,
          action: window.official_calendar_verified
            ? zh
              ? '保持本地服务在线'
              : 'Keep the local service running'
            : zh
              ? '核查交易日历'
              : 'Check calendar verification',
        },
        {
          title: zh ? '夜间研究' : 'Research job',
          state: research,
          summary: research.reason
            ? reasonLabel(research.reason, locale)
            : (research.run_date ?? '—'),
          details: [
            research.reason ? research.run_date : null,
            research.attempts != null
              ? `${research.attempts}${zh ? ' 次认领' : ' claims'}`
              : null,
            research.first_blocker
              ? (zh ? '首个阻塞原因 · ' : 'First blocker · ') +
                reasonLabel(research.first_blocker, locale)
              : null,
            research.start_before
              ? (zh ? '需在此时间前启动 · ' : 'Start before · ') +
                localTime(research.start_before)
              : null,
          ],
          action: research.next_at
            ? zh
              ? '等待下一次调度'
              : 'Await the scheduled attempt'
            : null,
        },
        ...(forward?.status === 'insufficient_weekdays' ||
        forward?.status === 'insufficient_sessions'
          ? [
              {
                title: zh
                  ? '新前向验证期限不足'
                  : 'New forward test window too short',
                state: { status: 'blocked' },
                summary: zh
                  ? `截至 ${forward.checkpoint} 剩 ${forward.available_sessions ?? forward.remaining_weekdays} 个${forward.calendar_verified ? '已核验交易日' : '工作日'}，至少需 ${forward.minimum_observations} 个交易日`
                  : `${forward.available_sessions ?? forward.remaining_weekdays} ${forward.calendar_verified ? 'verified sessions' : 'possible weekdays'} left through ${forward.checkpoint}, ${forward.minimum_observations} sessions required`,
                details: [
                  zh
                    ? '从明天起统计，未核验年份只计算周一至周五。已开始的观察按原计划评估。'
                    : 'From tomorrow, unknown calendar years use weekdays only. Existing observations retain their own schedules.',
                ],
                action: zh
                  ? '复核新模拟授权的检查点，保留原有验证记录。'
                  : 'Review the checkpoint for a new simulation without modifying earlier evaluations.',
              },
            ]
          : []),
      ],
    },
    {
      title: zh ? '行情数据' : 'Market data',
      rows: [
        {
          title: zh ? '股票日线回执' : 'Stock daily receipt',
          state: bars,
          summary: bars.trade_date
            ? [bars.trade_date, bars.row_count?.toLocaleString(), bars.provider]
                .filter(Boolean)
                .join(' · ')
            : '—',
          details: bars.expected_date
            ? [(zh ? '应覆盖至 ' : 'Expected through ') + bars.expected_date]
            : [],
          action:
            bars.status === 'ready'
              ? null
              : zh
                ? '检查最新交易日的行情回执'
                : 'Review the last closed session’s receipt',
        },
        {
          title: zh ? '历史覆盖' : 'History coverage',
          state: history,
          summary:
            history.uncovered != null
              ? (zh ? '缺口 ' : 'Missing ') +
                history.uncovered.toLocaleString() +
                (zh ? ' 个证券交易日' : ' symbol sessions')
              : '—',
          details: [
            history.trade_date,
            ...Object.entries(history.exchanges ?? {}).map(
              ([exchange, n]) => exchange + ' · ' + n.toLocaleString(),
            ),
            history.halted != null
              ? (zh ? '已核实停牌 ' : 'Verified halts ') + history.halted
              : null,
          ],
          action:
            history.status === 'ready'
              ? null
              : zh
                ? '检查缺口所属交易所、停牌证据和数据源'
                : 'Check exchange coverage, suspensions and data sources',
        },
        {
          title: zh ? '数据源额度' : 'Provider budget',
          state: {
            ...budget,
            status: quotas.length
              ? exhausted.length || cooled.length
                ? 'exhausted'
                : 'ready'
              : 'unavailable',
            next_at: budget.delayed?.next_at ?? budget.reset_at,
          },
          summary: budget.delayed?.count
            ? zh
              ? `${budget.delayed.count} 个任务等待重试`
              : `${budget.delayed.count} jobs waiting to retry`
            : [...exhausted, ...cooled].map(([name]) => name).join(' · ') ||
              (quotas.length
                ? zh
                  ? '各来源均有剩余'
                  : 'Capacity available'
                : '—'),
          details: [
            ...quotas.map(
              ([name, item]) =>
                (zh ? '任务预留 · ' : 'Attempts · ') +
                name +
                ' · ' +
                item.used +
                ' / ' +
                item.limit,
            ),
            ...(budget.sdk && !budget.sdk.enforcing
              ? [
                  zh
                    ? 'SDK 用量仅计量，供应商余额未知'
                    : 'SDK metering only. Provider balance unknown.',
                ]
              : []),
            ...operations.map(
              ([name, item]) =>
                'SDK · ' +
                name +
                ' · ' +
                item.used +
                (item.limits.daily ? ' / ' + item.limits.daily : '') +
                (item.retry_at || item.background_retry_at
                  ? ' · ' +
                    (zh ? '可重试 ' : 'Retry ') +
                    localTime(item.retry_at || item.background_retry_at || '')
                  : ''),
            ),
            ...(budget.delayed?.count
              ? [(zh ? '等待重试 · ' : 'Delayed · ') + budget.delayed.count]
              : []),
          ],
          action:
            exhausted.length || cooled.length
              ? zh
                ? '请到行情页查看任务和接口的恢复时间'
                : 'Check the retry times for each upstream in Market'
              : null,
        },
      ],
    },
    {
      title: zh ? '账户与服务' : 'Account and services',
      rows: [
        {
          title: zh ? '账户证据' : 'Account evidence',
          state: account,
          summary: account.as_of
            ? (zh ? '快照 · ' : 'Snapshot · ') + localTime(account.as_of)
            : '—',
          action:
            account.manual_action && account.manual_action !== 'none'
              ? formatPublicCode(account.manual_action, locale)
              : null,
        },
        {
          title: zh ? '服务与进程' : 'Service and workers',
          state: runtime,
          summary:
            Object.entries(runtime.components ?? {})
              .filter(
                ([, v]) => !['ready', 'disabled'].includes(v.status ?? ''),
              )
              .map(([k]) => components[k])
              .join(' · ') ||
            (runtime.status === 'ready'
              ? zh
                ? '心跳正常'
                : 'Heartbeats current'
              : '—'),
          details: Object.entries(runtime.components ?? {}).map(([key, v]) =>
            [
              components[key] ?? key,
              status(v.status, locale),
              localTime(v.as_of),
            ].join(' · '),
          ),
          action:
            runtime.status === 'ready'
              ? null
              : zh
                ? '检查本地进程及服务日志'
                : 'Inspect local processes and logs',
        },
      ],
    },
  ];
}

const statusColors = {
  success: 'text-[var(--app-success-text)]',
  danger: 'text-[var(--app-danger-text)]',
  warning: 'text-[var(--app-warning-text)]',
  neutral: 'text-[var(--app-text-secondary)]',
};

function DiagnosticRow({
  row,
  locale,
}: {
  row: DiagnosticItem;
  locale: Locale;
}) {
  const zh = locale === 'zh';
  const { state } = row;
  const color = tone(state.status);
  const reason = state.reason ? reasonLabel(state.reason, locale) : null;
  const records = [
    reason && reason !== row.summary ? reason : null,
    ...(row.details ?? []),
    state.as_of && !row.summary.includes(localTime(state.as_of))
      ? (zh ? '记录时间' : 'Observed') + ' · ' + localTime(state.as_of)
      : null,
    state.last_success_at
      ? (zh ? '最近成功' : 'Last success') +
        ' · ' +
        localTime(state.last_success_at)
      : null,
    state.next_at
      ? (zh ? '下次调度或重置' : 'Next retry or reset') +
        ' · ' +
        localTime(state.next_at)
      : null,
  ];
  return (
    <details className="group min-w-0">
      <summary className="grid min-h-14 cursor-pointer list-none grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-3 py-3 text-left focus-visible:outline-2 focus-visible:outline-[var(--app-focus-ring)] [&::-webkit-details-marker]:hidden">
        <span className="min-w-0">
          <span className="block text-sm font-medium text-[var(--app-text)] group-hover:text-[var(--app-accent)]">
            {row.title}
          </span>
          <span className="mt-0.5 block text-xs leading-5 tabular-nums text-[var(--app-text-secondary)] [overflow-wrap:anywhere]">
            {row.summary}
          </span>
        </span>
        <span
          className={`inline-flex items-center gap-1.5 text-xs font-medium ${statusColors[color]}`}
        >
          <span
            aria-hidden="true"
            className="size-1.5 shrink-0 rounded-full bg-current"
          />
          {status(state.status, locale)}
        </span>
        <ChevronRight
          aria-hidden="true"
          size={15}
          className="text-[var(--app-text-tertiary)] transition-transform group-open:rotate-90"
        />
      </summary>
      <div className="mb-3 space-y-1 border-l-2 border-[var(--app-divider)] pl-3 text-xs leading-5 tabular-nums text-[var(--app-text-secondary)] [overflow-wrap:anywhere]">
        {records.map((line) => (line ? <p key={line}>{line}</p> : null))}
        <p className="text-[var(--app-text)]">
          {row.action ??
            (color === 'success' || color === 'neutral'
              ? zh
                ? '无需手动操作'
                : 'No manual step'
              : zh
                ? '请核查该项证据'
                : 'Review the underlying evidence')}
        </p>
      </div>
    </details>
  );
}

export function DailyDiagnosticsButton() {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const title = zh ? '每日运行诊断' : 'Daily diagnostics';
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ['operations', 'daily-diagnostics'],
    queryFn: () =>
      apiClient<DailyDiagnostics>('/api/operations/daily-diagnostics'),
    enabled: open,
    staleTime: 15_000,
    refetchInterval: open ? 60_000 : false,
    retry: false,
  });
  return (
    <>
      <button
        type="button"
        aria-label={title}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
        className="inline-flex min-h-9 items-center gap-1.5 rounded-[var(--app-radius-control)] px-2 text-xs font-medium text-[var(--app-text-secondary)] hover:bg-[var(--app-surface-raised)] hover:text-[var(--app-accent)] focus-visible:outline-2 focus-visible:outline-[var(--app-focus-ring)]"
      >
        <Activity aria-hidden="true" size={15} />
        <span>{zh ? '运行诊断' : 'Diagnostics'}</span>
      </button>
      <EvidenceDrawer
        open={open}
        onClose={() => setOpen(false)}
        title={title}
        closeLabel={zh ? '关闭诊断' : 'Close diagnostics'}
        className="w-full sm:w-[30rem]"
        footer={
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs tabular-nums text-[var(--app-text-secondary)]">
              {zh ? '北京时间' : 'Shanghai'} · {localTime(query.data?.as_of)}
            </span>
            <button
              type="button"
              className="app-button-secondary inline-flex min-h-10 items-center gap-1.5 rounded-[var(--app-radius-control)] px-3 text-xs"
              aria-label={zh ? '刷新状态' : 'Refresh'}
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              <RefreshCw aria-hidden="true" size={14} />
              {query.isFetching
                ? zh
                  ? '刷新中…'
                  : 'Refreshing…'
                : zh
                  ? '刷新状态'
                  : 'Refresh'}
            </button>
          </div>
        }
      >
        <div data-testid="daily-diagnostics" aria-busy={query.isFetching}>
          {query.isLoading ? (
            <p role="status" className="app-muted py-4 text-sm">
              {zh ? '正在读取运行记录…' : 'Loading daily records…'}
            </p>
          ) : query.isError || !query.data ? (
            <p
              role="alert"
              className="py-4 text-sm text-[var(--app-warning-text)]"
            >
              {zh
                ? '诊断数据读取失败，请重试。'
                : 'Diagnostics unavailable. Retry the request.'}
            </p>
          ) : (
            <div className="space-y-5">
              {diagnosticsRows(query.data, locale).map((group) => (
                <section key={group.title}>
                  <h3 className="mb-1 text-xs font-semibold tracking-wide text-[var(--app-accent)]">
                    {group.title}
                  </h3>
                  <div className="divide-y divide-[var(--app-divider)]">
                    {group.rows.map((row) => (
                      <DiagnosticRow
                        key={row.title}
                        row={row}
                        locale={locale}
                      />
                    ))}
                  </div>
                </section>
              ))}
            </div>
          )}
        </div>
      </EvidenceDrawer>
    </>
  );
}
