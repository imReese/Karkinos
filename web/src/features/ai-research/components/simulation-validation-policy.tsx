import {
  useForwardWindow,
  type SimulationValidationPolicy,
} from '../shadow-research-api';
import { Field } from './shadow-research-view';

const AUTHORIZE =
  'authorize_bounded_independent_research_simulation_without_account_publication_trade_or_capital_authority';

export function SimulationValidationSettings({
  value,
  defaults,
  locale,
  onChange,
}: {
  value: SimulationValidationPolicy | undefined;
  defaults: SimulationValidationPolicy | undefined;
  locale: string;
  onChange: (value: SimulationValidationPolicy) => void;
}) {
  const zh = locale === 'zh';
  const draft = value ?? defaults;
  const profile = draft?.statistical_policy;
  const required = Math.max(
    profile?.minimum_observations ?? 60,
    (profile?.block_length ?? 1) * (profile?.minimum_effective_blocks ?? 1),
  );
  const window = useForwardWindow(
    value?.enabled ? (profile?.decision_checkpoint ?? '') : '',
    required,
  );
  if (!draft) return null;
  const update = (patch: Partial<SimulationValidationPolicy>) =>
    onChange({ ...draft, ...patch });

  return (
    <div className="mt-4 border-t border-[var(--app-divider)] pt-4">
      <label className="flex min-h-11 w-fit items-center gap-2 text-sm font-semibold text-[var(--app-text)]">
        <input
          type="checkbox"
          checked={value?.enabled ?? false}
          onChange={(event) =>
            update({ enabled: event.target.checked, authorization: AUTHORIZE })
          }
        />
        {zh
          ? '自动启动独立前向验证'
          : 'Start independent forward validation automatically'}
      </label>
      <p className="text-xs leading-5 text-[var(--app-muted)]">
        {zh
          ? '使用完整声明市场数据，在独立模拟账户中验证冻结策略；账户发布授权单独设置。费用采用冻结的研究假设。'
          : 'Validate the frozen strategy on the declared market in an independent simulated book. Account publication has separate authorization. Costs use frozen research assumptions.'}
      </p>
      {value?.enabled ? (
        <>
          <div className="mt-3 grid gap-3 sm:grid-cols-3">
            <Field
              label={zh ? '模拟资金（元）' : 'Simulated capital (CNY)'}
              type="number"
              value={String(draft.initial_cash ?? '')}
              onChange={(initial_cash) => update({ initial_cash })}
            />
            <Field
              label={zh ? '最终验证检查日' : 'Final evaluation checkpoint'}
              type="date"
              value={draft.statistical_policy?.decision_checkpoint ?? ''}
              onChange={(decision_checkpoint) =>
                update({
                  statistical_policy: {
                    ...draft.statistical_policy,
                    decision_checkpoint,
                  },
                })
              }
            />
            <Field
              label={zh ? '验证授权有效至' : 'Validation authorization expires'}
              type="date"
              value={draft.expires_at?.slice(0, 10) ?? ''}
              onChange={(date) =>
                update({ expires_at: date ? `${date}T23:59:59+08:00` : '' })
              }
            />
          </div>
          {window.data && (
            <p className="mt-2 text-xs leading-5" role="status">
              {zh
                ? `从 ${window.data.start_date} 起，${window.data.calendar_verified ? '可核验' : '最多预计'} ${window.data.available_sessions} 个交易日，至少需 ${required} 日。`
                : `From ${window.data.start_date}, ${window.data.available_sessions} ${window.data.calendar_verified ? 'verified' : 'possible'} sessions, ${required} required. `}
              {!window.data.calendar_verified &&
                (zh
                  ? '部分年份按工作日估算，尚未扣除休市日。'
                  : 'Unknown years use weekdays before holidays. ')}
              {window.data.available_sessions < required && (
                <strong className="text-[var(--app-warning-text)]">
                  {zh
                    ? '验证期限不足，请调整检查日。'
                    : 'Insufficient time. Choose a later checkpoint.'}
                </strong>
              )}
              {window.data.earliest_verified_checkpoint &&
                (zh
                  ? `最早可用检查日 ${window.data.earliest_verified_checkpoint}。`
                  : `Earliest verified checkpoint ${window.data.earliest_verified_checkpoint}.`)}
            </p>
          )}
          {window.isError && (
            <p className="mt-2 text-xs">
              {zh
                ? '暂时无法核验日历，保存时将重新检查。'
                : 'Calendar unavailable. Saving will recheck.'}
            </p>
          )}
          {Boolean(profile?.comparator_bindings) && (
            <ParallelSimulationSettings value={draft} zh={zh} update={update} />
          )}
          <label className="mt-4 block text-sm">
            {zh ? '提前检查回撤' : 'Early drawdown monitoring'}
            <select
              className="app-field mt-1 block min-h-10 w-full max-w-sm px-2"
              value={draft.drawdown_after_sessions ?? ''}
              onChange={(event) =>
                update({
                  drawdown_after_sessions: event.target.value
                    ? Number(event.target.value)
                    : null,
                })
              }
            >
              <option value="">
                {zh ? '沿用原有检查时间' : 'Keep the original timing'}
              </option>
              {[5, 10, 20].map((n) => (
                <option key={n} value={n}>
                  {zh
                    ? `从第 ${n} 个有效结算日起`
                    : `From settled session ${n}`}
                </option>
              ))}
            </select>
          </label>
          <p className="app-muted mt-1 text-xs">
            {zh
              ? '回撤超过授权上限后暂停接收新目标，持仓继续结算。提前检查不会提前晋级。'
              : 'A drawdown breach stops new targets. Settlement continues. No early promotion.'}
          </p>
          <p className="mt-2 text-xs leading-5 text-[var(--app-muted)]">
            {zh
              ? `同一账本在第 5、10、20 个有效结算日提供复盘。至少积累 ${required} 个真实未来观测，在冻结的检查日评估净超额收益和风险。授权变更不会移动已冻结的检查点。`
              : `Review the same book at 5, 10 and 20 settled sessions. Collect at least ${required} actual future observations. Freeze the window after inputs are ready, then evaluate net excess return and risk at the checkpoint. Pausing retains existing records.`}
          </p>
        </>
      ) : null}
    </div>
  );
}

