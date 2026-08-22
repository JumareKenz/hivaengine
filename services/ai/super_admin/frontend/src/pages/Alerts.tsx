import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import type { Paginated, Alert, HealthCheckResult } from '../api/types';
import { Card, PageHeader, Badge, Button, Spinner, ErrorNote, InfoNote } from '../components/ui';

export default function Alerts() {
  const [showResolved, setShowResolved] = useState(false);
  const queryClient = useQueryClient();

  const alerts = useQuery({
    queryKey: ['alerts', showResolved],
    queryFn: () =>
      api
        .get<Paginated<Alert>>('/alerts', { params: { is_resolved: showResolved, page_size: 100 } })
        .then((r) => r.data),
  });

  const resolve = useMutation({
    mutationFn: (id: string) => api.patch(`/alerts/${id}/resolve`, { resolution_note: 'Resolved from admin dashboard' }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['alerts'] }),
  });

  const healthCheck = useMutation({
    mutationFn: () => api.post<HealthCheckResult>('/monitoring/health-check').then((r) => r.data),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['alerts'] }),
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Alerts"
        description="System health alerts — some created manually, others by the health check below."
        action={
          <div className="flex gap-2">
            <Button onClick={() => healthCheck.mutate()} disabled={healthCheck.isPending}>
              {healthCheck.isPending ? 'Checking…' : 'Run health check'}
            </Button>
            <Button variant="secondary" onClick={() => setShowResolved((v) => !v)}>
              {showResolved ? 'Show open' : 'Show resolved'}
            </Button>
          </div>
        }
      />

      {healthCheck.data && (
        <InfoNote
          message={
            healthCheck.data.healthy
              ? `Health check ran at ${new Date(healthCheck.data.checked_at).toLocaleTimeString()} — no issues found.`
              : `Health check ran at ${new Date(healthCheck.data.checked_at).toLocaleTimeString()} — ${healthCheck.data.findings.length} condition(s) found (new alerts created below where applicable).`
          }
        />
      )}
      {healthCheck.isError && <ErrorNote message="Health check failed to run." />}

      {alerts.isLoading && <Spinner />}
      {alerts.isError && <ErrorNote message="Failed to load alerts." />}
      {alerts.data && alerts.data.items.length === 0 && (
        <Card>
          <p className="text-sm text-slate-500">{showResolved ? 'No resolved alerts.' : 'No open alerts.'}</p>
        </Card>
      )}

      <div className="space-y-3">
        {alerts.data?.items.map((alert) => (
          <Card key={alert.id}>
            <div className="flex items-start justify-between gap-4">
              <div>
                <div className="flex items-center gap-2">
                  <Badge tone={alert.severity === 'critical' ? 'bad' : alert.severity === 'warning' ? 'warn' : 'neutral'}>
                    {alert.severity}
                  </Badge>
                  <span className="font-medium text-slate-800">{alert.title}</span>
                </div>
                <p className="mt-1 text-sm text-slate-500">{alert.message}</p>
                <p className="mt-1 text-xs text-slate-400">
                  {alert.service} · {new Date(alert.created_at).toLocaleString()}
                </p>
              </div>
              {!alert.is_resolved && (
                <Button variant="secondary" onClick={() => resolve.mutate(alert.id)} disabled={resolve.isPending}>
                  Resolve
                </Button>
              )}
            </div>
          </Card>
        ))}
      </div>
    </div>
  );
}
