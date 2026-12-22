import { useEffect, useRef, useState } from 'react';

import { useSystemReadinessQuery } from '../../shared/api/system-readiness';
import type { Locale } from '../../shared/preferences/context';
import type { AppCopy } from '../copy';
import {
  useAccountOverviewQuery,
  useAccountStateQuery,
  useMarketDataHealthQuery,
  useRefreshMarketQuotesMutation,
} from './app-shell-feature-boundary';
import {
  deriveToolbarStatusModel,
  SESSION_FRESHNESS_MS,
  sidebarSession,
  type ToolbarPopoverKey,
} from './app-shell-status-model';

const STATUS_RAIL_MEDIA_QUERY = '(min-width: 1360px)';

export function useToolbarStatusController(
  copy: AppCopy,
  locale: Locale,
  enabled: boolean,
  sidebarVisible: boolean,
  onOverview: boolean,
) {
  const [statusRailVisible, setStatusRailVisible] = useState(() =>
    typeof window === 'undefined' || typeof window.matchMedia !== 'function'
      ? false
      : window.matchMedia(STATUS_RAIL_MEDIA_QUERY).matches,
  );
  const [openStatusPanel, setOpenStatusPanel] =
    useState<ToolbarPopoverKey>(null);
  const statusQueriesEnabled =
    enabled && (statusRailVisible || openStatusPanel !== null);
  const readiness = useSystemReadinessQuery(
    enabled && sidebarVisible,
    SESSION_FRESHNESS_MS,
  );
  const account = useAccountStateQuery({
    enabled: onOverview && statusQueriesEnabled,
    includePlan: true,
  });
  const overview = useAccountOverviewQuery(!onOverview && statusQueriesEnabled);
  const accountOverview = onOverview
    ? {
        data: account.data?.summary,
        isError: account.isError,
        isLoading: account.isLoading,
      }
    : overview;
  const marketHealth = useMarketDataHealthQuery(statusQueriesEnabled);
  const refreshQuotesMutation = useRefreshMarketQuotesMutation();
  const isRefreshingQuotes = refreshQuotesMutation.isPending;
  const statusRailRef = useRef<HTMLDivElement | null>(null);

  const refreshQuotes = async () => {
    await refreshQuotesMutation.mutateAsync({ force: true });
  };

  const toggleStatusPanel = (panel: Exclude<ToolbarPopoverKey, null>) => {
    setOpenStatusPanel((current) => (current === panel ? null : panel));
  };

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') {
      return;
    }
    const mediaQuery = window.matchMedia(STATUS_RAIL_MEDIA_QUERY);
    const handleChange = (event: MediaQueryListEvent) => {
      setStatusRailVisible(event.matches);
    };
    setStatusRailVisible(mediaQuery.matches);
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, []);

  useEffect(() => {
    if (!openStatusPanel) {
      return;
    }

    const handlePointerDown = (event: MouseEvent) => {
      if (!statusRailRef.current?.contains(event.target as Node)) {
        setOpenStatusPanel(null);
      }
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenStatusPanel(null);
      }
    };

    window.addEventListener('mousedown', handlePointerDown);
    window.addEventListener('keydown', handleEscape);
    return () => {
      window.removeEventListener('mousedown', handlePointerDown);
      window.removeEventListener('keydown', handleEscape);
    };
  }, [openStatusPanel]);

  return {
    session:
      readiness.isError || readiness.isStale
        ? null
        : sidebarSession(readiness.data),
    ...deriveToolbarStatusModel({
      accountOverview,
      copy,
      isRefreshingQuotes,
      locale,
      marketHealth,
    }),
    isRefreshingQuotes,
    openStatusPanel,
    refreshQuotes,
    statusRailRef,
    statusRailVisible,
    toggleStatusPanel,
  };
}
