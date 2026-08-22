import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import type { PlatformSetting } from '../api/types';
import { Card, PageHeader, Button, Spinner, ErrorNote } from '../components/ui';

interface SettingsListResponse {
  settings: PlatformSetting[];
  total: number;
}

const GROUP_LABELS: Record<string, string> = {
  billing: 'Billing',
  llm: 'Language models',
  rag: 'Retrieval (RAG)',
  platform: 'Platform',
};

export default function Settings() {
  const queryClient = useQueryClient();
  const [drafts, setDrafts] = useState<Record<string, string>>({});

  const settings = useQuery({
    queryKey: ['settings'],
    queryFn: () => api.get<SettingsListResponse>('/settings').then((r) => r.data),
  });

  const save = useMutation({
    mutationFn: ({ key, value, valueType }: { key: string; value: string; valueType: string }) =>
      api.put(`/settings/${key}`, { value: coerce(value, valueType), value_type: valueType }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['settings'] }),
  });

  if (settings.isLoading) return <Spinner />;
  if (settings.isError || !settings.data) return <ErrorNote message="Failed to load settings." />;

  const groups = new Map<string, PlatformSetting[]>();
  for (const s of settings.data.settings) {
    const group = s.key.split('.')[0] ?? 'other';
    groups.set(group, [...(groups.get(group) ?? []), s]);
  }

  return (
    <div className="space-y-6">
      <PageHeader title="Platform Settings" description="Global configuration, applied live." />

      {[...groups.entries()].map(([group, items]) => (
        <Card key={group}>
          <h2 className="mb-4 font-medium text-slate-800">{GROUP_LABELS[group] ?? group}</h2>
          <div className="divide-y divide-slate-100">
            {items.map((s) => {
              const draft = drafts[s.key] ?? s.value;
              const dirty = draft !== s.value;
              return (
                <div key={s.id} className="flex flex-wrap items-center gap-3 py-3">
                  <div className="min-w-[220px] flex-1">
                    <div className="font-mono text-xs text-slate-700">{s.key}</div>
                    {s.description && <div className="mt-0.5 text-xs text-slate-400">{s.description}</div>}
                  </div>
                  <input
                    value={draft}
                    onChange={(e) => setDrafts((d) => ({ ...d, [s.key]: e.target.value }))}
                    className="w-48 rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                  />
                  {dirty && (
                    <Button onClick={() => save.mutate({ key: s.key, value: draft, valueType: s.value_type })} disabled={save.isPending}>
                      Save
                    </Button>
                  )}
                </div>
              );
            })}
          </div>
        </Card>
      ))}
    </div>
  );
}

function coerce(value: string, valueType: string): string | number | boolean {
  if (valueType === 'number') return Number(value);
  if (valueType === 'boolean') return value === 'true';
  return value;
}
