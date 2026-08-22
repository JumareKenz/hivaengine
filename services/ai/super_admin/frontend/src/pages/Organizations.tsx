import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import type { Paginated, Organization } from '../api/types';
import { Card, Table, Badge, Button, Spinner, ErrorNote } from '../components/ui';

export default function Organizations() {
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [showCreate, setShowCreate] = useState(false);
  const queryClient = useQueryClient();

  const orgs = useQuery({
    queryKey: ['organizations', page, search],
    queryFn: () =>
      api
        .get<Paginated<Organization>>('/users', { params: { page, page_size: 20, search: search || undefined } })
        .then((r) => r.data),
  });

  const createOrg = useMutation({
    mutationFn: (body: { name: string; state_code: string; contact_email: string; max_chatbots: number }) =>
      api.post('/users', body),
    onSuccess: () => {
      setShowCreate(false);
      void queryClient.invalidateQueries({ queryKey: ['organizations'] });
    },
  });

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-slate-900">Organizations</h1>
          <p className="text-sm text-slate-500">Health agencies registered on the platform.</p>
        </div>
        <Button onClick={() => setShowCreate((v) => !v)}>{showCreate ? 'Cancel' : 'New organization'}</Button>
      </div>

      {showCreate && <CreateOrgForm onSubmit={(body) => createOrg.mutate(body)} pending={createOrg.isPending} />}
      {createOrg.isError && <ErrorNote message="Failed to create organization." />}

      <Card>
        <input
          value={search}
          onChange={(e) => {
            setSearch(e.target.value);
            setPage(1);
          }}
          placeholder="Search by name or email…"
          className="mb-4 w-full max-w-sm rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand-500 focus:outline-none"
        />

        {orgs.isLoading && <Spinner />}
        {orgs.isError && <ErrorNote message="Failed to load organizations." />}
        {orgs.data && (
          <>
            <Table>
              <thead className="bg-slate-50 text-xs uppercase text-slate-500">
                <tr>
                  <th className="px-4 py-2">Name</th>
                  <th className="px-4 py-2">State</th>
                  <th className="px-4 py-2">Contact</th>
                  <th className="px-4 py-2">Status</th>
                  <th className="px-4 py-2">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {orgs.data.items.map((org) => (
                  <tr key={org.id} className="hover:bg-slate-50">
                    <td className="px-4 py-2">
                      <Link to={`/organizations/${org.id}`} className="font-medium text-brand-700 hover:underline">
                        {org.name}
                      </Link>
                      <div className="text-xs text-slate-400">{org.slug}</div>
                    </td>
                    <td className="px-4 py-2 text-slate-600">{org.state_code}</td>
                    <td className="px-4 py-2 text-slate-600">{org.contact_email}</td>
                    <td className="px-4 py-2">
                      <Badge tone={org.is_active ? 'good' : 'neutral'}>{org.is_active ? 'Active' : 'Inactive'}</Badge>
                    </td>
                    <td className="px-4 py-2 text-slate-500">{new Date(org.created_at).toLocaleDateString()}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="mt-4 flex items-center justify-between text-sm text-slate-500">
              <span>
                Page {orgs.data.page} of {orgs.data.pages} ({orgs.data.total} total)
              </span>
              <div className="flex gap-2">
                <Button variant="secondary" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                  Previous
                </Button>
                <Button variant="secondary" disabled={page >= orgs.data.pages} onClick={() => setPage((p) => p + 1)}>
                  Next
                </Button>
              </div>
            </div>
          </>
        )}
      </Card>
    </div>
  );
}

function CreateOrgForm({
  onSubmit,
  pending,
}: {
  onSubmit: (body: { name: string; state_code: string; contact_email: string; max_chatbots: number }) => void;
  pending: boolean;
}) {
  const [name, setName] = useState('');
  const [stateCode, setStateCode] = useState('');
  const [contactEmail, setContactEmail] = useState('');
  const [maxChatbots, setMaxChatbots] = useState(5);

  return (
    <Card>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit({ name, state_code: stateCode, contact_email: contactEmail, max_chatbots: maxChatbots });
        }}
        className="grid grid-cols-1 gap-3 sm:grid-cols-4"
      >
        <input
          required
          placeholder="Organization name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <input
          required
          placeholder="State code (e.g. NG-LA)"
          value={stateCode}
          onChange={(e) => setStateCode(e.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <input
          required
          type="email"
          placeholder="Contact email"
          value={contactEmail}
          onChange={(e) => setContactEmail(e.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <input
          required
          type="number"
          min={1}
          max={50}
          value={maxChatbots}
          onChange={(e) => setMaxChatbots(Number(e.target.value))}
          className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <div className="sm:col-span-4">
          <Button type="submit" disabled={pending}>
            {pending ? 'Creating…' : 'Create organization'}
          </Button>
        </div>
      </form>
    </Card>
  );
}
