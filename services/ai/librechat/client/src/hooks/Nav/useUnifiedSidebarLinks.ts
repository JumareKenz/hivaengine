import { useMemo } from 'react';
import { useRecoilValue } from 'recoil';
import { MessagesSquare, WifiOff } from 'lucide-react';
import { useUserKeyQuery } from 'librechat-data-provider/react-query';
import { getConfigDefaults, getEndpointField } from 'librechat-data-provider';
import type { TEndpointsConfig } from 'librechat-data-provider';
import type { NavLink } from '~/common';
import HivaCompilerPanel from '~/components/SidePanel/HivaCompiler/HivaCompilerPanel';
import ConversationsSection from '~/components/UnifiedSidebar/ConversationsSection';
import { useGetEndpointsQuery, useGetStartupConfig } from '~/data-provider';
import useHivaProductLinks from '~/hooks/Nav/useHivaProductLinks';
import useSideNavLinks from '~/hooks/Nav/useSideNavLinks';
import store from '~/store';

const defaultInterface = getConfigDefaults().interface;

export default function useUnifiedSidebarLinks() {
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

  const sideNavLinks = useSideNavLinks({
    keyProvided,
    endpoint,
    endpointType,
    interfaceConfig,
    endpointsConfig,
    includeHidePanel: false,
  });
  const hivaProductLinks = useHivaProductLinks();

  const links = useMemo(() => {
    const conversationLink: NavLink = {
      title: 'com_ui_chat_history',
      label: '',
      icon: MessagesSquare,
      id: 'conversations',
      Component: ConversationsSection,
    };

    // A separate standalone tool (not reachable via a modelSpec/chat model like the links in
    // hivaProductLinks), so it gets its own static entry here rather than living in
    // useHivaProductLinks.ts's spec-driven list.
    const hivaCompilerLink: NavLink = {
      title: 'com_hiva_nav_compiler',
      label: '',
      icon: WifiOff,
      id: 'hiva-compiler',
      Component: HivaCompilerPanel,
    };

    return [conversationLink, ...hivaProductLinks, hivaCompilerLink, ...sideNavLinks];
  }, [hivaProductLinks, sideNavLinks]);

  return links;
}
