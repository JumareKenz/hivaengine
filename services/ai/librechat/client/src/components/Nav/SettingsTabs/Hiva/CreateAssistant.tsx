import { useState } from 'react';
import axios from 'axios';
import { useMutation } from '@tanstack/react-query';
import { Button, Input, Label, Spinner, Textarea, useToastContext } from '@librechat/client';
import { useLocalize } from '~/hooks';

interface CreateAssistantResult {
  slug: string;
  name: string;
  model: string;
}

interface CreateAssistantError {
  error: string;
}

/**
 * Lets any user spin up a real Hiva Assistant (chatbot_platform's document-RAG, HIU-billed,
 * org-scoped chatbot product) for their own beneficiaries/staff — distinct from LibreChat's
 * native Agent builder, which creates a lighter-weight, LibreChat-only construct that never
 * touches chatbot_platform at all. See api/server/routes/hiva.js and packages/api/src/hiva
 * for the server side of this call.
 */
function CreateAssistant() {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const [name, setName] = useState('');
  const [instructions, setInstructions] = useState('');
  const [result, setResult] = useState<CreateAssistantResult | null>(null);

  const mutation = useMutation<CreateAssistantResult, unknown, void>({
    mutationFn: async () => {
      const { data } = await axios.post<CreateAssistantResult>('/api/hiva/assistants', {
        name,
        instructions: instructions || undefined,
      });
      return data;
    },
    onSuccess: (data) => {
      setResult(data);
      setName('');
      setInstructions('');
      showToast({ message: localize('com_hiva_assistant_create_success', { 0: data.name }) });
    },
    onError: (error) => {
      const message =
        axios.isAxiosError<CreateAssistantError>(error) && error.response?.data?.error
          ? error.response.data.error
          : localize('com_hiva_assistant_create_error');
      showToast({ message, status: 'error' });
    },
  });

  return (
    <div className="flex flex-col gap-3 text-sm text-text-primary">
      <p className="text-xs text-text-secondary">{localize('com_hiva_assistant_create_description')}</p>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="hiva-assistant-name">{localize('com_hiva_assistant_name_label')}</Label>
        <Input
          id="hiva-assistant-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={localize('com_hiva_assistant_name_placeholder')}
          maxLength={255}
        />
      </div>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="hiva-assistant-instructions">
          {localize('com_hiva_assistant_instructions_label')}
        </Label>
        <Textarea
          id="hiva-assistant-instructions"
          value={instructions}
          onChange={(e) => setInstructions(e.target.value)}
          placeholder={localize('com_hiva_assistant_instructions_placeholder')}
          rows={4}
        />
      </div>

      <Button
        type="button"
        disabled={!name.trim() || mutation.isLoading}
        onClick={() => mutation.mutate()}
        className="self-start"
      >
        {mutation.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_assistant_create_button')}
      </Button>

      {result && (
        <p className="rounded-lg border border-border-light bg-surface-secondary p-2.5 text-xs text-text-secondary">
          {localize('com_hiva_assistant_create_result', { 0: result.name, 1: result.model })}
        </p>
      )}
    </div>
  );
}

export default CreateAssistant;
