import { formatTimestamp } from '../../../shared/format';
import { formatPublicCode } from '../../../shared/public-labels';
import {
  screeningSummary,
  screeningIncomplete,
} from '../overview-feature-boundary';

import type {
  DiagnosticItem,
  DailyDiagnostics,
  Locale,
} from './daily-diagnostic-types';

const statusCopy: Record<string, [string, string]> = {
  ready: ['就绪', 'Ready'],
  signals: ['预演有信号', 'Signals'],
  screening_incomplete: ['买入待核实', 'Buys unverified'],
  access_denied: ['访问受限', 'Access denied'],
  login_rejected: ['登录失败', 'Login rejected'],
  received: ['已获取', 'Received'],
  unavailable: ['待核实', 'Unavailable'],
  awaiting_status: ['待发布', 'Awaiting publication'],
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

export function localTime(value?: string | null) {
  if (!value) return '—';
  if (!/(Z|[+-]\d\d:\d\d)$/.test(value))
    return value.slice(0, 16).replace('T', ' ');
  const at = new Date(value);
  if (!Number.isFinite(at.getTime())) return '—';
  return formatTimestamp(value);
}

export function status(value: string | undefined, locale: Locale) {
  const key = value ?? 'unavailable';
  return (
    statusCopy[key]?.[locale === 'zh' ? 0 : 1] ??
    (locale === 'zh' ? '待核实' : 'Unknown')
  );
}

export function tone(value?: string) {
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

export function reasonLabel(code: string, locale: Locale) {
  const key = code.replace(/^promoted_strategy_universe_scan:/, '');
  return (
    reasons[key]?.[locale === 'zh' ? 0 : 1] ?? formatPublicCode(key, locale)
  );
}

export function diagnosticsRows(
  data: DailyDiagnostics,
  locale: Locale,
): Array<{ title: string; rows: DiagnosticItem[] }> {
  const zh = locale === 'zh';
  const {
    runtime,
    account,
    rehearsal,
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
          state:
            screeningIncomplete(decision.buy_screening) &&
            decision.status === 'formal_candidate'
              ? { ...decision, status: 'screening_incomplete' }
              : decision,
          summary: decision.reason
            ? reasonLabel(decision.reason, locale)
            : decision.candidates != null
              ? (zh ? '正式候选 ' : 'Candidates ') + decision.candidates
              : '—',
          details: [
            screeningSummary(decision.buy_screening, locale),
            decision.supplement && decision.supplement !== 'not_due'
              ? (zh ? '补充预览 · ' : 'Morning preview · ') +
                formatPublicCode(decision.supplement, locale)
              : null,
          ],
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
                state:
                  screeningIncomplete(rehearsal.buy_screening) &&
                  rehearsal.status !== 'blocked'
                    ? { ...rehearsal, status: 'screening_incomplete' }
                    : rehearsal,
                summary: rehearsal.blockers?.length
                  ? reasonLabel(rehearsal.blockers[0], locale)
                  : rehearsal.decision_date
                    ? [
                        rehearsal.decision_date,
                        screeningIncomplete(rehearsal.buy_screening)
                          ? zh
                            ? '买入筛选未完成'
                            : 'Buy screening incomplete'
                          : (zh ? '买入 ' : 'Buy ') +
                            (rehearsal.buy_count ?? '—'),
                        (zh ? '卖出 ' : 'Sell ') +
                          (rehearsal.sell_count ?? '—'),
                      ].join(' · ')
                    : '—',
                details: [
                  screeningSummary(rehearsal.buy_screening, locale),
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
    marketDiagnostics(data, locale),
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
              v.revision?.replace(/^([a-f0-9]{8})[a-f0-9]{32}/, '$1'),
              v.reason === 'worker_instance_or_revision_mismatch'
                ? zh
                  ? '启动实例或版本不匹配'
                  : 'Instance or revision mismatch'
                : null,
            ]
              .filter(Boolean)
              .join(' · '),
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

function suspensionRows(
  history: DailyDiagnostics['history'],
  locale: Locale,
): DiagnosticItem[] {
  const session = history.session_status;
  if (!session?.primary) return [];
  const zh = locale === 'zh';
  const primary =
    session.primary === 'pending' ? 'awaiting_status' : session.primary;
  const recovery = session.last_recovery;
  const verification = session.verification ?? 'unavailable';
  const missing = session.market_unresolved_count ?? session.unresolved_count;
  const examples =
    session.market_unresolved_symbols ?? session.unresolved_symbols;
  return [
    {
      title: zh ? '停复牌核验' : 'Suspension checks',
      state: { status: verification, as_of: history.as_of },
      summary: [
        history.trade_date,
        missing != null
          ? zh
            ? `待核实 ${missing} 只`
            : `${missing} unverified`
          : zh
            ? '尚无缺口统计'
            : 'Coverage not measured',
        recovery
          ? (zh ? '最近补证 ' : 'Last recovery · ') +
            recovery.resolved +
            (zh ? ' 只' : '')
          : null,
      ]
        .filter(Boolean)
        .join(' · '),
      details: [
        session.market_unresolved_count != null &&
        session.unresolved_count != null
          ? zh
            ? `买入筛选范围内待核实 ${session.unresolved_count} 只`
            : `${session.unresolved_count} unverified in the buy universe`
          : null,
        examples?.length
          ? (zh ? '待核实样例 · ' : 'Examples · ') + examples.join(' · ')
          : null,
        session.eastmoney?.status === 'conflict'
          ? (zh
              ? '东方财富与交易所记录冲突 · '
              : 'Exchange / Eastmoney conflict · ') +
            session.eastmoney.conflicts?.join(' · ')
          : session.eastmoney?.status === 'checked'
            ? zh
              ? `两源均有记录 ${session.eastmoney.overlap_count} 只，整日停牌一致 ${session.eastmoney.confirmed_count} 只（交易所与东方财富）`
              : `Exchange and Eastmoney · ${session.eastmoney.overlap_count} overlapping notices, ${session.eastmoney.confirmed_count} matching full-day halts`
            : session.eastmoney?.status
              ? zh
                ? '东方财富对照不可用'
                : 'Eastmoney comparison unavailable'
              : null,
        session.eastmoney?.closing_confirmed_count != null
          ? zh
            ? `腾讯和新浪收盘记录共同确认连续停牌 ${session.eastmoney.closing_confirmed_count} 只`
            : `Tencent and Sina confirmed ${session.eastmoney.closing_confirmed_count} continuing suspensions at close`
          : null,

        recovery?.as_of
          ? (zh ? '最近补证记录 · ' : 'Last recovery record · ') +
            localTime(recovery.as_of)
          : null,
        session.exchange_failures?.length
          ? zh
            ? '交易所查询未完成'
            : 'Exchange lookups incomplete'
          : null,
      ],
      action:
        verification === 'ready'
          ? null
          : session.unresolved_count === 0 && session.market_unresolved_count
            ? zh
              ? '待核实股票均在买入筛选范围外。'
              : 'Pending stocks are outside the buy universe.'
            : zh
              ? '查看买入筛选结果。未核实的缺口可能影响排名。'
              : 'Check buy screening. Missing evidence can affect ranks.',
    },
    {
      title: zh ? '停复牌主源' : 'Primary suspension feed',
      state: {
        status: primary === 'received' ? 'ready' : primary,
        as_of: history.as_of,
      },
      summary: 'BaoStock · ' + status(primary, locale),
      details: [
        session.code
          ? (zh ? '来源代码 ' : 'Provider code ') + session.code
          : null,
        session.retry_at
          ? (zh ? '主源最早重试 · ' : 'Primary eligible after · ') +
            localTime(session.retry_at)
          : null,
      ],
      action:
        verification === 'ready' && primary !== 'received'
          ? zh
            ? '本交易日的停复牌已核验，主源状态单独跟踪。'
            : 'This session is verified. The primary feed is tracked separately.'
          : null,
    },
  ];
}

function marketDiagnostics(
  {
    daily_bars: bars,
    history,
    budget,
    receipt_inventory,
    research_inventory,
  }: DailyDiagnostics,
  locale: Locale,
): { title: string; rows: DiagnosticItem[] } {
  const zh = locale === 'zh';
  const quotas = Object.entries(budget.groups ?? {});
  const exhausted = quotas.filter(([, group]) => group.remaining === 0);
  const operations = Object.entries(budget.sdk?.endpoints ?? {});
  const cooled = operations.filter(
    ([, item]) => item.retry_at || item.background_retry_at,
  );
  return {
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
      ...suspensionRows(history, locale),
      {
        title: zh ? '全市场研究历史' : 'Full-market research history',
        state: history,
        summary:
          history.latest_uncovered != null && history.uncovered != null
            ? zh
              ? `最近交易日缺口 ${history.latest_uncovered} 个，历史遗留 ${history.uncovered - history.latest_uncovered} 个`
              : `Latest session gaps · ${history.latest_uncovered} · Earlier sessions · ${history.uncovered - history.latest_uncovered}`
            : history.uncovered != null
              ? (zh ? '上次统计缺口 ' : 'Last measured gap ') +
                history.uncovered.toLocaleString() +
                (zh ? ' 个证券交易日' : ' symbol sessions')
              : '—',
        details: [
          history.latest_uncovered != null && history.uncovered != null
            ? (zh ? '累计缺口 ' : 'Total gap ') +
              history.uncovered.toLocaleString() +
              (zh ? ' 个证券交易日' : ' symbol sessions')
            : null,
          history.coverage_start && history.trade_date
            ? (zh ? '缺口统计区间 · ' : 'Coverage window · ') +
              history.coverage_start +
              ' – ' +
              history.trade_date
            : history.trade_date,
          history.measured_at
            ? (zh ? '覆盖统计时间 · ' : 'Coverage measured · ') +
              localTime(history.measured_at)
            : null,
          history.missing_exchanges?.length
            ? (zh ? '交易所日线整批缺失 · ' : 'No daily bars for exchange · ') +
              history.missing_exchanges.join(' · ')
            : null,
          history.missing_bars != null &&
          history.unverified != null &&
          history.conflicts != null
            ? zh
              ? `有交易记录但缺日线 ${history.missing_bars} · 状态待核实 ${history.unverified} · 冲突 ${history.conflicts}`
              : `Missing bars with trading evidence · ${history.missing_bars} · Unverified status · ${history.unverified} · Conflicts · ${history.conflicts}`
            : null,
          ...Object.entries(history.exchanges ?? {}).map(
            ([exchange, n]) => exchange + ' · ' + n.toLocaleString(),
          ),
          history.recovery?.attempted != null
            ? (zh ? '历史补数 · 检查 ' : 'Historical retry · checked ') +
              history.recovery.attempted +
              (zh ? ' 日，补入 ' : ' sessions, added ') +
              (history.recovery.recovered_rows ?? 0) +
              (zh ? ' 行' : ' rows')
            : null,
          history.recovery?.awaiting_status_days
            ? zh
              ? `${history.recovery.awaiting_status_days} 个交易日已复查，等待新证据`
              : `${history.recovery.awaiting_status_days} sessions rechecked, awaiting new evidence`
            : null,
          history.recovery?.retry_at && history.status === 'blocked'
            ? (zh ? '下次允许补数 · ' : 'Next retry allowed · ') +
              localTime(history.recovery.retry_at)
            : null,
          history.halted != null
            ? (zh ? '已核实停牌 ' : 'Verified halts ') + history.halted
            : null,
          history.archived_halts != null
            ? (zh
                ? '其中归档核实停牌 '
                : 'Of which verified from archives · ') +
              history.archived_halts.toLocaleString()
            : null,
          history.exchange_halts
            ? (zh
                ? '其中交易所补证停牌 '
                : 'Of which verified by historical exchange notices · ') +
              history.exchange_halts.toLocaleString()
            : null,
          history.no_transactions
            ? zh
              ? `北交所无成交 ${history.no_transactions} 个证券交易日，单独统计`
              : `BSE sessions with no transactions · ${history.no_transactions} (counted separately)`
            : null,
          ...(receipt_inventory?.ranges ?? []).map((r) =>
            [
              zh ? '主库日线' : 'Daily batches',
              r.provider_name,
              r.first_day + ' – ' + r.last_day,
              r.sessions + (zh ? ' 个交易日' : ' sessions'),
              (zh ? '每日 ' : 'Daily ') +
                r.min_rows.toLocaleString() +
                '–' +
                r.max_rows.toLocaleString() +
                (zh ? ' 条' : ' rows'),
            ].join(' · '),
          ),
          ...(research_inventory?.ranges ?? []).map((r) =>
            [
              zh ? '研究目录' : 'Research catalog',
              r.first_day + ' – ' + r.last_day,
              r.instruments.toLocaleString() +
                (zh ? ' 个标的' : ' instruments'),
            ].join(' · '),
          ),
          receipt_inventory?.status === 'unavailable'
            ? zh
              ? '主库日线范围暂不可读'
              : 'Daily ranges unavailable'
            : null,
          research_inventory?.status === 'unavailable'
            ? zh
              ? '研究目录暂不可读'
              : 'Research catalog unavailable'
            : null,
          receipt_inventory || research_inventory
            ? zh
              ? '研究目录按结束年份列出标的数最多的单个数据集。批次和目录仅说明已收录范围，不保证逐日覆盖或当时可用。'
              : 'The catalog shows the largest basket per ending year. Index entries do not prove daily coverage or historical availability.'
            : null,
        ],
        action:
          history.status === 'ready'
            ? null
            : history.missing_exchanges?.length
              ? zh
                ? '请检查缺失交易所的数据源覆盖范围。'
                : 'Check provider coverage for the missing exchange.'
              : zh
                ? '按交易所核对历史缺口。今日筛选结果请查看“今日正式决策”。'
                : 'Check historical gaps by exchange. See Daily decision for today’s screening result.',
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
  };
}
