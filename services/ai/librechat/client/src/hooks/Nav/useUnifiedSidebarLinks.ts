import { useMemo } from 'react';
import { MessagesSquare } from 'lucide-react';
import type { NavLink } from '~/common';
import ConversationsSection from '~/components/UnifiedSidebar/ConversationsSection';
import useSideNavLinkParams from '~/hooks/Nav/useSideNavLinkParams';
import useSideNavLinks from '~/hooks/Nav/useSideNavLinks';

/**
 * The sidebar itself only ever shows Conversations — HIVA's products live in the HIVA
 * Marketplace page and the chat header's spec picker, and LibreChat's generic tools
 * (Agents/Files/Memories/...) live in Settings > Tools (SettingsTabs/Tools/ToolsPanel.tsx).
 * This list still carries every link Settings > Tools can jump to, so
 * ActivePanelContext/SidePanelNav can render its Component when Tools sets one active — same
 * content pane Conversations renders in, just reached from Settings instead of a rail icon.
 */
export default function useUnifiedSidebarLinks(): NavLink[] {
  const sideNavLinkParams = useSideNavLinkParams();
  const rawSideNavLinks = useSideNavLinks({ ...sideNavLinkParams, includeHidePanel: false });

  return useMemo(() => {
    const conversationLink: NavLink = {
      title: 'com_ui_chat_history',
      label: '',
      icon: MessagesSquare,
      id: 'conversations',
      Component: ConversationsSection,
    };

    return [conversationLink, ...rawSideNavLinks];
  }, [rawSideNavLinks]);
}
