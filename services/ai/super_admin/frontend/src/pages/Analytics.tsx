import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import type { DailyStats, TopQuery, ResponseTimeStats, StateAnalytics } from '../api/types';
import { Card, Bar, Table, Spinner, ErrorNote } from '../components/ui';

export default function Analytics() {
  const [days, setDays] = useState(30);

  const daily = useQuery({
    queryKey: ['daily-stats', days],
    queryFn: () => api.get<DailyStats[]>('/analytics/queries/daily', { params: { days } }).then((r) => r.data),
  });
  const topQueries = useQuery({
    queryKey: ['top-queries', days],
    queryFn: () => api.get<TopQuery[]>('/analytics/top-queries', { params: { days, limit: 15 } }).then((r) => r.data),
  });
  const responseTimes = useQuery({
    queryKey: ['response-times', days],
    queryFn: () => api.get<ResponseTimeStats>('/analytics/response-times', { params: { days } }).then((r) => r.data),
  });
  const byState = useQuery({
    queryKey: ['by-state', days],
    queryFn: () => api.get<StateAnalytics[]>('/analytics/by-state', { params: { days } }).then((r) => r.data),
  });

  const maxConv = Math.max(1, ...(daily.data ?? []).map((d) => d.conversation_count));
  const maxStateConv = Math.max(1, ...(byState.data ?? []).map((s) => s.conversation_count));

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-slate-900">Analytics</h1>
          <p className="text-sm text-slate-500">Real usage across every registered chatbot.</p>
        </div>
        <select
          value={days}
          onChange={(e) => setDays(Number(e.target.value))}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
        >
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
        </select>
      </div>

      <Card>
        <h2 className="mb-3 font-medium text-slate-800">Conversations by day</h2>
        {daily.isLoading && <Spinner />}
        {daily.isError && <ErrorNote message="Failed to load daily stats." />}
        {daily.data && (
          <div className="space-y-2">
            {daily.data.slice(0, 20).map((d) => (
              <Bar key={d.date} label={d.date} value={d.conversation_count} max={maxConv} />
            ))}
            {daily.data.length === 0 && <p className="text-sm text-slate-500">No activity in this period.</p>}
          </div>
        )}
      </Card>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <h2 className="mb-3 font-medium text-slate-800">Response time</h2>
          {responseTimes.isLoading && <Spinner />}
          {responseTimes.data && (
            <dl className="space-y-2 text-sm">
              <Row label="Avg retrieval" value={fmtMs(responseTimes.data.avg_retrieval_ms)} />
              <Row label="Avg generation" value={fmtMs(responseTimes.data.avg_generation_ms)} />
              <Row label="P50 total" value={fmtMs(responseTimes.data.p50_total_ms)} />
              <Row label="P95 total" value={fmtMs(responseTimes.data.p95_total_ms)} />
              <Row label="Fast (<2s)" value={`${responseTimes.data.fast_responses_pct}%`} />
              <Row label="Slow (>5s)" value={`${responseTimes.data.slow_responses_pct}%`} />
            </dl>
          )}
        </Card>

        <Card>
          <h2 className="mb-3 font-medium text-slate-800">By state</h2>
          {byState.isLoading && <Spinner />}
          {byState.data && (
            <div className="space-y-2">
              {byState.data.slice(0, 10).map((s) => (
                <Bar key={s.state_code} label={s.state_code} value={s.conversation_count} max={maxStateConv} />
              ))}
            </div>
          )}
        </Card>
      </div>

      <Card>
        <h2 className="mb-3 font-medium text-slate-800">Top queries</h2>
        {topQueries.isLoading && <Spinner />}
        {topQueries.data && (
          <Table>
            <thead className="bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                <th className="px-4 py-2">Query</th>
                <th className="px-4 py-2">Count</th>
                <th className="px-4 py-2">Avg confidence</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {topQueries.data.map((q, i) => (
                <tr key={i}>
                  <td className="max-w-md truncate px-4 py-2 text-slate-700">{q.content}</td>
                  <td className="px-4 py-2 text-slate-600">{q.count}</td>
                  <td className="px-4 py-2 text-slate-600">{q.avg_confidence !== null ? q.avg_confidence.toFixed(2) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between border-b border-slate-100 py-1">
      <dt className="text-slate-500">{label}</dt>
      <dd className="font-medium text-slate-800">{value}</dd>
    </div>
  );
}

function fmtMs(v: number | null): string {
  return v !== null ? `${Math.round(v)} ms` : '—';
}
