import { Search } from 'lucide-react';
import { useState } from 'react';

import { usePreferences } from '../../../shared/preferences/context';
import { EvidenceDrawer } from '../../../shared/ui/workbench';

type Instrument = { symbol: string };
const pageSize = 48;

export function instrumentSummary(
  assets: Instrument[] | null | undefined,
  zh: boolean,
) {
  if (!assets?.length) return '';
  if (assets.length <= 3) return assets.map((asset) => asset.symbol).join(', ');
  const count = assets.length.toLocaleString(zh ? 'zh-CN' : 'en-US');
  return zh ? `${count} 个标的` : `${count} instruments`;
}

export function BacktestInstruments({
  assets,
  fallback,
}: {
  assets?: Instrument[] | null;
  fallback: string;
}) {
  const zh = usePreferences().locale === 'zh';
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const summary = instrumentSummary(assets, zh);
  if (!assets || assets.length <= 3)
    return <span className="font-mono">{summary || fallback}</span>;

  const search = query.trim().toUpperCase();
  const matches = search
    ? assets.filter((asset) => asset.symbol.toUpperCase().includes(search))
    : assets;
  const start = page * pageSize;
  const end = Math.min(start + pageSize, matches.length);
  const searchLabel = zh ? '搜索标的代码' : 'Search by symbol';

  return (
    <>
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 font-medium text-[var(--app-accent)] hover:underline"
      >
        <Search aria-hidden="true" className="size-3.5" />
        {summary}
      </button>
      <EvidenceDrawer
        open={open}
        onClose={() => setOpen(false)}
        title={zh ? '回测标的' : 'Backtest instruments'}
        description={summary}
        closeLabel={zh ? '关闭' : 'Close'}
        footer={
          <div className="flex items-center justify-between gap-2 text-xs">
            <button
              type="button"
              className="app-button-secondary min-h-11 px-3 disabled:opacity-50"
              disabled={!page}
              onClick={() => setPage(page - 1)}
            >
              {zh ? '上一页' : 'Previous'}
            </button>
            <span role="status" className="tabular-nums">
              {matches.length ? `${start + 1}–${end} / ${matches.length}` : 0}
            </span>
            <button
              type="button"
              className="app-button-secondary min-h-11 px-3 disabled:opacity-50"
              disabled={end >= matches.length}
              onClick={() => setPage(page + 1)}
            >
              {zh ? '下一页' : 'Next'}
            </button>
          </div>
        }
      >
        <div className="sticky top-0 bg-[var(--app-surface-overlay)] pb-3">
          <input
            type="search"
            aria-label={searchLabel}
            placeholder={searchLabel}
            className="app-field min-h-11 w-full px-3 text-sm"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setPage(0);
            }}
          />
        </div>
        {matches.length ? (
          <ul className="grid grid-cols-3 gap-x-2 font-mono text-sm tabular-nums sm:grid-cols-4">
            {matches.slice(start, end).map((asset, index) => (
              <li
                key={start + index}
                className="border-b border-[var(--app-divider)] py-2 [overflow-wrap:anywhere]"
              >
                {asset.symbol}
              </li>
            ))}
          </ul>
        ) : (
          <p className="app-muted py-4 text-sm">
            {zh ? '没有匹配的标的' : 'No matching instruments'}
          </p>
        )}
      </EvidenceDrawer>
    </>
  );
}
