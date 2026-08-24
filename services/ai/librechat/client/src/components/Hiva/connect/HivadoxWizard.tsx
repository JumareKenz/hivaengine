import { useState } from 'react';
import axios from 'axios';
import { Users } from 'lucide-react';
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
import type { AccountResult, HivadoxChatbotResult, ConnectionResult } from './shared';

async function createAssistant(orgName: string, name: string, description: string, setupToken: string) {
  const { data: account } = await axios.post<AccountResult>('/api/hiva/setup/account/chatbot_platform', {
    setup_token: setupToken,
    org_name: orgName,
  });
  const { data: chatbot } = await axios.post<HivadoxChatbotResult>('/api/hiva/setup/hivadox/chatbot', {
    setup_token: setupToken,
    api_key: account.api_key,
    name,
    description: description || undefined,
  });
  return { account, chatbot };
}

function HivadoxWizard({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const { saveUserKey } = useUserKey('Hiva Assistant');
  const defaultOrgName = useDefaultOrgName();

  const [step, setStep] = useState(0);
  const [orgName, setOrgName] = useState(defaultOrgName);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [created, setCreated] = useState<{ account: AccountResult; chatbot: HivadoxChatbotResult } | null>(null);
  const [result, setResult] = useState<ConnectionResult | null>(null);

  const create = useMutation({
    mutationFn: () => createAssistant(orgName, name, description, setupToken),
    onSuccess: (data) => {
      // Chatting itself needs no key (the slug alone selects the org's assistant) — this is
      // for listing/managing assistants (Settings > Create Assistant's dynamic model fetch)
      // and the Marketplace's "already connected" check (useUserKey('Hiva Assistant')).
      saveUserKey(JSON.stringify({ apiKey: data.account.api_key }), null);
      setCreated(data);
      setStep(2);
    },
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_chatbot_error')), status: 'error' }),
  });

  const uploadDocument = useMutation({
    mutationFn: async () => {
      if (!created || !file) throw new Error('missing prerequisites');
      const form = new FormData();
      form.append('setup_token', setupToken);
      form.append('api_key', created.account.api_key);
      form.append('chatbot_id', created.chatbot.chatbot_id);
      form.append('file', file);
      const { data } = await axios.post<ConnectionResult>('/api/hiva/setup/hivadox/documents', form);
      return data;
    },
    onSuccess: (data) => {
      setResult(data);
      setStep(3);
    },
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_upload_error')), status: 'error' }),
  });

  const steps = [
    localize('com_hiva_connect_step_overview'),
    localize('com_hiva_connect_step_create'),
    localize('com_hiva_connect_step_upload'),
    localize('com_hiva_connect_step_done'),
  ];

  return (
    <StepWizard steps={steps} currentStep={step}>
      {step === 0 && (
        <FeatureIntro
          icon={Users}
          title="Hiva Assistant"
          costLabel={localize('com_hiva_market_assistant_cost')}
          description={localize('com_hiva_connect_hivadox_description')}
          features={[
            localize('com_hiva_connect_hivadox_feature_1'),
            localize('com_hiva_connect_hivadox_feature_2'),
            localize('com_hiva_connect_hivadox_feature_3'),
          ]}
          onStart={() => setStep(1)}
        />
      )}
      {step === 1 && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hivadox-org-name">{localize('com_hiva_connect_org_name_label')}</Label>
            <Input id="hivadox-org-name" value={orgName} onChange={(e) => setOrgName(e.target.value)} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hivadox-name">{localize('com_hiva_assistant_name_label')}</Label>
            <Input id="hivadox-name" value={name} onChange={(e) => setName(e.target.value)} placeholder={localize('com_hiva_assistant_name_placeholder')} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hivadox-description">{localize('com_hiva_assistant_instructions_label')}</Label>
            <Input
              id="hivadox-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={localize('com_hiva_assistant_instructions_placeholder')}
            />
          </div>
          <Button
            type="button"
            disabled={!orgName.trim() || !name.trim() || create.isLoading}
            onClick={() => create.mutate()}
            className="mt-1 self-start"
          >
            {create.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_create_chatbot')}
          </Button>
        </div>
      )}
      {step === 2 && (
        <div className="flex flex-col gap-3">
          <p className="text-sm text-text-secondary">{localize('com_hiva_connect_upload_intro')}</p>
          <input type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} accept=".pdf,.docx,.txt,.md" />
          <Button
            type="button"
            disabled={!file || uploadDocument.isLoading}
            onClick={() => uploadDocument.mutate()}
            className="mt-1 self-start"
          >
            {uploadDocument.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_upload_button')}
          </Button>
        </div>
      )}
      {step === 3 && result && created && (
        <ResultBlock note={`${result.usage_note} ${created.chatbot.public_chat_url}`} curlExample={result.curl_example} />
      )}
    </StepWizard>
  );
}

export default HivadoxWizard;
