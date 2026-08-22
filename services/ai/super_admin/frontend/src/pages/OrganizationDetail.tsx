import { useEffect, useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Pencil } from 'lucide-react';
import { api } from '../api/client';
import type { OrgDetail, OrgHiuDetail, GeneratedApiKey } from '../api/types';
import { Card, Table, Badge, Button, ConfirmButton, Spinner, ErrorNote } from '../components/ui';

export default function OrganizationDetail() {
  const { orgId } = useParams<{ orgId: string }>();
  const queryClient = useQueryClient();
  const [generatedKey, setGeneratedKey] = useState<GeneratedApiKey | null>(null);
  const [editing, setEditing] = useState(false);

  const org = useQuery({
    queryKey: ['org', orgId],
    queryFn: () => api.get<OrgDetail>(`/users/${orgId}`).then((r) => r.data),
    enabled: !!orgId,
  });

  const hiu = useQuery({
    queryKey: ['org-hiu', orgId],
    queryFn: () => api.get<OrgHiuDetail>(`/users/${orgId}/hiu`).then((r) => r.data),
    enabled: !!orgId,
  });

  const invalidateOrg = () => {
    void queryClient.invalidateQueries({ queryKey: ['org', orgId] });
    void queryClient.invalidateQueries({ queryKey: ['org-hiu', orgId] });
  };

  const toggleActive = useMutation({
    mutationFn: () => (org.data?.is_active ? api.delete(`/users/${orgId}`) : api.post(`/users/${orgId}/activate`)),
    onSuccess: invalidateOrg,
  });

  const resetKey = useMutation({
    mutationFn: () => api.post<GeneratedApiKey>(`/users/${orgId}/reset-api-key`).then((r) => r.data),
    onSuccess: (data) => setGeneratedKey(data),
  });

  if (org.isLoading || hiu.isLoading) return <Spinner />;
  if (org.isError || !org.data) return <ErrorNote message="Failed to load organization." />;
  const o = org.data;

  return (
    <div className="space-y-6">
      <div>
        <Link to="/organizations" className="inline-flex items-center gap-1 text-sm text-brand-600 hover:underline">
          <ArrowLeft className="size-3.5" /> Organizations
        </Link>
        <div className="mt-1 flex items-center gap-3">
          <h1 className="text-2xl font-semibold text-slate-900">{o.name}</h1>
          <Badge tone={o.is_active ? 'good' : 'neutral'}>{o.is_active ? 'Active' : 'Inactive'}</Badge>
          <button
            onClick={() => setEditing((v) => !v)}
            className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-800"
          >
            <Pencil className="size-3.5" /> {editing ? 'Cancel' : 'Edit'}
          </button>
        </div>
        <p className="text-sm text-slate-500">
          {o.slug} · {o.contact_email} · {o.state_code}
        </p>
      </div>

      {editing && (
        <EditOrgForm
          org={o}
          onSaved={() => {
            setEditing(false);
            invalidateOrg();
          }}
        />
      )}

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Stat label="Chatbots" value={`${o.active_chatbot_count}/${o.chatbot_count}`} />
        <Stat label="Conversations (30d)" value={o.conversation_count_30d} />
        <Stat label="Messages (30d)" value={o.message_count_30d} />
        <Stat label="Active API keys" value={o.api_key_count} />
        <Stat label="HIU balance" value={hiu.data?.balance ?? '—'} />
      </div>

      <Card>
        <div className="flex flex-wrap gap-3">
          <ConfirmButton
            label={o.is_active ? 'Deactivate organization' : 'Activate organization'}
            confirmLabel={`${o.is_active ? 'Deactivate' : 'Activate'} ${o.name}?`}
            onConfirm={() => toggleActive.mutate()}
          />
          <Button variant="secondary" onClick={() => resetKey.mutate()} disabled={resetKey.isPending}>
            {resetKey.isPending ? 'Resetting…' : 'Reset API key'}
          </Button>
        </div>
        {generatedKey && (
          <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm">
            <div className="font-medium text-amber-800">{generatedKey.message}</div>
            <code className="mt-1 block break-all rounded bg-white px-2 py-1 text-xs">{generatedKey.raw_key}</code>
          </div>
        )}
      </Card>

      <HiuCreditCard orgId={orgId!} onCredited={invalidateOrg} />

      <Card>
        <h2 className="mb-3 font-medium text-slate-800">Recent HIU ledger</h2>
        {hiu.data && hiu.data.recent_transactions.length > 0 ? (
          <Table>
            <thead className="bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">When</th>
                <th className="px-4 py-2">Delta</th>
                <th className="px-4 py-2">Balance after</th>
                <th className="px-4 py-2">Reason</th>
                <th className="px-4 py-2">Scope</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {hiu.data.recent_transactions.map((tx) => (
                <tr key={tx.id}>
                  <td className="px-4 py-2 text-slate-500">{new Date(tx.created_at).toLocaleString()}</td>
                  <td className={`px-4 py-2 font-medium ${tx.delta >= 0 ? 'text-emerald-600' : 'text-rose-600'}`}>
                    {tx.delta >= 0 ? '+' : ''}
                    {tx.delta}
                  </td>
                  <td className="px-4 py-2 text-slate-600">{tx.balance_after}</td>
                  <td className="px-4 py-2 text-slate-600">{tx.reason}</td>
                  <td className="px-4 py-2 text-slate-500">{tx.scope ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : (
          <p className="text-sm text-slate-500">No HIU activity yet.</p>
        )}
      </Card>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <Card>
      <div className="text-xs font-medium text-slate-500">{label}</div>
      <div className="mt-1 text-xl font-semibold text-slate-900">{value}</div>
    </Card>
  );
}

function EditOrgForm({ org, onSaved }: { org: OrgDetail; onSaved: () => void }) {
  const [name, setName] = useState(org.name);
  const [contactEmail, setContactEmail] = useState(org.contact_email);
  const [stateCode, setStateCode] = useState(org.state_code);
  const [maxChatbots, setMaxChatbots] = useState(org.max_chatbots);

  useEffect(() => {
    setName(org.name);
    setContactEmail(org.contact_email);
    setStateCode(org.state_code);
    setMaxChatbots(org.max_chatbots);
  }, [org]);

  const save = useMutation({
    mutationFn: () =>
      api.patch(`/users/${org.id}`, {
        name,
        contact_email: contactEmail,
        state_code: stateCode,
        max_chatbots: maxChatbots,
      }),
    onSuccess: onSaved,
  });

  return (
    <Card>
      <h2 className="mb-3 font-medium text-slate-800">Edit organization</h2>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
        className="grid grid-cols-1 gap-3 sm:grid-cols-4"
      >
        <div>
          <label className="text-xs font-medium text-slate-500">Name</label>
          <input value={name} onChange={(e) => setName(e.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div>
          <label className="text-xs font-medium text-slate-500">Contact email</label>
          <input
            type="email"
            value={contactEmail}
            onChange={(e) => setContactEmail(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        </div>
        <div>
          <label className="text-xs font-medium text-slate-500">State code</label>
          <input value={stateCode} onChange={(e) => setStateCode(e.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div>
          <label className="text-xs font-medium text-slate-500">Max chatbots</label>
          <input
            type="number"
            min={1}
            max={50}
            value={maxChatbots}
            onChange={(e) => setMaxChatbots(Number(e.target.value))}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        </div>
        <div className="sm:col-span-4">
          <Button type="submit" disabled={save.isPending}>
            {save.isPending ? 'Saving…' : 'Save changes'}
          </Button>
          {save.isError && <span className="ml-3 text-sm text-rose-600">Failed to save.</span>}
        </div>
      </form>
    </Card>
  );
}

function HiuCreditCard({ orgId, onCredited }: { orgId: string; onCredited: () => void }) {
  const [amount, setAmount] = useState(100);
  const [reason, setReason] = useState('');

  const credit = useMutation({
    mutationFn: () => api.post(`/users/${orgId}/hiu/credit`, { amount, reason }),
    onSuccess: () => {
      setReason('');
      onCredited();
    },
  });

  return (
    <Card>
      <h2 className="mb-3 font-medium text-slate-800">Manual HIU credit</h2>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          credit.mutate();
        }}
        className="flex flex-wrap items-end gap-3"
      >
        <div>
          <label className="text-xs font-medium text-slate-500">Amount (HIU)</label>
          <input
            type="number"
            min={1}
            required
            value={amount}
            onChange={(e) => setAmount(Number(e.target.value))}
            className="mt-1 block w-32 rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        </div>
        <div className="flex-1">
          <label className="text-xs font-medium text-slate-500">Reason</label>
          <input
            required
            placeholder="e.g. goodwill credit, support ticket #123"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        </div>
        <Button type="submit" disabled={credit.isPending}>
          {credit.isPending ? 'Crediting…' : 'Credit HIU'}
        </Button>
      </form>
      {credit.isError && <div className="mt-2"><ErrorNote message="Failed to credit HIU." /></div>}
    </Card>
  );
}