function ParallelSimulationSettings({
  value,
  zh,
  update,
}: {
  value: SimulationValidationPolicy;
  zh: boolean;
  update: (patch: Partial<SimulationValidationPolicy>) => void;
}) {
  const ids = value.parallel_candidate_result_ids ?? [];
  const count = value.max_concurrent_candidates ?? 1;
  const profile = value.statistical_policy!;
  const limit = value.max_final_tests ?? 1;
  const alpha = Number(profile.significance_level);
  const idIssue =
    ids.some((id) => !Number.isSafeInteger(id) || id < 1) ||
    new Set(ids).size !== count;
  const budgetIssue =
    !Number.isSafeInteger(limit) ||
    limit < count ||
    !(alpha > 0 && alpha * limit <= Number(value.total_error_budget) + 1e-12);
  function setCount(n: number) {
    update({
      max_concurrent_candidates: n,
      parallel_candidate_result_ids:
        n === 1 ? [] : Array.from({ length: n }, (_, i) => ids[i] ?? 0),
    });
  }
  return (
    <details className="mt-3 border-y border-[var(--app-divider)] py-2">
      <summary className="cursor-pointer text-sm font-semibold">
        {zh ? '同一验证期的候选' : 'Same-window candidates'} · {count}
      </summary>
      <p className="app-muted mt-2 text-xs leading-5">
        {zh
          ? '多个候选须逐一完成手动来源核验，在同一开盘前冻结。仅登记回测编号不会启动模拟。每个候选独立记账并占用一次检验，原有使用记录保留。'
          : 'Verify and freeze each manual source before the same opening. IDs alone do not start a simulation. Each book uses one test. Previous usage is retained.'}
      </p>
      <div className="mt-2 grid gap-3 sm:grid-cols-3">
        <label className="text-xs">
          {zh ? '候选数' : 'Candidates'}
          <select
            className="app-field mt-1 block min-h-10 w-full px-2"
            value={count}
            onChange={(e) => setCount(Number(e.target.value))}
          >
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        {count > 1 && (
          <>
            <Field
              type="number"
              label={zh ? '累计检验次数上限' : 'Total test limit'}
              value={String(value.max_final_tests ?? 1)}
              onChange={(raw) => update({ max_final_tests: Number(raw) })}
            />
            <Field
              type="text"
              label={zh ? '单次显著性水平' : 'Significance per test'}
              value={String(profile.significance_level ?? '')}
              onChange={(level) =>
                update({
                  statistical_policy: { ...profile, significance_level: level },
                })
              }
            />
            {ids.map((id, index) => (
              <Field
                key={index}
                type="number"
                label={
                  zh
                    ? `候选 ${index + 1} 的回测编号`
                    : `Backtest ID ${index + 1}`
                }
                value={id ? String(id) : ''}
                onChange={(raw) =>
                  update({
                    parallel_candidate_result_ids: ids.map((old, i) =>
                      i === index ? Number(raw) : old,
                    ),
                  })
                }
              />
            ))}
          </>
        )}
      </div>
      {count > 1 && (budgetIssue || idIssue) && (
        <p role="alert" className="mt-2 text-xs text-[var(--app-warning-text)]">
          {budgetIssue
            ? zh
              ? '请核对检验次数与误差预算，剩余次数必须足够覆盖所有候选。'
              : 'Check the nominal error budget and remaining tests for all candidates.'
            : zh
              ? '请为每个候选填写不同的有效回测编号。'
              : 'Use a different valid backtest ID for each candidate.'}
        </p>
      )}
      {count > 1 && (
        <p className="app-muted mt-2 text-xs">
          {zh
            ? `总误差预算 ${value.total_error_budget}。单次显著性水平乘以累计次数上限不得超出预算，已经消耗的额度不会退还。`
            : `Total error budget ${value.total_error_budget}. Per-test significance times the total test limit must fit the budget. Past tests remain charged.`}
        </p>
      )}
    </details>
  );
}
