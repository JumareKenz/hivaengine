import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import axios from 'axios';
import { Check } from 'lucide-react';
import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';
import { Button } from '@librechat/client';
import { useAuthContext } from '~/hooks/AuthContext';
import { useLocalize } from '~/hooks';
import { cn } from '~/utils';

export interface ApiErrorBody {
  error: string;
}

export function errorMessage(error: unknown, fallback: string): string {
  return axios.isAxiosError<ApiErrorBody>(error) && error.response?.data?.error
    ? error.response.data.error
    : fallback;
}

export interface AccountResult {
  org_id: string;
  api_key: string;
  usage_note: string;
}

export interface ConnectionResult {
  connection_id: string;
  status: string;
  usage_note: string;
  curl_example: string;
}

export interface HivadoxChatbotResult {
  chatbot_id: string;
  slug: string;
  public_chat_url: string;
}

interface SetupTokenResult {
  setup_token: string;
  email: string;
}

/**
 * Replaces the old email-entry + OTP steps: the caller already has a real, authenticated
 * LibreChat session (api/server/routes/hiva.js's requireJwtAuth already ran), so this just
 * asks the server to sign a setup_token for that session's own, already-verified email —
 * nothing for the user to type or re-verify. See setup/token in hiva.js and
 * app/setup/router.py's /v1/setup/token for the server side.
 */
export function useSetupSession() {
  const { data, isLoading, isError, refetch } = useQuery<SetupTokenResult>({
    queryKey: ['hivaSetupToken'],
    queryFn: async () => {
      const { data } = await axios.post<SetupTokenResult>('/api/hiva/setup/token');
      return data;
    },
    staleTime: 1000 * 60 * 30,
    retry: 1,
  });
  return {
    setupToken: data?.setup_token ?? null,
    email: data?.email ?? null,
    isLoading,
    isError,
    retry: refetch,
  };
}

/** A sensible, editable default so the user isn't asked to type an org name from scratch —
 * their account name is already known from LibreChat signup. */
export function useDefaultOrgName(): string {
  const localize = useLocalize();
  const { user } = useAuthContext();
  const name = user?.name?.trim() || user?.username?.trim();
  return name ? localize('com_hiva_connect_org_name_default', { 0: name }) : '';
}

/**
 * `askExternal` gates the curl example behind an explicit yes/no ("do you want to call this
 * from your own app?") rather than always dumping technical details on someone who just wants
 * to chat — pass false for products with no other way to use them (HivaTrace, not reachable
 * from chat at all), where showing it unconditionally is the only sensible option.
 */
export function ResultBlock({
  note,
  curlExample,
  askExternal = true,
}: {
  note: string;
  curlExample?: string;
  askExternal?: boolean;
}) {
  const localize = useLocalize();
  const [externalChoice, setExternalChoice] = useState<'yes' | 'no' | null>(askExternal ? null : 'yes');

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-start gap-2 rounded-lg border border-border-light bg-surface-secondary p-3 text-sm text-text-primary">
        <Check className="mt-0.5 size-4 shrink-0 text-[hsl(var(--primary))]" aria-hidden="true" />
        <p>{note}</p>
      </div>
      {curlExample && externalChoice === null && (
        <div className="flex flex-col gap-2">
          <p className="text-sm text-text-secondary">{localize('com_hiva_connect_external_prompt')}</p>
          <div className="flex gap-2">
            <Button type="button" onClick={() => setExternalChoice('yes')}>
              {localize('com_ui_yes')}
            </Button>
            <Button type="button" variant="outline" onClick={() => setExternalChoice('no')}>
              {localize('com_ui_no')}
            </Button>
          </div>
        </div>
      )}
      {curlExample && externalChoice === 'yes' && (
        <div className="flex flex-col gap-1">
          <span className="text-xs font-medium text-text-tertiary">
            {localize('com_hiva_connect_try_it_label')}
          </span>
          <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded-lg bg-surface-secondary p-2.5 text-[11px] text-text-secondary">
            {curlExample}
          </pre>
        </div>
      )}
    </div>
  );
}

export function StepWizard({
  steps,
  currentStep,
  children,
}: {
  steps: string[];
  currentStep: number;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-5">
      <div className="flex items-center">
        {steps.map((label, i) => (
          <div key={label} className={cn('flex items-center', i < steps.length - 1 && 'flex-1')}>
            <div className="flex flex-col items-center gap-1">
              <div
                className={cn(
                  'flex size-6 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold transition-colors',
                  i < currentStep && 'bg-[hsl(var(--primary))] text-white',
                  i === currentStep && 'border-2 border-[hsl(var(--primary))] text-[hsl(var(--primary))]',
                  i > currentStep && 'border border-border-light text-text-tertiary',
                )}
              >
                {i < currentStep ? <Check className="size-3.5" aria-hidden="true" /> : i + 1}
              </div>
              <span
                className={cn(
                  'max-w-[5.5rem] truncate text-center text-[11px] font-medium',
                  i <= currentStep ? 'text-text-primary' : 'text-text-tertiary',
                )}
              >
                {label}
              </span>
            </div>
            {i < steps.length - 1 && (
              <div
                className={cn(
                  'mx-1 mb-4 h-px flex-1 transition-colors',
                  i < currentStep ? 'bg-[hsl(var(--primary))]' : 'bg-border-light',
                )}
              />
            )}
          </div>
        ))}
      </div>
      {children}
    </div>
  );
}

export function FeatureIntro({
  icon: Icon,
  title,
  costLabel,
  description,
  features,
  onStart,
}: {
  icon: LucideIcon;
  title: string;
  costLabel?: string;
  description: string;
  features: string[];
  onStart: () => void;
}) {
  const localize = useLocalize();
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-[hsl(var(--primary)/0.12)] text-[hsl(var(--primary))]">
          <Icon className="size-5" aria-hidden="true" />
        </div>
        <div>
          <h3 className="font-semibold text-text-primary">{title}</h3>
          {costLabel && <p className="text-xs font-medium text-text-tertiary">{costLabel}</p>}
        </div>
      </div>
      <p className="text-sm text-text-secondary">{description}</p>
      <ul className="flex flex-col gap-1.5">
        {features.map((feature) => (
          <li key={feature} className="flex items-start gap-2 text-sm text-text-secondary">
            <Check className="mt-0.5 size-4 shrink-0 text-[hsl(var(--primary))]" aria-hidden="true" />
            <span>{feature}</span>
          </li>
        ))}
      </ul>
      <Button type="button" onClick={onStart} className="self-start">
        {localize('com_hiva_connect_get_started')}
      </Button>
    </div>
  );
}
