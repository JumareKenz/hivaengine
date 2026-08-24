import { useMemo } from 'react';
import { useRecoilValue } from 'recoil';
import { useUserKeyQuery } from 'librechat-data-provider/react-query';
import { getConfigDefaults, getEndpointField } from 'librechat-data-provider';
import type { TEndpointsConfig } from 'librechat-data-provider';
import { useGetEndpointsQuery, useGetStartupConfig } from '~/data-provider';
import store from '~/store';

const defaultInterface = getConfigDefaults().interface;

/**
 * The inputs useSideNavLinks needs to compute its permission/key-aware tool list. Extracted so
 * both UnifiedSidebar (the icon rail) and Settings > Tools (SettingsTabs/Tools/ToolsPanel.tsx,
 * the new home for these tools) call useSideNavLinks with identical arguments — same real,
 * permission-filtered list either way — without duplicating this computation in both places.
 */
export default function useSideNavLinkParams() {
  const conversation = useRecoilValue(store.conversationByIndex(0));
  const endpoint = conversation?.endpoint;
  const { data: startupConfig } = useGetStartupConfig();
  const { data: endpointsConfig = {} as TEndpointsConfig } = useGetEndpointsQuery();

  const interfaceConfig = useMemo(
    () => startupConfig?.interface ?? defaultInterface,
    [startupConfig],
  );

  const endpointType = useMemo(
    () => getEndpointField(endpointsConfig, endpoint, 'type'),
    [endpoint, endpointsConfig],
  );

  const userProvidesKey = useMemo(
    () => !!(endpointsConfig?.[endpoint ?? '']?.userProvide ?? false),
    [endpointsConfig, endpoint],
  );

  const { data: keyExpiry = { expiresAt: undefined } } = useUserKeyQuery(endpoint ?? '');

  const keyProvided = useMemo(
    () => (userProvidesKey ? !!(keyExpiry.expiresAt ?? '') : true),
    [keyExpiry.expiresAt, userProvidesKey],
  );

  return { endpoint, endpointType, endpointsConfig, interfaceConfig, keyProvided };
}
