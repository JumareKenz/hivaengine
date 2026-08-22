import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import type { CapabilityStats, AnswerQualityStats, HivaAskStats } from '../api/types';
import { Card, PageHeader, Badge, Spinner, ErrorNote, InfoNote } from '../components/ui';

export default function Capabilities() {
  const [days, setDays] = useState(30);

  const capabilities = useQuery({
    queryKey: ['billing-by-capability', days],
    queryFn: () => api.get<CapabilityStats[]>('/billing/by-capability', { params: { days, top_n: 5 } }).then((r) => r.data),
  });
  const quality = useQuery({
    queryKey: ['answer-quality', days],
    queryFn: () => api.get<AnswerQualityStats>('/billing/answer-quality', { params: { days } }).then((r) => r.data),
  });
  const hivaAsk = useQuery({
    queryKey: ['hiva-ask-stats', days],
    queryFn: () => api.get<HivaAskStats>('/monitoring/hiva-ask', { params: { days } }).then((r) => r.data),
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Capabilities"
        description="Usage, spend, and answer quality per product — HivaLink, DHIS2, Hivadox, HivaTrace, Hiva Assistant."
        action={
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm">
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
        }
      />

      <Card>
        <h2 className="mb-3 font-medium text-slate-800">Is Hiva giving the right answer?</h2>
        {quality.isLoading && <Spinner />}
        {quality.isError && <ErrorNote message="Failed to load answer-quality data." />}
        {quality.data && (
          <>
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              <Stat
                label="Avg RAG confidence"
                value={quality.data.avg_confidence_score !== null ? quality.data.avg_confidence_score.toFixed(2) : '—'}
              />
              <Stat
                label="Grounded in real content"
                value={quality.data.grounded_pct !== null ? `${quality.data.grounded_pct}%` : '—'}
              />
              <Stat
                label="Avg satisfaction (1-5)"
                value={quality.data.avg_satisfaction_rating !== null ? quality.data.avg_satisfaction_rating.toFixed(1) : '—'}
              />
              <Stat
                label="Messages scored"
                value={`${quality.data.scored_message_count} / ${quality.data.total_message_count}`}
              />
            </div>
            <div className="mt-3">
              <InfoNote message={quality.data.note} />
            </div>
          </>
        )}
      </Card>

      {capabilities.isLoading && <Spinner />}
      {capabilities.isError && <ErrorNote message="Failed to load capability breakdown." />}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {capabilities.data?.map((cap) => (
          <Card key={cap.scope}>
            <div className="flex items-center justify-between">
              <h3 className="font-semibold text-slate-900">{cap.display_name}</h3>
              <Badge tone="gold">{cap.distinct_orgs} org{cap.distinct_orgs === 1 ? '' : 's'}</Badge>
            </div>
            <div className="mt-2 flex gap-6 text-sm">
              <div>
                <div className="text-xs text-slate-500">HIU consumed</div>
                <div className="text-lg font-semibold tabular-nums text-slate-900">{cap.hius_consumed.toLocaleString()}</div>
              </div>
              <div>
                <div className="text-xs text-slate-500">Estimated spend</div>
                <div className="text-lg font-semibold tabular-nums text-slate-900">${cap.estimated_spend_usd.toFixed(2)}</div>
              </div>
            </div>

            {cap.top_orgs.length > 0 ? (
              <div className="mt-4">
                <div className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-400">Top users</div>
                <div className="space-y-1.5">
                  {cap.top_orgs.map((org, i) => (
                    <div key={org.org_id} className="flex items-center justify-between text-sm">
                      <Link to={`/organizations/${org.org_id}`} className="truncate text-brand-700 hover:underline">
                        {i + 1}. {org.org_name}
                      </Link>
                      <span className="shrink-0 tabular-nums text-slate-500">
                        {org.hius_consumed} HIU · ${org.estimated_spend_usd.toFixed(2)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <p className="mt-4 text-sm text-slate-400">No usage in this period.</p>
            )}
          </Card>
        ))}
      </div>

      <Card>
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-slate-900">Hiva Ask (concierge chat)</h3>
          <Badge tone="neutral">not HIU-metered</Badge>
        </div>
        <p className="mt-1 text-xs text-slate-400">
          Lives in ask.hiva.chat's own datastore (LibreChat's Mongo), not this database — usage isn't part of the HIU ledger above.
        </p>
        {hivaAsk.isLoading && <Spinner />}
        {hivaAsk.data && (
          <>
            <div className="mt-3 grid grid-cols-2 gap-4 sm:grid-cols-4">
              <Stat label="Conversations" value={hivaAsk.data.conversation_count} />
              <Stat label="Replies sent" value={hivaAsk.data.message_count} />
              <Stat
                label="Empty-reply rate"
                value={hivaAsk.data.empty_response_rate_pct !== null ? `${hivaAsk.data.empty_response_rate_pct}%` : '—'}
              />
              <Stat
                label="Avg reply length"
                value={hivaAsk.data.avg_response_chars !== null ? `${hivaAsk.data.avg_response_chars.toFixed(0)} chars` : '—'}
              />
            </div>
            <div className="mt-3">
              <InfoNote message={hivaAsk.data.note} />
            </div>
          </>
        )}
      </Card>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div>
      <div className="text-xs text-slate-500">{label}</div>
      <div className="text-xl font-semibold tabular-nums text-slate-900">{value}</div>
    </div>
  );
}
