import { useQuery } from '@tanstack/react-query';
import { Activity, ChevronRight, RefreshCw } from 'lucide-react';
import { useState } from 'react';

import { apiClient } from '../../../shared/api/client';
import { usePreferences } from '../../../shared/preferences/context';
import { EvidenceDrawer } from '../../../shared/ui/workbench';

import {
  diagnosticsRows,
  localTime,
  reasonLabel,
  status,
  tone,
} from './daily-diagnostic-rows';
import type {
  DiagnosticItem,
  DailyDiagnostics,
  Locale,
} from './daily-diagnostic-types';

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
