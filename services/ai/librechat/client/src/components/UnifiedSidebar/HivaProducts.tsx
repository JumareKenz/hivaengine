import { memo } from 'react';
import { Link } from 'react-router-dom';
import { useGetStartupConfig } from '~/data-provider';
import { getModelSpecIconURL } from '~/utils';
import { useLocalize } from '~/hooks';

/**
 * One-click launchers for each HIVA product, replacing "pick from the endpoint dropdown" for
 * the common case. Each link is `/c/new?spec=<name>` — LibreChat's own useQueryParams hook
 * (client/src/hooks/Input/useQueryParams.ts) already looks up a modelSpec by that name and
 * applies its preset when a new conversation loads; this component doesn't touch conversation
 * state itself, it only navigates to a URL that existing, already-tested mechanism handles.
 * The specs themselves are defined once in librechat_config/librechat.yaml, not duplicated here.
 */
function HivaProducts() {
  const localize = useLocalize();
  const { data: startupConfig } = useGetStartupConfig();
  const specs = startupConfig?.modelSpecs?.list ?? [];

  if (specs.length === 0) {
    return null;
  }

  return (
    <nav
      className="mb-2 flex flex-col gap-0.5 rounded-xl border border-[hsl(var(--primary)/0.15)] bg-[hsl(var(--primary)/0.05)] p-1.5"
      aria-label={localize('com_hiva_products_nav_label')}
    >
      {specs.map((spec) => (
        <Link
          key={spec.name}
          to={`/c/new?spec=${encodeURIComponent(spec.name)}`}
          className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-text-primary transition-colors hover:bg-[hsl(var(--primary)/0.12)]"
        >
          <img src={getModelSpecIconURL(spec)} alt="" className="size-5 shrink-0 rounded" aria-hidden="true" />
          <span className="truncate">{spec.label}</span>
        </Link>
      ))}
    </nav>
  );
}

export default memo(HivaProducts);
