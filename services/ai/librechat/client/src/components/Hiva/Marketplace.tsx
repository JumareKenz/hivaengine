import { useState } from 'react';
import { ArrowLeft, ArrowUpRight, Link2, Users, Activity, ShieldCheck, WifiOff } from 'lucide-react';
import { Spinner, Button } from '@librechat/client';
import type { LucideIcon } from 'lucide-react';
import type { TranslationKeys } from '~/hooks';
import useOpenProductChat from './connect/useOpenProductChat';
import { useSetupSession } from './connect/shared';
import HivaTraceWizard from './connect/HivaTraceWizard';
import HivadoxWizard from './connect/HivadoxWizard';
import HivaLinkWizard from './connect/HivaLinkWizard';
import Dhis2Wizard from './connect/Dhis2Wizard';
import useUserKey from '~/hooks/Input/useUserKey';
import { useLocalize } from '~/hooks';

const HIVA_COMPILER_URL = 'https://medichat.hiva.chat';

interface ProductCardDef {
  id: string;
  icon: LucideIcon;
  titleKey: TranslationKeys;
  descriptionKey: TranslationKeys;
  costKey?: TranslationKeys;
  noteKey?: TranslationKeys;
  /** LibreChat endpoint name to check for an already-stored key (see useUserKey) — omitted for
   * products with no chat model (HivaTrace), which are never "already connected" this way. */
  endpointName?: string;
}

// Real per-action HIU costs (services/ai/shared/hiu/costs.py's HIU_COSTS — the metering that's
// actually wired in, not the larger illustrative HIU_ACTIONS reference table). Billed per use,
// not a balance required up front — there's no "minimum to enable" gate anywhere in the backend.
const PRODUCTS: ProductCardDef[] = [
  {
    id: 'hivalink',
    icon: Link2,
    titleKey: 'com_hiva_nav_hivalink',
    descriptionKey: 'com_hiva_market_hivalink_description',
    costKey: 'com_hiva_market_hivalink_cost',
    endpointName: 'HivaLink',
  },
  {
    id: 'hiva-assistant',
    icon: Users,
    titleKey: 'com_hiva_nav_assistant',
    descriptionKey: 'com_hiva_market_assistant_description',
    costKey: 'com_hiva_market_assistant_cost',
    endpointName: 'Hiva Assistant',
  },
  {
    id: 'dhis2-intelligence',
    icon: Activity,
    titleKey: 'com_hiva_nav_dhis2',
    descriptionKey: 'com_hiva_market_dhis2_description',
    costKey: 'com_hiva_market_dhis2_cost',
    endpointName: 'DHIS2 Intelligence',
  },
  {
    id: 'hivatrace',
    icon: ShieldCheck,
    titleKey: 'com_hiva_market_hivatrace_title',
    descriptionKey: 'com_hiva_market_hivatrace_description',
    costKey: 'com_hiva_market_hivatrace_cost',
    noteKey: 'com_hiva_market_hivatrace_note',
  },
];

function ProductCard({ product, onSelect }: { product: ProductCardDef; onSelect: () => void }) {
  const localize = useLocalize();
  const openChat = useOpenProductChat();
  // Reuses the exact same per-endpoint key storage the wizards save into on success (see
  // saveUserKey calls in HivaLinkWizard/Dhis2Wizard/HivadoxWizard) — the only reliable signal
  // this LibreChat account already connected this product, without inventing new state.
  const { checkExpiry } = useUserKey(product.endpointName ?? '');
  const alreadyConnected = !!product.endpointName && checkExpiry();

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border-light bg-surface-secondary p-5">
      <div className="flex items-center gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-[hsl(var(--primary)/0.12)] text-[hsl(var(--primary))]">
          <product.icon className="size-5" aria-hidden="true" />
        </div>
        <h3 className="font-semibold text-text-primary">{localize(product.titleKey)}</h3>
      </div>
      <p className="flex-1 text-sm text-text-secondary">{localize(product.descriptionKey)}</p>
      {product.costKey && (
        <p className="text-xs font-medium text-text-tertiary">{localize(product.costKey)}</p>
      )}
      {product.noteKey && (
        <p className="text-xs text-text-tertiary">{localize(product.noteKey)}</p>
      )}
      <div className="mt-1 flex gap-2">
        {alreadyConnected && (
          <Button type="button" onClick={() => openChat(product.id)}>
            {localize('com_hiva_market_open_chat_button')}
          </Button>
        )}
        <Button type="button" variant={alreadyConnected ? 'outline' : 'default'} onClick={onSelect}>
          {alreadyConnected
            ? localize('com_hiva_market_reconnect_button')
            : localize('com_hiva_market_connect_button')}
        </Button>
      </div>
    </div>
  );
}

