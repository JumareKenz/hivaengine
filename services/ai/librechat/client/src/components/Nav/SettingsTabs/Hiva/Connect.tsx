import { useState } from 'react';
import { Spinner, Button } from '@librechat/client';
import type { ReactNode } from 'react';
import { useSetupSession } from '~/components/Hiva/connect/shared';
import HivaTraceWizard from '~/components/Hiva/connect/HivaTraceWizard';
import HivadoxWizard from '~/components/Hiva/connect/HivadoxWizard';
import HivaLinkWizard from '~/components/Hiva/connect/HivaLinkWizard';
import Dhis2Wizard from '~/components/Hiva/connect/Dhis2Wizard';
import { useLocalize } from '~/hooks';

function ProductAccordion({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border border-border-light p-3">
      <button
        type="button"
        className="flex w-full items-center justify-between text-left font-medium text-text-primary"
        onClick={() => setOpen((v) => !v)}
      >
        {title}
        <span className="text-xs text-text-secondary">{open ? '−' : '+'}</span>
      </button>
      {open && <div className="mt-3">{children}</div>}
    </div>
  );
}

/**
 * Self-service "Connect your HIVA product" flow — see api/server/routes/hiva.js's /setup/*
 * routes and packages/api/src/hiva/setup.ts for the server side, and
 * components/Hiva/connect/ for the shared per-product wizards this panel and the HIVA
 * Marketplace page (components/Hiva/Marketplace.tsx) both use. Before this existed, every org
 * had to be provisioned by an operator calling chatbot_platform's/admin_chat's admin-key-gated
 * APIs directly — a brand new user had no path to a working API key at all. The Marketplace is
 * the primary way to reach this now; this panel stays for reconnecting without leaving Settings.
 */
function Connect() {
  const localize = useLocalize();
  const { setupToken, isLoading, isError, retry } = useSetupSession();

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-text-secondary">
        <Spinner className="size-4" />
        {localize('com_hiva_connect_loading')}
      </div>
    );
  }

  if (isError || !setupToken) {
    return (
      <div className="flex flex-col items-start gap-2 text-sm text-text-secondary">
        <p>{localize('com_hiva_connect_session_error')}</p>
        <Button type="button" variant="outline" onClick={() => retry()}>
          {localize('com_hiva_connect_retry')}
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3 text-sm text-text-primary">
      <ProductAccordion title="HivaLink">
        <HivaLinkWizard setupToken={setupToken} />
      </ProductAccordion>
      <ProductAccordion title="DHIS2 Intelligence">
        <Dhis2Wizard setupToken={setupToken} />
      </ProductAccordion>
      <ProductAccordion title="Hiva Assistant (Hivadox)">
        <HivadoxWizard setupToken={setupToken} />
      </ProductAccordion>
      <ProductAccordion title="HivaTrace">
        <HivaTraceWizard setupToken={setupToken} />
      </ProductAccordion>
    </div>
  );
}

export default Connect;
