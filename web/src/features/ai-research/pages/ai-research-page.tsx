import { createLazyRoute, useRouterState } from '@tanstack/react-router';

import { AiResearchPage } from '../components/ai-research-page';

export const Route = createLazyRoute('/ai-research')({
  component: function ResearchRoute() {
    const draft = useRouterState({
      select: (state) => state.location.state.ticketResearchDraft,
    });
    return <AiResearchPage draft={draft} />;
  },
});