function CompilerCard() {
  const localize = useLocalize();
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border-light bg-surface-secondary p-5">
      <div className="flex items-center gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-[hsl(var(--primary)/0.12)] text-[hsl(var(--primary))]">
          <WifiOff className="size-5" aria-hidden="true" />
        </div>
        <h3 className="font-semibold text-text-primary">{localize('com_hiva_compiler_title')}</h3>
      </div>
      <p className="flex-1 text-sm text-text-secondary">
        {localize('com_hiva_compiler_description_1')}
      </p>
      <p className="text-xs text-text-tertiary">{localize('com_hiva_market_external_note')}</p>
      <a
        href={HIVA_COMPILER_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="mt-1 inline-flex w-fit items-center gap-1.5 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:opacity-90"
      >
        {localize('com_hiva_compiler_open_button')}
        <ArrowUpRight className="size-4" aria-hidden="true" />
      </a>
    </div>
  );
}

const WIZARDS: Record<string, React.ComponentType<{ setupToken: string }>> = {
  hivalink: HivaLinkWizard,
  'hiva-assistant': HivadoxWizard,
  'dhis2-intelligence': Dhis2Wizard,
  hivatrace: HivaTraceWizard,
};

/** Full-takeover "install flow" for one product, replacing the grid until the user goes back —
 * keeps the wizard's steps the only thing on screen, like an app store's install page, rather
 * than bouncing the user into an unrelated Settings modal. Sized to actually use the available
 * screen instead of sitting as a small tight box the user has to scroll past. */
function ProductWizardView({ productId, onBack }: { productId: string; onBack: () => void }) {
  const localize = useLocalize();
  const { setupToken, isLoading, isError, retry } = useSetupSession();
  const Wizard = WIZARDS[productId];

  return (
    <div className="mx-auto flex h-full w-full max-w-2xl flex-col gap-5 overflow-y-auto p-6 sm:p-8">
      <button
        type="button"
        onClick={onBack}
        className="flex w-fit items-center gap-1.5 text-sm font-medium text-text-secondary transition-colors hover:text-text-primary"
      >
        <ArrowLeft className="size-4" aria-hidden="true" />
        {localize('com_hiva_market_back_button')}
      </button>
      <div className="flex-1 rounded-xl border border-border-light bg-surface-secondary p-6 sm:p-8">
        {isLoading && (
          <div className="flex items-center gap-2 text-sm text-text-secondary">
            <Spinner className="size-4" />
            {localize('com_hiva_connect_loading')}
          </div>
        )}
        {(isError || (!isLoading && !setupToken)) && (
          <div className="flex flex-col items-start gap-2 text-sm text-text-secondary">
            <p>{localize('com_hiva_connect_session_error')}</p>
            <Button type="button" variant="outline" onClick={() => retry()}>
              {localize('com_hiva_connect_retry')}
            </Button>
          </div>
        )}
        {setupToken && Wizard && <Wizard setupToken={setupToken} />}
      </div>
    </div>
  );
}

/**
 * The discovery/onboarding surface for HIVA's products — reached from the sidebar's Marketplace
 * button and Hiva Ask's own guidance (app/backends/hiva_ask.py's system prompt points here).
 * Clicking a card's Connect button takes over the page with that product's step wizard
 * (components/Hiva/connect/*Wizard.tsx) — the same wizards Settings > Connect uses, so there's
 * exactly one implementation of each product's setup steps, not two. Once a product is already
 * connected, its card offers "Open Chat" instead, taking over the header's old model dropdown's
 * job of getting back into a product you've already set up.
 */
function HivaMarketplace() {
  const localize = useLocalize();
  const [activeProduct, setActiveProduct] = useState<string | null>(null);

  if (activeProduct) {
    return <ProductWizardView productId={activeProduct} onBack={() => setActiveProduct(null)} />;
  }

  return (
    <div className="mx-auto flex h-full w-full max-w-4xl flex-col gap-6 overflow-y-auto p-6 sm:p-8">
      <div>
        <h1 className="text-xl font-semibold text-text-primary">
          {localize('com_hiva_market_title')}
        </h1>
        <p className="mt-1 text-sm text-text-secondary">{localize('com_hiva_market_tagline')}</p>
      </div>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {PRODUCTS.map((product) => (
          <ProductCard key={product.id} product={product} onSelect={() => setActiveProduct(product.id)} />
        ))}
        <CompilerCard />
      </div>
    </div>
  );
}

export default HivaMarketplace;
