import { useSetRecoilState } from 'recoil';
import { useActivePanel } from '~/Providers';
import useSideNavLinkParams from '~/hooks/Nav/useSideNavLinkParams';
import useSideNavLinks from '~/hooks/Nav/useSideNavLinks';
import { useLocalize } from '~/hooks';
import store from '~/store';

/**
 * Reuses useSideNavLinks unmodified (the same hook the sidebar rail used to render as icons) so
 * this list is always exactly what the current user has access to — no separate permission
 * logic to keep in sync. Clicking a row sets it as the active side panel, makes sure the
 * sidebar's wide pane is visible so that panel is actually seen, and closes this Settings
 * dialog — the panel itself (AgentPanelSwitch, FilesPanel, etc.) is untouched, just reached
 * from here instead of a sidebar icon.
 */
function ToolsPanel() {
  const localize = useLocalize();
  const { setActive } = useActivePanel();
  const setSidebarExpanded = useSetRecoilState(store.sidebarExpanded);
  const setSettingsOpen = useSetRecoilState(store.settingsDialogOpen);

  const sideNavLinkParams = useSideNavLinkParams();
  const tools = useSideNavLinks({ ...sideNavLinkParams, includeHidePanel: false });

  const openTool = (id: string) => {
    setActive(id);
    setSidebarExpanded(true);
    setSettingsOpen(false);
  };

  if (tools.length === 0) {
    return <p className="text-sm text-text-secondary">{localize('com_hiva_tools_empty')}</p>;
  }

  return (
    <div className="flex flex-col gap-1 text-sm text-text-primary">
      {tools.map((tool) => (
        <button
          key={tool.id}
          type="button"
          onClick={() => openTool(tool.id)}
          className="flex items-center gap-2.5 rounded-lg px-3 py-2 text-left font-medium text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary"
        >
          <tool.icon className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
          <span className="truncate">{localize(tool.title)}</span>
        </button>
      ))}
    </div>
  );
}

export default ToolsPanel;
