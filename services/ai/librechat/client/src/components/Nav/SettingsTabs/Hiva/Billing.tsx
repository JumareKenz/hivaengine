import { useState } from 'react';
import axios from 'axios';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Button, Spinner, useToastContext } from '@librechat/client';
import { useLocalize } from '~/hooks';

interface HiuPack {
  hius: number;
  price_usd: number;
  price_per_hiu: number;
}

type Provider = 'paystack' | 'stripe';

/**
 * HIU balance + top-up — the pricing/billing surface LibreChat itself has no equivalent
 * of (its own "Token Credits" settings row is a different, LibreChat-native balance system).
 * Calls chatbot_platform directly via api/server/routes/hiva.js's billing routes (not
 * through librechat_adapter — billing isn't a chat-completion concern).
 */
function Billing() {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const [provider, setProvider] = useState<Provider>('paystack');

  const balanceQuery = useQuery<{ balance: number }>({
    queryKey: ['hivaHiuBalance'],
    queryFn: async () => (await axios.get('/api/hiva/billing/balance')).data,
    retry: false,
  });

  const packsQuery = useQuery<HiuPack[]>({
    queryKey: ['hivaHiuPacks'],
    queryFn: async () => (await axios.get('/api/hiva/billing/packs')).data,
  });

  const topupMutation = useMutation<{ checkout_url: string }, unknown, number>({
    mutationFn: async (packHius: number) =>
      (await axios.post('/api/hiva/billing/topup', { pack_hius: packHius, provider })).data,
    onSuccess: (data) => {
      window.location.href = data.checkout_url;
    },
    onError: (error) => {
      const message =
        axios.isAxiosError<{ error?: string }>(error) && error.response?.data?.error
          ? error.response.data.error
          : localize('com_hiva_billing_topup_error');
      showToast({ message, status: 'error' });
    },
  });

  return (
    <div className="flex flex-col gap-3 text-sm text-text-primary">
      <div className="flex items-center justify-between rounded-lg border border-border-light bg-surface-secondary p-3">
        <span className="text-text-secondary">{localize('com_hiva_billing_balance_label')}</span>
        {balanceQuery.isLoading ? (
          <Spinner className="size-4" />
        ) : balanceQuery.isError ? (
          <span className="text-xs text-text-secondary">{localize('com_hiva_billing_balance_unavailable')}</span>
        ) : (
          <span className="font-mono text-base font-semibold">
            {localize('com_hiva_billing_balance_value', { 0: String(balanceQuery.data?.balance ?? 0) })}
          </span>
        )}
      </div>

      <div className="flex gap-2">
        {(['paystack', 'stripe'] as const).map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => setProvider(p)}
            className={`rounded-lg border px-3 py-1.5 text-xs capitalize transition-colors ${
              provider === p
                ? 'border-ring-primary bg-surface-active text-text-primary'
                : 'border-border-light text-text-secondary hover:bg-surface-hover'
            }`}
          >
            {p}
          </button>
        ))}
      </div>

      <span className="text-xs font-semibold uppercase tracking-wide text-text-tertiary">
        {localize('com_hiva_billing_packs_label')}
      </span>
      <div className="flex max-h-64 flex-col gap-2 overflow-y-auto">
        {packsQuery.isLoading && <Spinner className="size-4" />}
        {packsQuery.data?.map((pack) => (
          <div
            key={pack.hius}
            className="flex items-center justify-between rounded-lg border border-border-light p-2.5"
          >
            <div>
              <div className="font-medium">
                {localize('com_hiva_billing_pack_hius', { 0: pack.hius.toLocaleString() })}
              </div>
              <div className="text-xs text-text-secondary">
                {localize('com_hiva_billing_pack_price', { 0: pack.price_usd.toFixed(0) })}
              </div>
            </div>
            <Button
              type="button"
              disabled={topupMutation.isLoading}
              onClick={() => topupMutation.mutate(pack.hius)}
            >
              {topupMutation.isLoading && topupMutation.variables === pack.hius ? (
                <Spinner className="size-4" />
              ) : (
                localize('com_hiva_billing_buy_button')
              )}
            </Button>
          </div>
        ))}
      </div>
    </div>
  );
}

export default Billing;
