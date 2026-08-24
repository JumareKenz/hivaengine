import type { TEndpointsConfig } from 'librechat-data-provider';
import useSelectMention from '~/hooks/Input/useSelectMention';
import useGetConversation from '~/hooks/Conversations/useGetConversation';
import { useGetStartupConfig, useGetEndpointsQuery } from '~/data-provider';
import useNewConvo from '~/hooks/useNewConvo';

/**
 * Applies a connected product's modelSpec to start (or switch) a chat with it — the same
 * mechanism the old sidebar product-launcher icons used (useHivaProductLinks.ts, removed once
 * the sidebar was simplified to Conversations-only). Now used by the HIVA Marketplace's
 * "Open Chat" action, replacing the header's model dropdown as the way back into a product
 * you've already connected.
 */
export default function useOpenProductChat() {
  const { data: startupConfig } = useGetStartupConfig();
  const { data: endpointsConfig = {} as TEndpointsConfig } = useGetEndpointsQuery();
  const getConversation = useGetConversation(0);
  const { newConversation } = useNewConvo(0);

  const specs = startupConfig?.modelSpecs?.list ?? [];

  const { onSelectSpec } = useSelectMention({
    modelSpecs: specs,
    endpointsConfig,
    getConversation,
    newConversation,
    returnHandlers: true,
  });

  return (specName: string) => {
    const spec = specs.find((s) => s.name === specName);
    onSelectSpec?.(spec);
  };
}
