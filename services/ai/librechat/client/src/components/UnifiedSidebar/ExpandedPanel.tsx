import { memo, useCallback, lazy, Suspense } from 'react';
import { useRecoilValue } from 'recoil';
import { Link } from 'react-router-dom';
import { SquarePen, Store } from 'lucide-react';
import { QueryKeys } from 'librechat-data-provider';
import { useQueryClient } from '@tanstack/react-query';
import { Skeleton, Sidebar, Button, TooltipAnchor } from '@librechat/client';
import { useShortcutAriaKey, useShortcutHint } from '~/hooks/useKeyboardShortcuts';
import { CLOSE_SIDEBAR_ID } from '~/components/Chat/Menus/OpenSidebar';
import { useActivePanel, DEFAULT_PANEL } from '~/Providers';
import { useLocalize, useNewConvo } from '~/hooks';
import { clearMessagesCache, cn } from '~/utils';
import store from '~/store';

const AccountSettings = lazy(() => import('~/components/Nav/AccountSettings'));

const NewChatButton = memo(function NewChatButton({
  expanded,
  setActive,
}: {
  expanded: boolean;
  setActive: (id: string) => void;
}) {
  const localize = useLocalize();
  const queryClient = useQueryClient();
  const { newConversation } = useNewConvo();
  const conversation = useRecoilValue(store.conversationByIndex(0));
  const switchToHistory = useRecoilValue(store.newChatSwitchToHistory);
  const tooltipDescription = useShortcutHint('newChat', localize('com_ui_new_chat'));
  const ariaKey = useShortcutAriaKey('newChat');

  const handleClick = useCallback(
    (e: React.MouseEvent<HTMLAnchorElement>) => {
      if (e.button === 0 && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        clearMessagesCache(queryClient, conversation?.conversationId);
        queryClient.invalidateQueries([QueryKeys.messages]);
        newConversation();
        if (switchToHistory) {
          setActive(DEFAULT_PANEL);
        }
      }
    },
    [queryClient, conversation?.conversationId, newConversation, switchToHistory, setActive],
  );

  const link = (
    <a
      href="/c/new"
      data-testid="new-chat-button"
      aria-label={localize('com_ui_new_chat')}
      aria-keyshortcuts={ariaKey}
      className={cn(
        'flex items-center rounded-lg text-text-primary transition-colors hover:bg-surface-hover',
        expanded ? 'h-8 gap-2.5 px-3' : 'h-9 w-9 justify-center',
      )}
      onClick={handleClick}
    >
      <SquarePen className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
      {expanded && <span className="truncate text-sm font-medium">{localize('com_ui_new_chat')}</span>}
    </a>
  );

  if (expanded) {
    return link;
  }
  return <TooltipAnchor side="right" description={tooltipDescription} render={link} />;
});

const MarketplaceButton = memo(function MarketplaceButton({ expanded }: { expanded: boolean }) {
  const localize = useLocalize();
  const label = localize('com_hiva_market_title');

  const link = (
    <Link
      to="/hiva-marketplace"
      aria-label={label}
      className={cn(
        'flex items-center rounded-lg text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary',
        expanded ? 'h-8 gap-2.5 px-3' : 'h-9 w-9 justify-center',
      )}
    >
      <Store className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
      {expanded && <span className="truncate text-sm font-medium">{label}</span>}
    </Link>
  );

  if (expanded) {
    return link;
  }
  return <TooltipAnchor side="right" description={label} render={link} />;
});

/**
 * The sidebar's only fixed row of buttons — New Chat and the HIVA Marketplace — plus the
 * toggle and Account at the bottom. Everything else (Conversations, and Settings > Tools'
 * on-demand panels) renders in the adjacent content pane (Sidebar.tsx's SidePanelNav), not
 * here — this used to also render one button per NavLink (HIVA products, generic tools),
 * which is why the sidebar looked "jampacked": most of that moved to the HIVA Marketplace
 * page and Settings > Tools, so there's nothing left to list here.
 */
function ExpandedPanel({
  expanded = true,
  onCollapse,
  onExpand,
}: {
  expanded?: boolean;
  onCollapse?: () => void;
  onExpand?: () => void;
}) {
  const localize = useLocalize();
  const { setActive } = useActivePanel();

  const toggleLabel = expanded ? 'com_nav_close_sidebar' : 'com_nav_open_sidebar';
  const toggleClick = expanded ? onCollapse : onExpand;
  const toggleSidebarHint = useShortcutHint('toggleSidebar', localize(toggleLabel));
  const toggleSidebarAriaKey = useShortcutAriaKey('toggleSidebar');

  return (
    <div
      className={cn(
        'flex h-full flex-shrink-0 flex-col gap-2 bg-surface-primary-alt px-2 py-2 transition-[width] duration-200',
        expanded ? 'w-52' : 'w-[52px]',
      )}
    >
      <TooltipAnchor
        side="right"
        description={toggleSidebarHint}
        render={
          <Button
            id={expanded ? CLOSE_SIDEBAR_ID : undefined}
            data-testid={expanded ? 'close-sidebar-button' : 'open-sidebar-button'}
            size="icon"
            variant="ghost"
            aria-label={localize(toggleLabel)}
            aria-expanded={expanded}
            aria-keyshortcuts={toggleSidebarAriaKey}
            className="h-9 w-9 rounded-lg"
            onClick={toggleClick}
          >
            <Sidebar aria-hidden="true" className="h-5 w-5 text-text-primary" />
          </Button>
        }
      />
      <NewChatButton expanded={expanded} setActive={setActive} />
      <MarketplaceButton expanded={expanded} />
      <div className="mx-2 border-b border-border-light" />

      <div className="mt-auto">
        <Suspense fallback={<Skeleton className="h-9 w-9 rounded-lg" />}>
          <AccountSettings collapsed />
        </Suspense>
      </div>
    </div>
  );
}

export default memo(ExpandedPanel);
