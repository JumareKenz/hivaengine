import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Building2, Bot, MessagesSquare, Mail, DollarSign, TrendingUp, Zap, BellRing } from 'lucide-react';
import { api } from '../api/client';
import type { OverviewStats, ServicesOverview, BillingOverview, Paginated, Alert } from '../api/types';
import { Card, PageHeader, StatCard, Badge, Spinner, ErrorNote } from '../components/ui';

export default function Overview() {
  const stats = useQuery({
    queryKey: ['analytics-overview', 30],
    queryFn: () => api.get<OverviewStats>('/analytics/overview', { params: { days: 30 } }).then((r) => r.data),
  });
  const services = useQuery({
    queryKey: ['services'],
    queryFn: () => api.get<ServicesOverview>('/services').then((r) => r.data),
    refetchInterval: 30_000,
  });
  const billing = useQuery({
    queryKey: ['billing-overview', 30],
    queryFn: () => api.get<BillingOverview>('/billing/overview', { params: { days: 30 } }).then((r) => r.data),
  });
  const openAlerts = useQuery({
    queryKey: ['alerts', false, 'overview'],
    queryFn: () => api.get<Paginated<Alert>>('/alerts', { params: { is_resolved: false, page_size: 5 } }).then((r) => r.data),
    refetchInterval: 60_000,
  });

  if (stats.isLoading || services.isLoading || billing.isLoading) return <Spinner />;
  if (stats.isError || services.isError || billing.isError) return <ErrorNote message="Failed to load overview data." />;

  const s = stats.data!;
  const svc = services.data!;
  const b = billing.data!;
  const unhealthy = svc.services.filter((x) => !x.http_healthy || (x.systemd_state !== 'active' && x.systemd_state !== 'n/a'));

  return (
    <div className="space-y-6">
      <PageHeader title="Platform Overview" description="Last 30 days, refreshed live from production data." />

      {openAlerts.data && openAlerts.data.total > 0 && (
        <Card className="border-rose-200 bg-rose-50">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <BellRing className="size-4 text-rose-600" />
              <span className="font-medium text-slate-800">
                {openAlerts.data.total} open alert{openAlerts.data.total === 1 ? '' : 's'}
              </span>
              <span className="truncate text-sm text-slate-500">— {openAlerts.data.items[0]?.title}</span>
            </div>
            <Link to="/alerts" className="text-sm font-medium text-brand-600 hover:underline">
              View alerts →
            </Link>
          </div>
        </Card>
      )}

      <Card className={svc.all_healthy ? 'border-brand-200 bg-brand-50' : 'border-amber-200 bg-amber-50'}>
        <div className="flex items-center justify-between">
          <div>
            <div className="font-medium text-slate-800">
              {svc.all_healthy ? 'All services healthy' : `${unhealthy.length} service(s) need attention`}
            </div>
            <div className="text-sm text-slate-500">
              {svc.healthy_count} / {svc.total_count} services reporting healthy
            </div>
          </div>
          <Link to="/services" className="text-sm font-medium text-brand-600 hover:underline">
            View services →
          </Link>
        </div>
      </Card>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard label="Organizations" value={s.total_organizations} sub={`${s.active_organizations} active`} icon={<Building2 className="size-4" />} />
        <StatCard label="Chatbots" value={s.total_chatbots} sub={`${s.active_chatbots} active`} icon={<Bot className="size-4" />} />
        <StatCard label="Conversations (30d)" value={s.total_conversations.toLocaleString()} icon={<MessagesSquare className="size-4" />} />
        <StatCard label="Messages (30d)" value={s.total_messages.toLocaleString()} icon={<Mail className="size-4" />} />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <StatCard
          label="Revenue (30d, real)"
          value={`$${b.revenue_usd.toFixed(2)}`}
          sub={`${b.hius_sold.toLocaleString()} HIU sold`}
          icon={<DollarSign className="size-4" />}
        />
        <StatCard
          label="Estimated margin (30d)"
          value={`$${b.estimated_margin_usd.toFixed(2)}`}
          tone={b.estimated_margin_usd >= 0 ? 'good' : 'bad'}
          sub={b.estimated_margin_pct !== null ? `${b.estimated_margin_pct}% margin (estimated)` : 'no revenue yet'}
          icon={<TrendingUp className="size-4" />}
        />
        <StatCard
          label="HIU consumed (30d)"
          value={b.hius_consumed.toLocaleString()}
          sub={`est. cost $${b.estimated_cost_usd.toFixed(2)}`}
          icon={<Zap className="size-4" />}
        />
      </div>

      <Card>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-medium text-slate-800">Service health snapshot</h2>
          <Link to="/services" className="text-sm text-brand-600 hover:underline">
            Manage →
          </Link>
        </div>
        <div className="flex flex-wrap gap-2">
          {svc.services.map((svcItem) => (
            <Badge key={svcItem.name} tone={svcItem.http_healthy ? 'good' : 'bad'}>
              {svcItem.display_name}
            </Badge>
          ))}
        </div>
      </Card>
    </div>
  );
}
