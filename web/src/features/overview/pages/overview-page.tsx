import { createLazyRoute } from '@tanstack/react-router';

import { WorkspaceHeader } from '../../../shared/ui/workbench';
import { DailyDiagnosticsButton } from '../components/daily-diagnostics';
import { OverviewWorkspace } from '../components/overview-workspace';
import { useOverviewPageController } from '../model/use-overview-page-controller';

export function OverviewPage() {
  const controller = useOverviewPageController();
  return (
    <section
      className="app-workbench-route overview-terminal-route"
      data-testid="overview-page"
      data-workbench-route="overview"
      data-workbench-width="wide"
    >
      <WorkspaceHeader
        title={controller.copy.overview.title}
        className="flex-row items-center justify-between gap-2"
        actions={<DailyDiagnosticsButton />}
      />
      <OverviewWorkspace controller={controller} />
    </section>
  );
}

export const Route = createLazyRoute('/overview')({ component: OverviewPage });
