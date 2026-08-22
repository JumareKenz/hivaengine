import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import type { Paginated, AuditLogEntry } from '../api/types';
import { Card, PageHeader, Table, Badge, Button, Spinner, ErrorNote } from '../components/ui';

export default function AuditLog() {
  const [page, setPage] = useState(1);
  const [action, setAction] = useState('');
  const [resourceType, setResourceType] = useState('');
  const [success, setSuccess] = useState('');
  const [fromDate, setFromDate] = useState('');
  const [toDate, setToDate] = useState('');

  const logs = useQuery({
    queryKey: ['audit', page, action, resourceType, success, fromDate, toDate],
    queryFn: () =>
      api
        .get<Paginated<AuditLogEntry>>('/audit', {
          params: {
            page,
            page_size: 30,
            action: action || undefined,
            resource_type: resourceType || undefined,
            success: success === '' ? undefined : success === 'true',
            from_date: fromDate ? new Date(fromDate).toISOString() : undefined,
            to_date: toDate ? new Date(toDate).toISOString() : undefined,
          },
        })
        .then((r) => r.data),
  });

  function resetPage<T>(setter: (v: T) => void) {
    return (v: T) => {
      setter(v);
      setPage(1);
    };
  }

  return (
    <div className="space-y-6">
      <PageHeader title="Audit Log" description="Every mutating super admin action, immutably recorded." />

      <Card>
        <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-5">
          <input
            value={action}
            onChange={(e) => resetPage(setAction)(e.target.value)}
            placeholder="Action (e.g. CREDIT_HIU)"
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
          <input
            value={resourceType}
            onChange={(e) => resetPage(setResourceType)(e.target.value)}
            placeholder="Resource type"
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
          <select value={success} onChange={(e) => resetPage(setSuccess)(e.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">
            <option value="">Any status</option>
            <option value="true">Succeeded</option>
            <option value="false">Failed</option>
          </select>
          <input type="date" value={fromDate} onChange={(e) => resetPage(setFromDate)(e.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm" />
          <input type="date" value={toDate} onChange={(e) => resetPage(setToDate)(e.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>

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
                  <tr key={entry.id} className="hover:bg-slate-50">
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
                {logs.data.items.length === 0 && (
                  <tr>
                    <td colSpan={5} className="px-4 py-6 text-center text-sm text-slate-400">
                      No matching audit entries.
                    </td>
                  </tr>
                )}
              </tbody>
            </Table>
            <div className="mt-4 flex items-center justify-between text-sm text-slate-500">
              <span>
                Page {logs.data.page} of {Math.max(1, logs.data.pages)} ({logs.data.total} total)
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
