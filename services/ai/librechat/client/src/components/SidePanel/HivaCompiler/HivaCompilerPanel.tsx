import { memo } from 'react';
import { ArrowUpRight, WifiOff } from 'lucide-react';
import { useLocalize } from '~/hooks';

const HIVA_COMPILER_URL = 'https://medichat.hiva.chat';

/**
 * HIVA Compiler is a separate standalone tool (services/ai — not part of this chat interface's
 * own product surface, unlike HivaLink/Hiva Assistant/DHIS2 Intelligence, which are all reached
 * through this same chat via modelSpecs). It turns an org's clinical documents into signed,
 * offline-capable `.hiva` bundles for field health workers' Android devices — building and
 * managing those bundles happens on its own dashboard, so this panel explains what it does and
 * links out to it rather than trying to embed it here.
 */
function HivaCompilerPanel() {
  const localize = useLocalize();

  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto p-4 text-sm text-text-primary">
      <div className="flex items-center gap-2">
        <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-[hsl(var(--primary)/0.12)] text-[hsl(var(--primary))]">
          <WifiOff className="size-5" aria-hidden="true" />
        </div>
        <div>
          <h2 className="font-semibold">{localize('com_hiva_compiler_title')}</h2>
          <p className="text-xs text-text-secondary">{localize('com_hiva_compiler_tagline')}</p>
        </div>
      </div>

      <p className="text-text-secondary">{localize('com_hiva_compiler_description_1')}</p>
      <p className="text-text-secondary">{localize('com_hiva_compiler_description_2')}</p>

      <a
        href={HIVA_COMPILER_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="flex items-center justify-center gap-1.5 rounded-lg bg-primary px-4 py-2 font-medium text-primary-foreground transition-colors hover:opacity-90"
      >
        {localize('com_hiva_compiler_open_button')}
        <ArrowUpRight className="size-4" aria-hidden="true" />
      </a>

      <p className="text-xs text-text-secondary">{localize('com_hiva_compiler_external_note')}</p>
    </div>
  );
}

export default memo(HivaCompilerPanel);
