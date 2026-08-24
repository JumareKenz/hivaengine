import axios from 'axios';
import { useQuery } from '@tanstack/react-query';
import { Spinner } from '@librechat/client';
import { useLocalize } from '~/hooks';

interface UsageResponse {
  balance: number;
  dailyAllowance: number | null;
  dailyUsed: number;
  resetsAt: string | null;
}

/**
 * A Claude-style quota bar for free-plan orgs (app/models/hiu.py's HiuBalance.daily_allowance —
 * a resetting daily HIU quota, not a one-time credit). Paid orgs (daily_allowance is null once
 * they've bought a real pack — see hiu_ledger.py's credit()) have no fixed ceiling to draw a
 * bar against, so this just shows their running balance instead.
 */
function Usage() {
  const localize = useLocalize();
  const { data, isLoading, isError } = useQuery<UsageResponse>({
    queryKey: ['hivaUsage'],
    queryFn: async () => {
      const { data } = await axios.get<UsageResponse>('/api/hiva/billing/usage');
      return data;
    },
  });

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-text-secondary">
        <Spinner className="size-4" />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <p className="text-xs text-text-secondary">{localize('com_hiva_usage_unavailable')}</p>
    );
  }

  if (data.dailyAllowance == null) {
    return (
      <div className="flex items-center justify-between rounded-lg border border-border-light bg-surface-secondary p-3 text-sm">
        <span className="text-text-secondary">{localize('com_hiva_usage_balance_label')}</span>
        <span className="font-mono text-base font-semibold text-text-primary">
          {localize('com_hiva_billing_balance_value', { 0: String(data.balance) })}
        </span>
      </div>
    );
  }

  const pct = Math.min(100, Math.round((data.dailyUsed / data.dailyAllowance) * 100));
  const exhausted = data.dailyUsed >= data.dailyAllowance;

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-light bg-surface-secondary p-3 text-sm">
      <div className="flex items-center justify-between">
        <span className="text-text-secondary">{localize('com_hiva_usage_daily_label')}</span>
        <span className="font-mono text-text-primary">
          {localize('com_hiva_usage_daily_value', {
            0: String(data.dailyUsed),
            1: String(data.dailyAllowance),
          })}
        </span>
      </div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-surface-tertiary">
        <div
          className={`h-full rounded-full transition-[width] ${exhausted ? 'bg-red-500' : 'bg-[hsl(var(--primary))]'}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      {exhausted && (
        <p className="text-xs text-text-secondary">{localize('com_hiva_usage_exhausted')}</p>
      )}
    </div>
  );
}

export default Usage;
