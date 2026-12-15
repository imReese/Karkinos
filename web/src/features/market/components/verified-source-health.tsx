import { useVerifiedSourceHealthQuery } from '../api';
import { usePreferences } from '../../../shared/preferences/context';

export function VerifiedSourceHealth({ active }: { active: boolean }) {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const { data, isLoading, isError } = useVerifiedSourceHealthQuery(active);
  const outcomes = data?.outcome_counts;
  const counts =
    data && outcomes
      ? [
          [zh ? '双源一致' : 'Matched', outcomes.matched],
          [
            zh ? '其中切换后成功' : 'Recovered by fallback',
            data.matched_after_failover_count,
          ],
          [zh ? '等待重试' : 'Deferred', data.deferred_count],
          [
            zh ? '来源不可用' : 'Unavailable',
            outcomes.unavailable - data.deferred_count,
          ],
          [zh ? '数据冲突' : 'Conflicts', outcomes.conflict],
          [zh ? '质量阻断' : 'Quality blocked', outcomes.quality_blocked],
        ]
      : [];
  const otherCounts = outcomes
    ? [
        [zh ? '缺少行情' : 'Missing bars', outcomes.missing_data],
        [zh ? '仅单源' : 'Single source', outcomes.single_source],
        [
          zh ? '单源受阻' : 'Single source blocked',
          outcomes.single_source_blocked,
        ],
        [
          zh ? '不支持单源' : 'Single source unsupported',
          outcomes.single_source_unsupported,
        ],
      ].filter(([, count]) => !!count)
    : [];
  return (
    <section
      className="min-w-0 border-t border-[var(--app-divider)] pt-4 lg:col-span-2"
      data-testid="verified-source-health"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">
          {zh ? '双源核验结果' : 'Cross-source checks'}
        </h2>
        {data && (
          <span className="app-muted text-xs">
            {zh ? '近期核验次数' : 'Recent attempts'} · {data.sample_count}
          </span>
        )}
      </div>
      {isError ? (
        <p className="app-muted text-xs">
          {zh ? '核验记录暂不可读' : 'Check history unavailable'}
        </p>
      ) : isLoading || !data?.sample_count ? (
        <p className="app-muted text-xs">
          {isLoading
            ? zh
              ? '读取中…'
              : 'Loading…'
            : zh
              ? '暂无核验记录'
              : 'No recorded checks'}
        </p>
      ) : (
        <>
          <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
            {counts.map(([label, value]) => (
              <div
                key={label}
                className="border-l-2 border-[var(--app-divider)] pl-3"
              >
                <div className="app-muted text-xs">{label}</div>
                <div className="text-lg font-semibold tabular-nums">
                  {value}
                </div>
              </div>
            ))}
          </div>
          {otherCounts.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
              {otherCounts.map(([label, count]) => (
                <span key={label}>
                  {label} · {count}
                </span>
              ))}
            </div>
          )}
          <p className="app-muted mt-3 text-xs">
            {zh
              ? '按每次核验的最终结果统计。切换后成功已计入双源一致，重试可能重复覆盖同一批标的。'
              : 'Counts are per attempt. Recovered checks are included in matches. Retries can cover the same instruments.'}
          </p>
          {data.unavailable_provider_counts.length > 0 && (
            <details className="mt-2 text-xs">
              <summary className="cursor-pointer">
                {zh
                  ? '查看涉及不可用来源的次数（含限流）'
                  : 'Source unavailability, including limits'}
              </summary>
              <div className="mt-2 flex flex-wrap gap-4">
                {data.unavailable_provider_counts.map((row) => (
                  <span key={row.provider}>
                    {row.provider} · {row.count}
                  </span>
                ))}
              </div>
            </details>
          )}
        </>
      )}
    </section>
  );
}
