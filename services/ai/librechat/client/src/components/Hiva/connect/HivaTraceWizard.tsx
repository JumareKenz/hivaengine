import { useState } from 'react';
import axios from 'axios';
import { ShieldCheck } from 'lucide-react';
import { useMutation } from '@tanstack/react-query';
import { Button, Input, Label, Spinner, useToastContext } from '@librechat/client';
import { useLocalize } from '~/hooks';
import {
  errorMessage,
  useDefaultOrgName,
  FeatureIntro,
  StepWizard,
  ResultBlock,
} from './shared';
import type { AccountResult, ConnectionResult } from './shared';

async function connectHivaTrace(orgName: string, form: Record<string, string>, setupToken: string) {
  const { data: account } = await axios.post<AccountResult>('/api/hiva/setup/account/chatbot_platform', {
    setup_token: setupToken,
    org_name: orgName,
  });
  const { data: connection } = await axios.post<ConnectionResult>('/api/hiva/setup/hivatrace/connection', {
    setup_token: setupToken,
    api_key: account.api_key,
    org_id: account.org_id,
    ...form,
    port: Number(form.port),
  });
  return { account, connection };
}

function HivaTraceWizard({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const defaultOrgName = useDefaultOrgName();

  const [step, setStep] = useState(0);
  const [orgName, setOrgName] = useState(defaultOrgName);
  const [form, setForm] = useState({
    display_name: '',
    db_type: 'mysql',
    host: '',
    port: '3306',
    database_name: '',
    username: '',
    password: '',
    ssl_mode: 'require',
  });
  const [result, setResult] = useState<{ account: AccountResult; connection: ConnectionResult } | null>(null);

  const connect = useMutation({
    mutationFn: () => connectHivaTrace(orgName, form, setupToken),
    onSuccess: (data) => {
      setResult(data);
      setStep(2);
    },
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_connection_error')), status: 'error' }),
  });

  const steps = [
    localize('com_hiva_connect_step_overview'),
    localize('com_hiva_connect_step_connect'),
    localize('com_hiva_connect_step_done'),
  ];

  return (
    <StepWizard steps={steps} currentStep={step}>
      {step === 0 && (
        <FeatureIntro
          icon={ShieldCheck}
          title={localize('com_hiva_market_hivatrace_title')}
          costLabel={localize('com_hiva_market_hivatrace_cost')}
          description={localize('com_hiva_market_hivatrace_description')}
          features={[
            localize('com_hiva_connect_hivatrace_feature_1'),
            localize('com_hiva_connect_hivatrace_feature_2'),
            localize('com_hiva_connect_hivatrace_feature_3'),
          ]}
          onStart={() => setStep(1)}
        />
      )}
      {step === 1 && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hivatrace-org-name">{localize('com_hiva_connect_org_name_label')}</Label>
            <Input id="hivatrace-org-name" value={orgName} onChange={(e) => setOrgName(e.target.value)} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hivatrace-display-name">{localize('com_hiva_connect_display_name_label')}</Label>
            <Input
              id="hivatrace-display-name"
              value={form.display_name}
              onChange={(e) => setForm({ ...form, display_name: e.target.value })}
              placeholder={localize('com_hiva_connect_display_name_placeholder')}
            />
          </div>
          <select
            aria-label={localize('com_hiva_connect_db_type_label')}
            className="rounded-lg border border-border-light bg-surface-primary px-2 py-1.5 text-sm"
            value={form.db_type}
            onChange={(e) => setForm({ ...form, db_type: e.target.value })}
          >
            <option value="mysql">MySQL</option>
            <option value="postgresql">PostgreSQL</option>
            <option value="mongodb">MongoDB</option>
          </select>
          <Input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder={localize('com_hiva_connect_host_placeholder')} />
          <Input value={form.port} onChange={(e) => setForm({ ...form, port: e.target.value })} placeholder="3306" />
          <Input value={form.database_name} onChange={(e) => setForm({ ...form, database_name: e.target.value })} placeholder={localize('com_hiva_connect_database_placeholder')} />
          <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder={localize('com_hiva_connect_username_placeholder')} />
          <Input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder={localize('com_hiva_connect_password_placeholder')} />
          <Button
            type="button"
            disabled={!orgName.trim() || !form.host || !form.database_name || connect.isLoading}
            onClick={() => connect.mutate()}
            className="mt-1 self-start"
          >
            {connect.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_connect_button')}
          </Button>
        </div>
      )}
      {step === 2 && result && (
        <ResultBlock note={result.connection.usage_note} curlExample={result.connection.curl_example} askExternal={false} />
      )}
    </StepWizard>
  );
}

export default HivaTraceWizard;
