import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiClient, postJson, putJson } from '../../shared/api/client';

const LIVE_STATUS_REFETCH_MS = 10_000;

function liveStatusRefetchInterval() {
  if (
    typeof document !== 'undefined' &&
    document.visibilityState !== 'visible'
  ) {
    return false;
  }
  return LIVE_STATUS_REFETCH_MS;
}

export type LiveStatusResponse = {
  running: boolean;
  initialized: boolean;
  activation_guarded: boolean;
  market_open: boolean;
};

export type SettingsResponse = {
  host: string;
  port: number;
  initial_cash: number;
  start_date: string;
  end_date: string;
  assets: Array<{
    symbol: string;
    asset_class: string;
    display_name?: string;
    [key: string]: unknown;
  }>;
  strategy: string;
  short_period: number;
  long_period: number;
  data_source: string;
  tushare_token_configured: boolean;
  notification: {
    type: string;
    configured: boolean;
  };
  live_poll_interval: number;
  account_commission_rate: number;
  account_min_commission: number;
};

export type DataSourceSettingsPayload = {
  data_source: string;
  live_poll_interval: number;
};

export type SettingsUpdatePayload = Pick<
  SettingsResponse,
  'account_commission_rate' | 'account_min_commission'
>;

export type BoardPermissionStatus = 'enabled' | 'disabled' | 'unknown';

export type BoardBuyPermissions = {
  status: 'current' | 'unavailable';
  resolved_for_date: string;
  evidence_fingerprint: string | null;
  boards: Record<'chinext' | 'star' | 'beijing', BoardPermissionStatus>;
  source: string | null;
  reviewed_at: string | null;
  expires_on: string | null;
};

export type DataSourceStatusResponse = {
  data_source: string;
  provider_name: string;
  provider_configured: boolean;
  provider_supports_funds: boolean | null;
  provider_requires_token: boolean;
  requires_restart: boolean;
  next_action: string | null;
  metadata_configured_count: number;
  has_persistent_cache?: boolean;
  latest_persistent_quote_timestamp?: string | null;
  persistent_cache_status?: string;
  available_providers: string[];
};

export type AssetMetadataStatusResponse = {
  configured_count: number;
  missing_symbols: string[];
  configured_assets: Array<{
    symbol: string;
    display_name: string;
    asset_class?: string;
    provider_symbol?: string | null;
    aliases?: string[];
    source?: string;
  }>;
  suggested_config: Record<string, unknown>;
  metadata_source: string;
  has_missing_metadata: boolean;
};

export type NotificationTestResponse = {
  status: 'ok' | 'error' | 'console_only';
  message: string;
};

export function useSettingsQuery() {
  return useQuery({
    queryKey: ['settings'],
    queryFn: () => apiClient<SettingsResponse>('/api/settings'),
    staleTime: 30_000,
    refetchOnWindowFocus: true,
  });
}

export function useBoardBuyPermissionsQuery() {
  return useQuery({
    queryKey: ['settings-board-buy-permissions'],
    queryFn: () =>
      apiClient<BoardBuyPermissions>('/api/settings/board-buy-permissions'),
    staleTime: 30_000,
    refetchOnWindowFocus: true,
  });
}

export function useUpdateBoardBuyPermissionsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (boards: BoardBuyPermissions['boards']) =>
      putJson<BoardBuyPermissions>('/api/settings/board-buy-permissions', {
        reviewed_by: 'local_user',
        boards,
        confirmation: 'I_checked_these_board_permissions_in_my_broker_account',
      }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['settings-board-buy-permissions'],
        }),
        queryClient.invalidateQueries({ queryKey: ['decision'] }),
      ]);
    },
  });
}

export function useLiveStatusQuery() {
  return useQuery({
    queryKey: ['settings-live-status'],
    queryFn: () => apiClient<LiveStatusResponse>('/api/settings/live/status'),
    staleTime: 10_000,
    refetchInterval: liveStatusRefetchInterval,
    refetchOnWindowFocus: true,
  });
}

export function useDataSourceStatusQuery() {
  return useQuery({
    queryKey: ['settings-data-source'],
    queryFn: () =>
      apiClient<DataSourceStatusResponse>('/api/settings/data-source'),
    staleTime: 10_000,
    refetchOnWindowFocus: true,
  });
}

export function useAssetMetadataStatusQuery() {
  return useQuery({
    queryKey: ['settings-asset-metadata'],
    queryFn: () =>
      apiClient<AssetMetadataStatusResponse>('/api/settings/asset-metadata'),
    staleTime: 10_000,
    refetchOnWindowFocus: true,
  });
}

export function useUpdateDataSourceSettingsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: DataSourceSettingsPayload) =>
      putJson<SettingsResponse>('/api/settings/data-source', payload),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['settings'] }),
        queryClient.invalidateQueries({ queryKey: ['settings-data-source'] }),
        queryClient.invalidateQueries({
          queryKey: ['settings-asset-metadata'],
        }),
        queryClient.invalidateQueries({ queryKey: ['market-data-health'] }),
        queryClient.invalidateQueries({ queryKey: ['market-research-board'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-snapshot'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-positions'] }),
        queryClient.invalidateQueries({ queryKey: ['portfolio-allocation'] }),
        queryClient.invalidateQueries({
          queryKey: ['portfolio-live-holdings'],
        }),
        queryClient.invalidateQueries({ queryKey: ['account-overview'] }),
        queryClient.invalidateQueries({
          queryKey: ['account-equity-curve-series'],
        }),
        queryClient.invalidateQueries({ queryKey: ['account-state'] }),
      ]);
    },
  });
}

export function useUpdateSettingsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: SettingsUpdatePayload) =>
      putJson<SettingsResponse>('/api/settings', payload),
    onSuccess: async (settings) => {
      queryClient.setQueryData(['settings'], settings);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['settings'] }),
        queryClient.invalidateQueries({ queryKey: ['trading-manual-orders'] }),
        queryClient.invalidateQueries({ queryKey: ['decision'] }),
      ]);
    },
  });
}

export function useTestNotificationMutation() {
  return useMutation({
    mutationFn: () =>
      postJson<NotificationTestResponse>('/api/settings/notification/test'),
  });
}
