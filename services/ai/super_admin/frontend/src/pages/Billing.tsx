import { useEffect, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import type { BillingOverview, OrgBillingRow, PlatformSetting } from '../api/types';
import { DollarSign, Zap, TrendingUp, TrendingDown } from 'lucide-react';
import { Card, PageHeader, StatCard, Table, Bar, Button, Spinner, ErrorNote, InfoNote } from '../components/ui';

const COST_SETTING_KEY = 'billing.estimated_cost_per_hiu';

export default function Billing() {
  const [days, setDays] = useState(30);
  const queryClient = useQueryClient();

  const overview = useQuery({
    queryKey: ['billing-overview', days],
    queryFn: () => api.get<BillingOverview>('/billing/overview', { params: { days } }).then((r) => r.data),
  });
  const byOrg = useQuery({
    queryKey: ['billing-by-org', days],
    queryFn: () => api.get<OrgBillingRow[]>('/billing/by-org', { params: { days } }).then((r) => r.data),
  });

  const [costRate, setCostRate] = useState('');
  useEffect(() => {
    if (overview.data) setCostRate(String(overview.data.estimated_cost_per_hiu));
  }, [overview.data]);

  const saveRate = useMutation({
    mutationFn: (value: number) =>
      api.put<PlatformSetting>(`/settings/${COST_SETTING_KEY}`, { value, value_type: 'number' }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['billing-overview'] });
      void queryClient.invalidateQueries({ queryKey: ['billing-by-org'] });
    },
  });

  if (overview.isLoading) return <Spinner />;
  if (overview.isError || !overview.data) return <ErrorNote message="Failed to load billing overview." />;
  const b = overview.data;

  const scopeEntries = Object.entries(b.consumption_by_scope).sort((a, z) => z[1] - a[1]);
  const maxScope = Math.max(1, ...scopeEntries.map(([, v]) => v));

  return (
    <div className="space-y-6">
      <PageHeader
        title="Billing & Margin"
        description="Revenue is real (paid HIU top-ups only). Cost/margin are estimates — no infra-cost ledger exists yet."
        action={
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm">
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
        }
      />

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard
          label="Real revenue"
          value={`$${b.revenue_usd.toFixed(2)}`}
          sub={`${b.hius_sold.toLocaleString()} HIU sold`}
          icon={<DollarSign className="size-4" />}
        />
        <StatCard label="HIU consumed" value={b.hius_consumed.toLocaleString()} icon={<Zap className="size-4" />} />
        <StatCard
          label="Estimated cost"
          value={`$${b.estimated_cost_usd.toFixed(2)}`}
          sub={`@ $${b.estimated_cost_per_hiu}/HIU`}
          icon={<TrendingDown className="size-4" />}
        />
        <StatCard
          label="Estimated margin"
          value={`$${b.estimated_margin_usd.toFixed(2)}`}
          tone={b.estimated_margin_usd >= 0 ? 'good' : 'bad'}
          sub={b.estimated_margin_pct !== null ? `${b.estimated_margin_pct}%` : 'no revenue in period'}
          icon={<TrendingUp className="size-4" />}
        />
      </div>

      {b.revenue_usd === 0 && (
        <InfoNote message="No real paid HIU top-ups recorded in this period yet (Paystack/Stripe topups are the only revenue counted) — margin is entirely negative until paid top-ups start flowing." />
      )}

      <Card>
        <h2 className="mb-1 font-medium text-slate-800">Estimated cost per HIU</h2>
        <p className="mb-3 text-xs text-slate-500">
          Editable assumption used only for this page's margin estimate — not a real measured infra cost.
        </p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const num = Number(costRate);
            if (!Number.isNaN(num) && num >= 0) saveRate.mutate(num);
          }}
          className="flex items-center gap-3"
        >
          <span className="text-sm text-slate-500">$</span>
          <input
            type="number"
            step="0.001"
            min={0}
            value={costRate}
            onChange={(e) => setCostRate(e.target.value)}
            className="w-32 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
          <span className="text-sm text-slate-500">per HIU</span>
          <Button type="submit" disabled={saveRate.isPending}>
            {saveRate.isPending ? 'Saving…' : 'Save'}
          </Button>
          {saveRate.isSuccess && <span className="text-sm text-emerald-600">Saved.</span>}
        </form>
      </Card>

      <Card>
        <h2 className="mb-3 font-medium text-slate-800">HIU consumption by product</h2>
        <div className="space-y-2">
          {scopeEntries.map(([scope, value]) => (
            <Bar key={scope} label={scope} value={value} max={maxScope} />
          ))}
          {scopeEntries.length === 0 && <p className="text-sm text-slate-500">No consumption in this period.</p>}
        </div>
      </Card>

      <Card>
        <h2 className="mb-3 font-medium text-slate-800">By organization</h2>
        {byOrg.isLoading && <Spinner />}
        {byOrg.isError && <ErrorNote message="Failed to load per-org billing." />}
        {byOrg.data && (
          <Table>
            <thead className="bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Organization</th>
                <th className="px-4 py-2">HIU sold</th>
                <th className="px-4 py-2">HIU consumed</th>
                <th className="px-4 py-2">Revenue</th>
                <th className="px-4 py-2">Est. cost</th>
                <th className="px-4 py-2">Est. margin</th>
                <th className="px-4 py-2">Balance</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {byOrg.data
                .filter((row) => row.hius_sold > 0 || row.hius_consumed > 0)
                .map((row) => (
                  <tr key={row.org_id} className="hover:bg-slate-50">
                    <td className="px-4 py-2">
                      <Link to={`/organizations/${row.org_id}`} className="font-medium text-brand-700 hover:underline">
                        {row.org_name}
                      </Link>
                    </td>
                    <td className="px-4 py-2 text-slate-600">{row.hius_sold}</td>
                    <td className="px-4 py-2 text-slate-600">{row.hius_consumed}</td>
                    <td className="px-4 py-2 text-slate-600">${row.revenue_usd.toFixed(2)}</td>
                    <td className="px-4 py-2 text-slate-600">${row.estimated_cost_usd.toFixed(2)}</td>
                    <td className={`px-4 py-2 font-medium ${row.estimated_margin_usd >= 0 ? 'text-emerald-600' : 'text-rose-600'}`}>
                      ${row.estimated_margin_usd.toFixed(2)}
                    </td>
                    <td className="px-4 py-2 text-slate-500">{row.current_balance}</td>
                  </tr>
                ))}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  );
}
