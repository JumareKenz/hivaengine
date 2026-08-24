import { useState } from 'react';
import axios from 'axios';
import { Activity } from 'lucide-react';
import { useMutation } from '@tanstack/react-query';
import { Button, Input, Label, Spinner, useToastContext } from '@librechat/client';
import useUserKey from '~/hooks/Input/useUserKey';
import { useLocalize } from '~/hooks';
import {
  errorMessage,
  useDefaultOrgName,
  FeatureIntro,
  StepWizard,
  ResultBlock,
} from './shared';
import type { AccountResult, ConnectionResult } from './shared';

async function connectDhis2(orgName: string, form: Record<string, string>, setupToken: string) {
  const { data: account } = await axios.post<AccountResult>('/api/hiva/setup/account/admin_chat', {
    setup_token: setupToken,
    org_name: orgName,
  });
  const { data: connection } = await axios.post<ConnectionResult>('/api/hiva/setup/dhis2/connection', {
    setup_token: setupToken,
    api_key: account.api_key,
    ...form,
  });
  return { account, connection };
}

function Dhis2Wizard({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const { saveUserKey } = useUserKey('DHIS2 Intelligence');
  const defaultOrgName = useDefaultOrgName();

  const [step, setStep] = useState(0);
  const [orgName, setOrgName] = useState(defaultOrgName);
  const [form, setForm] = useState({ display_name: '', dhis2_url: '', username: '', password: '' });
  const [result, setResult] = useState<{ account: AccountResult; connection: ConnectionResult } | null>(null);

  const connect = useMutation({
    mutationFn: () => connectDhis2(orgName, form, setupToken),
    onSuccess: (data) => {
      // See HivaLinkWizard.tsx's identical call for why this must be JSON-encoded, not raw.
      saveUserKey(JSON.stringify({ apiKey: data.account.api_key }), null);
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
          icon={Activity}
          title="DHIS2 Intelligence"
          costLabel={localize('com_hiva_market_dhis2_cost')}
          description={localize('com_hiva_connect_dhis2_description')}
          features={[
            localize('com_hiva_connect_dhis2_feature_1'),
            localize('com_hiva_connect_dhis2_feature_2'),
            localize('com_hiva_connect_dhis2_feature_3'),
          ]}
          onStart={() => setStep(1)}
        />
      )}
      {step === 1 && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="dhis2-org-name">{localize('com_hiva_connect_org_name_label')}</Label>
            <Input id="dhis2-org-name" value={orgName} onChange={(e) => setOrgName(e.target.value)} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="dhis2-display-name">{localize('com_hiva_connect_display_name_label')}</Label>
            <Input
              id="dhis2-display-name"
              value={form.display_name}
              onChange={(e) => setForm({ ...form, display_name: e.target.value })}
              placeholder={localize('com_hiva_connect_display_name_placeholder')}
            />
          </div>
          <Input value={form.dhis2_url} onChange={(e) => setForm({ ...form, dhis2_url: e.target.value })} placeholder="https://your-instance.dhis2.org" />
          <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder={localize('com_hiva_connect_username_placeholder')} />
          <Input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder={localize('com_hiva_connect_password_placeholder')} />
          <Button
            type="button"
            disabled={!orgName.trim() || !form.dhis2_url || connect.isLoading}
            onClick={() => connect.mutate()}
            className="mt-1 self-start"
          >
            {connect.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_connect_button')}
          </Button>
        </div>
      )}
      {step === 2 && result && (
        <ResultBlock note={result.connection.usage_note} curlExample={result.connection.curl_example} />
      )}
    </StepWizard>
  );
}

export default Dhis2Wizard;
