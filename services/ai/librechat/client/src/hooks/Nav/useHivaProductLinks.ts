import { useMemo } from 'react';
import { Link2, Users, Activity } from 'lucide-react';
import type { TEndpointsConfig, TModelSpec } from 'librechat-data-provider';
import type { NavLink } from '~/common';
import useSelectMention from '~/hooks/Input/useSelectMention';
import useGetConversation from '~/hooks/Conversations/useGetConversation';
import { useGetStartupConfig, useGetEndpointsQuery } from '~/data-provider';
import useNewConvo from '~/hooks/useNewConvo';

const PRODUCT_ICON: Record<string, NavLink['icon']> = {
  hivalink: Link2,
  'hiva-assistant': Users,
  'dhis2-intelligence': Activity,
};

const PRODUCT_TITLE: Record<string, NavLink['title']> = {
  hivalink: 'com_hiva_nav_hivalink',
  'hiva-assistant': 'com_hiva_nav_assistant',
  'dhis2-intelligence': 'com_hiva_nav_dhis2',
};

/**
 * One-click launchers for HIVA's products, rendered as icon buttons in the sidebar's icon rail
 * alongside Agents/Memories/Bookmarks/etc (see useSideNavLinks.ts). Clicking a launcher applies
 * that product's modelSpec preset via `onSelectSpec` — the same handler the built-in model
 * dropdown uses (ModelSelectorContext.tsx) — rather than the `?spec=` URL deep-link, since that
 * query-param effect (useQueryParams.ts) only ever processes once per ChatForm mount and would
 * silently no-op on a second launcher click in the same session.
 *
 * Hiva Ask is deliberately excluded: it's the modelSpecs `default: true` entry already applied
 * to every new conversation, so a launcher for it would just be a selector for what already
 * happens automatically.
 */
export default function useHivaProductLinks(): NavLink[] {
  const { data: startupConfig } = useGetStartupConfig();
  const { data: endpointsConfig = {} as TEndpointsConfig } = useGetEndpointsQuery();
  const getConversation = useGetConversation(0);
  const { newConversation } = useNewConvo(0);

  const specs = useMemo(
    () => (startupConfig?.modelSpecs?.list ?? []).filter((spec) => PRODUCT_ICON[spec.name]),
    [startupConfig?.modelSpecs?.list],
  );

  const { onSelectSpec } = useSelectMention({
    modelSpecs: specs,
    endpointsConfig,
    getConversation,
    newConversation,
    returnHandlers: true,
  });

  return useMemo(
    () =>
      specs.map(
        (spec): NavLink => ({
          id: spec.name,
          title: PRODUCT_TITLE[spec.name],
          icon: PRODUCT_ICON[spec.name],
          onClick: () => onSelectSpec(spec as TModelSpec),
        }),
      ),
    [specs, onSelectSpec],
  );
}
