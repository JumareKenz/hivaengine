import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import type { ServicesOverview } from '../api/types';
import { Card, PageHeader, Badge, Button, Spinner, ErrorNote } from '../components/ui';

export default function Services() {
  const queryClient = useQueryClient();
  const [restarting, setRestarting] = useState<string | null>(null);

  const services = useQuery({
    queryKey: ['services'],
    queryFn: () => api.get<ServicesOverview>('/services').then((r) => r.data),
    refetchInterval: 20_000,
  });

  const restart = useMutation({
    mutationFn: (name: string) => api.post(`/services/${name}/restart`, { confirm: true, reason: 'Manual restart from admin dashboard' }),
    onMutate: (name) => setRestarting(name),
    onSettled: () => {
      setRestarting(null);
      void queryClient.invalidateQueries({ queryKey: ['services'] });
    },
  });

  if (services.isLoading) return <Spinner />;
  if (services.isError || !services.data) return <ErrorNote message="Failed to load service status." />;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Services"
        description={`${services.data.healthy_count} / ${services.data.total_count} healthy · auto-refreshes every 20s`}
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {services.data.services.map((svc) => {
          const isDocker = svc.systemd_state === 'n/a';
          return (
            <Card key={svc.name}>
              <div className="flex items-start justify-between">
                <div>
                  <div className="font-medium text-slate-900">{svc.display_name}</div>
                  <div className="text-xs text-slate-400">
                    {svc.name}
                    {svc.port ? ` · port ${svc.port}` : ''}
                  </div>
                </div>
                <Badge tone={svc.http_healthy ? 'good' : 'bad'}>{svc.http_healthy ? 'Healthy' : 'Down'}</Badge>
              </div>

              <dl className="mt-3 space-y-1 text-xs text-slate-500">
                <Row label="systemd" value={isDocker ? 'docker container' : `${svc.systemd_state} / ${svc.systemd_sub_state}`} />
                {svc.port > 0 && (
                  <Row label="HTTP status" value={svc.http_status_code ? String(svc.http_status_code) : 'unreachable'} />
                )}
                {svc.port === 0 && <Row label="Health signal" value="systemd state only (no HTTP endpoint)" />}
                {svc.memory_mb !== null && <Row label="Memory" value={`${svc.memory_mb.toFixed(1)} MB`} />}
                {svc.uptime_seconds !== null && <Row label="Uptime" value={formatUptime(svc.uptime_seconds)} />}
              </dl>

              {!isDocker && (
                <div className="mt-3">
                  <Button
                    variant="secondary"
                    disabled={restarting === svc.name}
                    onClick={() => {
                      if (window.confirm(`Restart ${svc.display_name}? This briefly interrupts the service.`)) {
                        restart.mutate(svc.name);
                      }
                    }}
                  >
                    {restarting === svc.name ? 'Restarting…' : 'Restart'}
                  </Button>
                </div>
              )}
            </Card>
          );
        })}
      </div>
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between">
      <dt>{label}</dt>
      <dd className="font-medium text-slate-700">{value}</dd>
    </div>
  );
}

function formatUptime(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}
