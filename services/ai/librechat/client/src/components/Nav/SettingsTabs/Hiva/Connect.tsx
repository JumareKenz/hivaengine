import { useState } from 'react';
import axios from 'axios';
import { useMutation } from '@tanstack/react-query';
import { Button, Input, Label, Spinner, useToastContext } from '@librechat/client';
import useUserKey from '~/hooks/Input/useUserKey';
import { useLocalize } from '~/hooks';

interface ApiErrorBody {
  error: string;
}

function errorMessage(error: unknown, fallback: string): string {
  return axios.isAxiosError<ApiErrorBody>(error) && error.response?.data?.error
    ? error.response.data.error
    : fallback;
}

interface AccountResult {
  org_id: string;
  api_key: string;
  usage_note: string;
}

interface ConnectionResult {
  connection_id: string;
  status: string;
  usage_note: string;
  curl_example: string;
}

interface HivadoxChatbotResult {
  chatbot_id: string;
  slug: string;
  public_chat_url: string;
}

/**
 * Self-service "Connect your HIVA product" flow — see api/server/routes/hiva.js's /setup/*
 * routes and packages/api/src/hiva/setup.ts for the server side. Before this existed, every
 * org (real or the many simulated ones used to verify this) had to be provisioned by an
 * operator calling chatbot_platform's/admin_chat's admin-key-gated APIs directly — a brand
 * new user had no path to a working API key at all.
 */
