import { useQuery } from '@tanstack/react-query';
import { ChevronRight, RefreshCw } from 'lucide-react';
import { apiClient } from '../../../shared/api/client';
import { usePreferences } from '../../../shared/preferences/context';
import { formatPublicCode } from '../../../shared/public-labels';
import { StatusBadge } from '../../../shared/ui/workbench';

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
  research: Section & {
    run_date?: string;
    attempts?: number;
    first_blocker?: string;
    start_before?: string;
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
  signal_selection_changed_after_quote_freeze: [
    '冻结行情后选集发生变化',
    'Signal selection changed after quote capture',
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
};

function localTime(value?: string | null) {
  if (!value) return '—';
  if (!/(Z|[+-]\d\d:\d\d)$/.test(value))
    return value.slice(0, 16).replace('T', ' ');
  const at = new Date(value);
  if (!Number.isFinite(at.getTime())) return '—';
  return new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).format(at);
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

function diagnosticsRows(data: DailyDiagnostics, locale: Locale) {
  const zh = locale === 'zh';
  const {
    runtime,
    account,
    daily_bars: bars,
    history,
    budget,
    research,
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
      title: zh ? '服务与进程' : 'Service and workers',
      state: runtime,
      summary:
        Object.entries(runtime.components ?? {})
          .filter(([, v]) => !['ready', 'disabled'].includes(v.status ?? ''))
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
    {
      title: zh ? '账户证据' : 'Account evidence',
      state: account,
      summary: localTime(account.as_of),
      action:
        account.manual_action && account.manual_action !== 'none'
          ? formatPublicCode(account.manual_action, locale)
          : null,
    },
    {
      title: zh ? '股票日线回执' : 'Stock daily receipt',
      state: bars,
      summary: bars.trade_date
        ? [
            bars.trade_date,
            bars.row_count?.toLocaleString(),
            bars.provider,
          ].join(' · ')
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
      summary:
        [...exhausted, ...cooled].map(([name]) => name).join(' · ') ||
        (quotas.length ? (zh ? '各来源均有剩余' : 'Capacity available') : '—'),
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
    {
      title: zh ? '夜间研究' : 'Research job',
      state: research,
      summary: research.run_date
        ? [
            research.run_date,
            (research.attempts ?? 0) + (zh ? ' 次认领' : ' claims'),
          ].join(' · ')
        : '—',
      details: [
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
      action: ['failed', 'blocked', 'claim_unresolved_after_window'].includes(
        decision.status ?? '',
      )
        ? zh
          ? '查看决策页的当日记录'
          : 'Inspect the daily decision report'
        : null,
    },
    {
      title: zh ? '下次正式窗口' : 'Next reviewed window',
      state: window,
      summary: windowText,
      action: window.official_calendar_verified
        ? zh
          ? '保持本地服务在线'
          : 'Keep the local service running'
        : zh
          ? '核查交易日历'
          : 'Check calendar verification',
    },
  ];
}

export function DailyDiagnosticsPanel() {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const query = useQuery({
    queryKey: ['operations', 'daily-diagnostics'],
    queryFn: () =>
      apiClient<DailyDiagnostics>('/api/operations/daily-diagnostics'),
    staleTime: 15_000,
    refetchInterval: 60_000,
    retry: false,
  });
  return (
    <section
      id="daily-diagnostics"
      data-testid="daily-diagnostics"
      className="min-w-0 border-b border-[var(--app-divider)] pb-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2">
        <h2 className="app-type-body font-semibold">
          {zh ? '每日运行诊断' : 'Daily diagnostics'}
        </h2>
        <div className="flex items-center gap-3">
          <span className="app-muted text-xs">
            {zh ? '北京时间' : 'Shanghai'} · {localTime(query.data?.as_of)}
          </span>
          <button
            type="button"
            className="app-button-secondary flex items-center gap-1 rounded-[var(--app-radius-control)] px-2 py-1 text-xs"
            disabled={query.isFetching}
            onClick={() => void query.refetch()}
          >
            <RefreshCw size={13} />
            {zh ? '刷新状态' : 'Refresh'}
          </button>
        </div>
      </div>
      {query.isLoading ? (
        <p role="status">
          {zh ? '正在读取运行记录…' : 'Loading daily records…'}
        </p>
      ) : query.isError || !query.data ? (
        <p role="alert">
          {zh
            ? '诊断数据读取失败，请重试。'
            : 'Diagnostics unavailable. Retry the request.'}
        </p>
      ) : (
        <div className="divide-y divide-[var(--app-divider)]">
          {diagnosticsRows(query.data, locale).map((row) => (
            <details key={row.title} className="group">
              <summary className="grid cursor-pointer list-none grid-cols-[auto_1fr_auto] items-center gap-x-2 gap-y-1 py-2 sm:grid-cols-[auto_minmax(9rem,1fr)_minmax(0,3fr)_auto]">
                <ChevronRight
                  size={14}
                  className="text-[var(--app-text-tertiary)] group-open:rotate-90"
                />
                <span className="app-type-compact font-medium">
                  {row.title}
                </span>
                <span className="app-muted col-span-2 col-start-2 row-start-2 text-xs tabular-nums [overflow-wrap:anywhere] sm:col-span-1 sm:col-start-3 sm:row-start-1">
                  {row.summary}
                </span>
                <StatusBadge tone={tone(row.state.status)}>
                  {status(row.state.status, locale)}
                </StatusBadge>
              </summary>
              <div className="space-y-1 pb-3 pl-6 text-xs text-[var(--app-text-secondary)] [overflow-wrap:anywhere]">
                {row.state.reason ? (
                  <p>{reasonLabel(row.state.reason, locale)}</p>
                ) : null}
                {row.details?.map((line) =>
                  line ? <p key={line}>{line}</p> : null,
                )}
                {row.state.as_of ? (
                  <p>
                    {zh ? '记录时间' : 'Observed'} ·{' '}
                    {localTime(row.state.as_of)}
                  </p>
                ) : null}
                {row.state.last_success_at ? (
                  <p>
                    {zh ? '最近成功' : 'Last success'} ·{' '}
                    {localTime(row.state.last_success_at)}
                  </p>
                ) : null}
                {row.state.next_at ? (
                  <p>
                    {zh ? '下次调度或重置' : 'Next retry or reset'} ·{' '}
                    {localTime(row.state.next_at)}
                  </p>
                ) : null}
                <p>
                  {row.action ??
                    (tone(row.state.status) === 'success' ||
                    tone(row.state.status) === 'neutral'
                      ? zh
                        ? '无需手动操作'
                        : 'No manual step'
                      : zh
                        ? '请核查该项证据'
                        : 'Review the underlying evidence')}
                </p>
              </div>
            </details>
          ))}
        </div>
      )}
    </section>
  );
}
