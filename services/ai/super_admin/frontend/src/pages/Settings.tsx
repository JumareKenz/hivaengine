import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import type { PlatformSetting } from '../api/types';
import { Card, Table, Button, Spinner, ErrorNote } from '../components/ui';

interface SettingsListResponse {
  settings: PlatformSetting[];
  total: number;
}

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

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Platform Settings</h1>
        <p className="text-sm text-slate-500">Global configuration, applied live.</p>
      </div>

      <Card>
        <Table>
          <thead className="bg-slate-50 text-xs uppercase text-slate-500">
            <tr>
              <th className="px-4 py-2">Key</th>
              <th className="px-4 py-2">Value</th>
              <th className="px-4 py-2">Description</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {settings.data.settings.map((s) => {
              const draft = drafts[s.key] ?? s.value;
              const dirty = draft !== s.value;
              return (
                <tr key={s.id}>
                  <td className="px-4 py-2 font-mono text-xs text-slate-700">{s.key}</td>
                  <td className="px-4 py-2">
                    <input
                      value={draft}
                      onChange={(e) => setDrafts((d) => ({ ...d, [s.key]: e.target.value }))}
                      className="w-40 rounded-lg border border-slate-300 px-2 py-1 text-sm"
                    />
                  </td>
                  <td className="max-w-sm px-4 py-2 text-xs text-slate-500">{s.description}</td>
                  <td className="px-4 py-2">
                    {dirty && (
                      <Button
                        onClick={() => save.mutate({ key: s.key, value: draft, valueType: s.value_type })}
                        disabled={save.isPending}
                      >
                        Save
                      </Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      </Card>
    </div>
  );
}

function coerce(value: string, valueType: string): string | number | boolean {
  if (valueType === 'number') return Number(value);
  if (valueType === 'boolean') return value === 'true';
  return value;
}
