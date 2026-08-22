import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import type { Paginated, AuditLogEntry } from '../api/types';
import { Card, Table, Badge, Button, Spinner, ErrorNote } from '../components/ui';

export default function AuditLog() {
  const [page, setPage] = useState(1);
  const [action, setAction] = useState('');

  const logs = useQuery({
    queryKey: ['audit', page, action],
    queryFn: () =>
      api
        .get<Paginated<AuditLogEntry>>('/audit', { params: { page, page_size: 30, action: action || undefined } })
        .then((r) => r.data),
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Audit Log</h1>
        <p className="text-sm text-slate-500">Every mutating super admin action, immutably recorded.</p>
      </div>

      <Card>
        <input
          value={action}
          onChange={(e) => {
            setAction(e.target.value);
            setPage(1);
          }}
          placeholder="Filter by action (e.g. CREDIT_HIU, CREATE_ORG)…"
          className="mb-4 w-full max-w-sm rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />

        {logs.isLoading && <Spinner />}
        {logs.isError && <ErrorNote message="Failed to load audit log." />}
        {logs.data && (
          <>
            <Table>
              <thead className="bg-slate-50 text-xs uppercase text-slate-500">
                <tr>
                  <th className="px-4 py-2">When</th>
                  <th className="px-4 py-2">Admin</th>
                  <th className="px-4 py-2">Action</th>
                  <th className="px-4 py-2">Resource</th>
                  <th className="px-4 py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {logs.data.items.map((entry) => (
                  <tr key={entry.id}>
                    <td className="px-4 py-2 text-slate-500">{new Date(entry.created_at).toLocaleString()}</td>
                    <td className="px-4 py-2 text-slate-700">{entry.admin_email}</td>
                    <td className="px-4 py-2 font-medium text-slate-800">{entry.action}</td>
                    <td className="px-4 py-2 text-slate-500">
                      {entry.resource_type}
                      {entry.resource_id ? ` #${entry.resource_id.slice(0, 8)}` : ''}
                    </td>
                    <td className="px-4 py-2">
                      <Badge tone={entry.success ? 'good' : 'bad'}>{entry.success ? 'OK' : 'Failed'}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="mt-4 flex items-center justify-between text-sm text-slate-500">
              <span>
                Page {logs.data.page} of {logs.data.pages} ({logs.data.total} total)
              </span>
              <div className="flex gap-2">
                <Button variant="secondary" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                  Previous
                </Button>
                <Button variant="secondary" disabled={page >= logs.data.pages} onClick={() => setPage((p) => p + 1)}>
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
