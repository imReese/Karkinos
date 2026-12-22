import { useQuery } from '@tanstack/react-query';
import { apiClient } from './client';
import { visiblePersistedProjectionRefetchInterval } from './query-policy';

export interface SystemReadiness {
  as_of?: string;
  valuation_snapshot_id: string | null;
  market_session?: {
    status?: string;
    market_date?: string;
    is_open?: boolean;
    latest_completed_trade_date?: string;
  };
  subsystems: {
    valuation_read: {
      status: string;
      as_of: string | null;
      latest_attempt: { status: string; updated_at?: string } | null;
      blockers: string[];
    };
  };
}

export function useSystemReadinessQuery(enabled: boolean, staleTime = 10_000) {
  return useQuery({
    queryKey: ['system-readiness'],
    queryFn: () => apiClient<SystemReadiness>('/api/health/readiness'),
    enabled,
    staleTime,
    refetchOnWindowFocus: true,
    refetchInterval: visiblePersistedProjectionRefetchInterval,
  });
}