function Connect() {
  const localize = useLocalize();
  const { showToast } = useToastContext();

  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [otpSent, setOtpSent] = useState(false);
  const [setupToken, setSetupToken] = useState<string | null>(null);

  const requestOtp = useMutation({
    mutationFn: async () => {
      await axios.post('/api/hiva/setup/otp/request', { email });
    },
    onSuccess: () => setOtpSent(true),
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_otp_error')), status: 'error' }),
  });

  const verifyOtp = useMutation({
    mutationFn: async () => {
      const { data } = await axios.post<{ setup_token: string }>('/api/hiva/setup/otp/verify', { email, code });
      return data;
    },
    onSuccess: (data) => setSetupToken(data.setup_token),
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_otp_error')), status: 'error' }),
  });

  if (!setupToken) {
    return (
      <div className="flex flex-col gap-3 text-sm text-text-primary">
        <p className="text-xs text-text-secondary">{localize('com_hiva_connect_intro')}</p>
        {!otpSent ? (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hiva-connect-email">{localize('com_hiva_connect_email_label')}</Label>
            <Input
              id="hiva-connect-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@yourorg.com"
            />
            <Button
              type="button"
              disabled={!email.trim() || requestOtp.isLoading}
              onClick={() => requestOtp.mutate()}
              className="mt-1 self-start"
            >
              {requestOtp.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_send_code')}
            </Button>
          </div>
        ) : (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="hiva-connect-code">{localize('com_hiva_connect_code_label', { 0: email })}</Label>
            <Input
              id="hiva-connect-code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              maxLength={6}
              placeholder="123456"
            />
            <div className="mt-1 flex gap-2">
              <Button type="button" disabled={code.length !== 6 || verifyOtp.isLoading} onClick={() => verifyOtp.mutate()}>
                {verifyOtp.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_verify')}
              </Button>
              <Button type="button" variant="outline" onClick={() => setOtpSent(false)}>
                {localize('com_hiva_connect_change_email')}
              </Button>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4 text-sm text-text-primary">
      <p className="text-xs text-text-secondary">{localize('com_hiva_connect_verified_as', { 0: email })}</p>
      <HivaLinkCard setupToken={setupToken} />
      <Dhis2Card setupToken={setupToken} />
      <HivadoxCard setupToken={setupToken} />
      <HivaTraceCard setupToken={setupToken} />
    </div>
  );
}

function ResultBlock({ note, curlExample }: { note: string; curlExample?: string }) {
  return (
    <div className="mt-2 space-y-1.5 rounded-lg border border-border-light bg-surface-secondary p-2.5 text-xs text-text-secondary">
      <p>{note}</p>
      {curlExample && (
        <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded bg-surface-primary p-2 text-[11px]">
          {curlExample}
        </pre>
      )}
    </div>
  );
}

function ProductCard({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border border-border-light p-3">
      <button type="button" className="flex w-full items-center justify-between text-left" onClick={() => setOpen((v) => !v)}>
        <span className="font-medium text-text-primary">{title}</span>
        <span className="text-xs text-text-secondary">{open ? '−' : '+'}</span>
      </button>
      <p className="mt-0.5 text-xs text-text-secondary">{description}</p>
      {open && <div className="mt-3">{children}</div>}
    </div>
  );
}

function HivaLinkCard({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const { saveUserKey } = useUserKey('HivaLink');
  const [account, setAccount] = useState<AccountResult | null>(null);
  const [orgName, setOrgName] = useState('');
  const [form, setForm] = useState({
    display_name: '',
    db_type: 'postgresql',
    host: '',
    port: '5432',
    database_name: '',
    username: '',
    password: '',
    ssl_mode: 'require',
  });
  const [result, setResult] = useState<ConnectionResult | null>(null);

  const createAccount = useMutation({
    mutationFn: async () => {
      const { data } = await axios.post<AccountResult>('/api/hiva/setup/account/admin_chat', {
        setup_token: setupToken,
        org_name: orgName,
      });
      return data;
    },
    onSuccess: (data) => {
      setAccount(data);
      saveUserKey(data.api_key, null);
    },
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_account_error')), status: 'error' }),
  });

  const connect = useMutation({
    mutationFn: async () => {
      if (!account) throw new Error('no account');
      const { data } = await axios.post<ConnectionResult>('/api/hiva/setup/hivalink/connection', {
        setup_token: setupToken,
        api_key: account.api_key,
        ...form,
        port: Number(form.port),
      });
      return data;
    },
    onSuccess: setResult,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_connection_error')), status: 'error' }),
  });

  return (
    <ProductCard title="HivaLink" description={localize('com_hiva_connect_hivalink_description')}>
      {!account ? (
        <div className="flex flex-col gap-1.5">
          <Input value={orgName} onChange={(e) => setOrgName(e.target.value)} placeholder={localize('com_hiva_connect_org_name_placeholder')} />
          <Button type="button" disabled={!orgName.trim() || createAccount.isLoading} onClick={() => createAccount.mutate()} className="self-start">
            {createAccount.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_create_account')}
          </Button>
        </div>
      ) : !result ? (
        <div className="flex flex-col gap-1.5">
          <Input value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} placeholder={localize('com_hiva_connect_display_name_placeholder')} />
          <select
            className="rounded-lg border border-border-light bg-surface-primary px-2 py-1.5 text-sm"
            value={form.db_type}
            onChange={(e) => setForm({ ...form, db_type: e.target.value })}
          >
            <option value="postgresql">PostgreSQL</option>
            <option value="mysql">MySQL</option>
            <option value="sqlite">SQLite</option>
            <option value="mongodb">MongoDB</option>
          </select>
          <Input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder={localize('com_hiva_connect_host_placeholder')} />
          <Input value={form.port} onChange={(e) => setForm({ ...form, port: e.target.value })} placeholder="5432" />
          <Input value={form.database_name} onChange={(e) => setForm({ ...form, database_name: e.target.value })} placeholder={localize('com_hiva_connect_database_placeholder')} />
          <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder={localize('com_hiva_connect_username_placeholder')} />
          <Input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder={localize('com_hiva_connect_password_placeholder')} />
          <Button type="button" disabled={!form.host || !form.database_name || connect.isLoading} onClick={() => connect.mutate()} className="self-start">
            {connect.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_connect_button')}
          </Button>
        </div>
      ) : (
        <ResultBlock note={result.usage_note} curlExample={result.curl_example} />
      )}
    </ProductCard>
  );
}

function Dhis2Card({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const { saveUserKey } = useUserKey('DHIS2 Intelligence');
  const [account, setAccount] = useState<AccountResult | null>(null);
  const [orgName, setOrgName] = useState('');
  const [form, setForm] = useState({ display_name: '', dhis2_url: '', username: '', password: '' });
  const [result, setResult] = useState<ConnectionResult | null>(null);

  const createAccount = useMutation({
    mutationFn: async () => {
      const { data } = await axios.post<AccountResult>('/api/hiva/setup/account/admin_chat', {
        setup_token: setupToken,
        org_name: orgName,
      });
      return data;
    },
    onSuccess: (data) => {
      setAccount(data);
      saveUserKey(data.api_key, null);
    },
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_account_error')), status: 'error' }),
  });

  const connect = useMutation({
    mutationFn: async () => {
      if (!account) throw new Error('no account');
      const { data } = await axios.post<ConnectionResult>('/api/hiva/setup/dhis2/connection', {
        setup_token: setupToken,
        api_key: account.api_key,
        ...form,
      });
      return data;
    },
    onSuccess: setResult,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_connection_error')), status: 'error' }),
  });

  return (
    <ProductCard title="DHIS2 Intelligence" description={localize('com_hiva_connect_dhis2_description')}>
      {!account ? (
        <div className="flex flex-col gap-1.5">
          <Input value={orgName} onChange={(e) => setOrgName(e.target.value)} placeholder={localize('com_hiva_connect_org_name_placeholder')} />
          <Button type="button" disabled={!orgName.trim() || createAccount.isLoading} onClick={() => createAccount.mutate()} className="self-start">
            {createAccount.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_create_account')}
          </Button>
        </div>
      ) : !result ? (
        <div className="flex flex-col gap-1.5">
          <Input value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} placeholder={localize('com_hiva_connect_display_name_placeholder')} />
          <Input value={form.dhis2_url} onChange={(e) => setForm({ ...form, dhis2_url: e.target.value })} placeholder="https://your-instance.dhis2.org" />
          <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder={localize('com_hiva_connect_username_placeholder')} />
          <Input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder={localize('com_hiva_connect_password_placeholder')} />
          <Button type="button" disabled={!form.dhis2_url || connect.isLoading} onClick={() => connect.mutate()} className="self-start">
            {connect.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_connect_button')}
          </Button>
        </div>
      ) : (
        <ResultBlock note={result.usage_note} curlExample={result.curl_example} />
      )}
    </ProductCard>
  );
}

function HivadoxCard({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const [account, setAccount] = useState<AccountResult | null>(null);
  const [orgName, setOrgName] = useState('');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [chatbot, setChatbot] = useState<HivadoxChatbotResult | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<ConnectionResult | null>(null);

  const createAccount = useMutation({
    mutationFn: async () => {
      const { data } = await axios.post<AccountResult>('/api/hiva/setup/account/chatbot_platform', {
        setup_token: setupToken,
        org_name: orgName,
      });
      return data;
    },
    onSuccess: setAccount,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_account_error')), status: 'error' }),
  });

  const createChatbot = useMutation({
    mutationFn: async () => {
      if (!account) throw new Error('no account');
      const { data } = await axios.post<HivadoxChatbotResult>('/api/hiva/setup/hivadox/chatbot', {
        setup_token: setupToken,
        api_key: account.api_key,
        name,
        description: description || undefined,
      });
      return data;
    },
    onSuccess: setChatbot,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_chatbot_error')), status: 'error' }),
  });

  const uploadDocument = useMutation({
    mutationFn: async () => {
      if (!account || !chatbot || !file) throw new Error('missing prerequisites');
      const form = new FormData();
      form.append('setup_token', setupToken);
      form.append('api_key', account.api_key);
      form.append('chatbot_id', chatbot.chatbot_id);
      form.append('file', file);
      const { data } = await axios.post<ConnectionResult>('/api/hiva/setup/hivadox/documents', form);
      return data;
    },
    onSuccess: setResult,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_upload_error')), status: 'error' }),
  });

  return (
    <ProductCard title="Hiva Assistant (Hivadox)" description={localize('com_hiva_connect_hivadox_description')}>
      {!account ? (
        <div className="flex flex-col gap-1.5">
          <Input value={orgName} onChange={(e) => setOrgName(e.target.value)} placeholder={localize('com_hiva_connect_org_name_placeholder')} />
          <Button type="button" disabled={!orgName.trim() || createAccount.isLoading} onClick={() => createAccount.mutate()} className="self-start">
            {createAccount.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_create_account')}
          </Button>
        </div>
      ) : !chatbot ? (
        <div className="flex flex-col gap-1.5">
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={localize('com_hiva_assistant_name_placeholder')} />
          <Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder={localize('com_hiva_assistant_instructions_placeholder')} />
          <Button type="button" disabled={!name.trim() || createChatbot.isLoading} onClick={() => createChatbot.mutate()} className="self-start">
            {createChatbot.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_create_chatbot')}
          </Button>
        </div>
      ) : !result ? (
        <div className="flex flex-col gap-1.5">
          <input type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} accept=".pdf,.docx,.txt,.md" />
          <Button type="button" disabled={!file || uploadDocument.isLoading} onClick={() => uploadDocument.mutate()} className="self-start">
            {uploadDocument.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_upload_button')}
          </Button>
        </div>
      ) : (
        <ResultBlock note={`${result.usage_note} ${chatbot.public_chat_url}`} curlExample={result.curl_example} />
      )}
    </ProductCard>
  );
}

function HivaTraceCard({ setupToken }: { setupToken: string }) {
  const localize = useLocalize();
  const { showToast } = useToastContext();
  const [account, setAccount] = useState<AccountResult | null>(null);
  const [orgName, setOrgName] = useState('');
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
  const [result, setResult] = useState<ConnectionResult | null>(null);

  const createAccount = useMutation({
    mutationFn: async () => {
      const { data } = await axios.post<AccountResult>('/api/hiva/setup/account/chatbot_platform', {
        setup_token: setupToken,
        org_name: orgName,
      });
      return data;
    },
    onSuccess: setAccount,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_account_error')), status: 'error' }),
  });

  const connect = useMutation({
    mutationFn: async () => {
      if (!account) throw new Error('no account');
      const { data } = await axios.post<ConnectionResult>('/api/hiva/setup/hivatrace/connection', {
        setup_token: setupToken,
        api_key: account.api_key,
        org_id: account.org_id,
        ...form,
        port: Number(form.port),
      });
      return data;
    },
    onSuccess: setResult,
    onError: (error) => showToast({ message: errorMessage(error, localize('com_hiva_connect_connection_error')), status: 'error' }),
  });

  return (
    <ProductCard title="HivaTrace" description={localize('com_hiva_connect_hivatrace_description')}>
      {!account ? (
        <div className="flex flex-col gap-1.5">
          <Input value={orgName} onChange={(e) => setOrgName(e.target.value)} placeholder={localize('com_hiva_connect_org_name_placeholder')} />
          <Button type="button" disabled={!orgName.trim() || createAccount.isLoading} onClick={() => createAccount.mutate()} className="self-start">
            {createAccount.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_create_account')}
          </Button>
        </div>
      ) : !result ? (
        <div className="flex flex-col gap-1.5">
          <Input value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} placeholder={localize('com_hiva_connect_display_name_placeholder')} />
          <select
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
          <Button type="button" disabled={!form.host || !form.database_name || connect.isLoading} onClick={() => connect.mutate()} className="self-start">
            {connect.isLoading ? <Spinner className="size-4" /> : localize('com_hiva_connect_connect_button')}
          </Button>
        </div>
      ) : (
        <ResultBlock note={result.usage_note} curlExample={result.curl_example} />
      )}
    </ProductCard>
  );
}

export default Connect;
