import type { Locale } from '../../../shared/preferences/context';

import type { BuyScreening } from '../ticket-review-contract';
export type { BuyScreening } from '../ticket-review-contract';

export function screeningSummary(
  screen: BuyScreening | null | undefined,
  locale: Locale,
) {
  const zh = locale === 'zh';
  if (!screen) return null;
  switch (screen.status) {
    case 'incomplete':
    case 'partial': {
      const missing = screen.gaps.length === 1 && screen.gaps[0].unresolved;
      const scope =
        screen.strategy_count > 1
          ? zh
            ? `${screen.gaps.length}/${screen.strategy_count} 个策略`
            : `${screen.gaps.length}/${screen.strategy_count} strategies`
          : null;
      const count = missing
        ? zh
          ? `${missing} 只股票数据待核实`
          : `Data unverified for ${missing} stock${missing === 1 ? '' : 's'}`
        : null;
      return [
        zh ? '买入筛选未完成' : 'Buy screening incomplete',
        scope,
        count,
        screen.market_date,
      ]
        .filter(Boolean)
        .join(' · ');
    }
    case 'account_blocked':
      return zh
        ? '有买入信号，账户条件未通过'
        : 'Buy signals blocked by account checks';
    case 'no_signal':
      return zh ? '筛选完成，无买入信号' : 'Screening complete, no buy signals';
    case 'selected':
      return zh
        ? '筛选完成，有买入候选'
        : 'Screening complete, buy candidates selected';
    default:
      return null;
  }
}

export function screeningIncomplete(screen?: BuyScreening | null) {
  return screen?.status === 'incomplete' || screen?.status === 'partial';
}

export function BuyScreeningNotice({
  detailed = false,
  screen,
  locale,
}: {
  screen?: BuyScreening | null;
  detailed?: boolean;
  locale: Locale;
}) {
  if (detailed) return <BuyScreeningDetails screen={screen} locale={locale} />;
  if (!screeningIncomplete(screen) && screen?.status !== 'account_blocked')
    return null;
  return (
    <p
      className="mt-1 text-xs leading-5 text-[var(--app-warning-text)] [overflow-wrap:anywhere]"
      role="status"
    >
      {screeningSummary(screen, locale)}
    </p>
  );
}

function BuyScreeningDetails({
  screen,
  locale,
}: {
  screen?: BuyScreening | null;
  locale: Locale;
}) {
  return (
    <div className="mt-1 text-xs leading-5 text-[var(--app-text-secondary)]">
      <p className="break-words">
        {screeningSummary(screen, locale) ??
          (locale === 'zh' ? '买入筛选状态未核实' : 'Buy screening unverified')}
      </p>
      {screen?.gaps.map((gap) => (
        <p key={gap.strategy_id} className="[overflow-wrap:anywhere]">
          {locale === 'zh' ? '受影响策略' : 'Affected strategy'} ·{' '}
          {gap.strategy_id}
          {gap.unresolved != null
            ? locale === 'zh'
              ? ` · ${gap.unresolved} 只待核实`
              : ` · ${gap.unresolved} unverified`
            : ''}
        </p>
      ))}
    </div>
  );
}
