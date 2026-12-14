import { createLazyRoute } from '@tanstack/react-router';
import { Activity, ChevronDown } from 'lucide-react';
import { useState } from 'react';

import { usePreferences } from '../../../shared/preferences/context';
import { WorkspaceHeader } from '../../../shared/ui/workbench';
import { DailyDiagnosticsPanel } from '../components/daily-diagnostics';
import { OverviewLoadingWorkspace } from '../components/overview-loading-workspace';
import { OverviewResolvedWorkspace } from '../components/overview-resolved-workspace';
import { OverviewStatusCard } from '../components/overview-status-card';
import { useOverviewPageController } from '../model/use-overview-page-controller';

export function OverviewPage() {
  const controller = useOverviewPageController();
  const { locale } = usePreferences();
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const { copy, account } = controller;
  return (
    <section
      className="app-workbench-route overview-terminal-route min-w-0 pb-8"
      data-testid="overview-page"
      data-workbench-route="overview"
      data-workbench-width="wide"
    >
      <WorkspaceHeader
        title={copy.overview.title}
        actions={
          <button
            type="button"
            aria-controls="daily-diagnostics"
            aria-expanded={diagnosticsOpen}
            onClick={() => setDiagnosticsOpen((open) => !open)}
            className="app-button-secondary inline-flex items-center gap-2 rounded-[var(--app-radius-control)] px-3 py-1.5 text-sm"
          >
            <Activity size={15} />
            {locale === 'zh' ? '每日运行诊断' : 'Daily diagnostics'}
            <ChevronDown
              size={14}
              className={diagnosticsOpen ? 'rotate-180' : ''}
            />
          </button>
        }
      />
      {diagnosticsOpen ? <DailyDiagnosticsPanel /> : null}
      {account.data ? (
        <OverviewResolvedWorkspace
          controller={controller}
          state={account.data}
        />
      ) : account.isLoading ? (
        <OverviewLoadingWorkspace copy={copy} />
      ) : (
        <OverviewStatusCard
          tone="danger"
          title={copy.states.error}
          detail={copy.overview.error}
          actionLabel={copy.states.retry}
          onAction={() => void account.refetch()}
        />
      )}
    </section>
  );
}

export const Route = createLazyRoute('/overview')({ component: OverviewPage });
