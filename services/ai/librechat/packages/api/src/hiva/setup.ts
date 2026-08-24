import axios, { isAxiosError } from 'axios';

/**
 * Self-service "Connect your HIVA product" flow — proxies to services/ai/librechat_adapter's
 * app/setup/ package, which holds the admin-level secrets (PLATFORM_MASTER_KEY,
 * PLATFORM_ADMIN_KEY) that create real orgs and mint real API keys, gated by email
 * verification (see that package's own docs). See api/server/routes/hiva.js for the thin
 * Express routes that call these.
 */

const ADAPTER_BASE_URL = process.env.HIVA_ADAPTER_BASE_URL || 'http://librechat_adapter:8500';

export class HivaSetupError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function toSetupError(error: unknown, fallbackMessage: string): HivaSetupError {
  if (isAxiosError(error) && error.response) {
    const message =
      (error.response.data as { error?: { message?: string } })?.error?.message ??
      fallbackMessage;
    return new HivaSetupError(error.response.status, message);
  }
  return new HivaSetupError(502, 'The HIVA adapter is temporarily unavailable.');
}

async function post<TResponse, TBody extends object>(
  path: string,
  body: TBody,
  fallbackMessage: string,
): Promise<TResponse> {
  try {
    const { data } = await axios.post<TResponse>(`${ADAPTER_BASE_URL}${path}`, body);
    return data;
  } catch (error) {
    throw toSetupError(error, fallbackMessage);
  }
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

export const requestSetupOtp = (email: string): Promise<{ message: string }> =>
  post<{ message: string }, { email: string }>('/v1/setup/otp/request', { email }, 'Failed to send verification code.');

export const verifySetupOtp = (email: string, code: string): Promise<{ setup_token: string }> =>
  post<{ setup_token: string }, { email: string; code: string }>(
    '/v1/setup/otp/verify',
    { email, code },
    'Invalid or expired code.',
  );

/**
 * Used from LibreChat itself instead of requestSetupOtp/verifySetupOtp: the caller already has
 * a real, authenticated LibreChat session (api/server/routes/hiva.js's requireJwtAuth already
 * ran), so re-verifying that same email by OTP would just be proving something login already
 * proved. Only meant to be called with the session's own req.user.email, never a client-
 * supplied one — see hiva.js's /setup/token route.
 */
export const issueSetupToken = (email: string): Promise<{ setup_token: string }> =>
  post<{ setup_token: string }, { email: string }>(
    '/v1/setup/token',
    { email },
    'Failed to start setup.',
  );

export const createAdminChatAccount = (setupToken: string, orgName: string): Promise<AccountResult> =>
  post<AccountResult, { setup_token: string; org_name: string }>(
    '/v1/setup/account/admin_chat',
    { setup_token: setupToken, org_name: orgName },
    'Failed to create your HivaLink/DHIS2 account.',
  );

export const createChatbotPlatformAccount = (setupToken: string, orgName: string): Promise<AccountResult> =>
  post<AccountResult, { setup_token: string; org_name: string }>(
    '/v1/setup/account/chatbot_platform',
    { setup_token: setupToken, org_name: orgName },
    'Failed to create your Hiva Assistant/HivaTrace account.',
  );

export interface HivaLinkConnectionInput {
  setupToken: string;
  apiKey: string;
  displayName: string;
  dbType: 'mysql' | 'postgresql' | 'sqlite' | 'mongodb';
  host: string;
  port: number;
  databaseName: string;
  username: string;
  password: string;
  sslMode: 'disable' | 'require' | 'verify-ca' | 'verify-full';
}

export const connectHivaLink = (input: HivaLinkConnectionInput): Promise<ConnectionResult> =>
  post<ConnectionResult, object>(
    '/v1/setup/hivalink/connection',
    {
      setup_token: input.setupToken,
      api_key: input.apiKey,
      display_name: input.displayName,
      db_type: input.dbType,
      host: input.host,
      port: input.port,
      database_name: input.databaseName,
      username: input.username,
      password: input.password,
      ssl_mode: input.sslMode,
    },
    'Failed to register your HivaLink connection.',
  );

export interface Dhis2ConnectionInput {
  setupToken: string;
  apiKey: string;
  displayName: string;
  dhis2Url: string;
  username: string;
  password: string;
}

export const connectDhis2 = (input: Dhis2ConnectionInput): Promise<ConnectionResult> =>
  post<ConnectionResult, object>(
    '/v1/setup/dhis2/connection',
    {
      setup_token: input.setupToken,
      api_key: input.apiKey,
      display_name: input.displayName,
      dhis2_url: input.dhis2Url,
      username: input.username,
      password: input.password,
    },
    'Failed to register your DHIS2 connection.',
  );

export const createHivadoxChatbot = (
  setupToken: string,
  apiKey: string,
  name: string,
  description?: string,
): Promise<HivadoxChatbotResult> =>
  post<HivadoxChatbotResult, object>(
    '/v1/setup/hivadox/chatbot',
    { setup_token: setupToken, api_key: apiKey, name, description },
    'Failed to create your Hiva Assistant.',
  );

export interface HivaTraceConnectionInput {
  setupToken: string;
  apiKey: string;
  orgId: string;
  displayName: string;
  dbType: 'mysql' | 'postgresql' | 'mongodb';
  host: string;
  port: number;
  databaseName: string;
  username: string;
  password: string;
  sslMode: 'disable' | 'require' | 'verify-full';
}

export async function uploadHivadoxDocument(
  setupToken: string,
  apiKey: string,
  chatbotId: string,
  file: { buffer: Buffer; filename: string; mimetype: string },
): Promise<ConnectionResult> {
  const form = new FormData();
  form.append('setup_token', setupToken);
  form.append('api_key', apiKey);
  form.append('chatbot_id', chatbotId);
  form.append('file', new Blob([file.buffer], { type: file.mimetype }), file.filename);

  try {
    const { data } = await axios.post<ConnectionResult>(
      `${ADAPTER_BASE_URL}/v1/setup/hivadox/documents`,
      form,
    );
    return data;
  } catch (error) {
    throw toSetupError(error, 'Failed to upload your document.');
  }
}

export const connectHivaTrace = (input: HivaTraceConnectionInput): Promise<ConnectionResult> =>
  post<ConnectionResult, object>(
    '/v1/setup/hivatrace/connection',
    {
      setup_token: input.setupToken,
      api_key: input.apiKey,
      org_id: input.orgId,
      display_name: input.displayName,
      db_type: input.dbType,
      host: input.host,
      port: input.port,
      database_name: input.databaseName,
      username: input.username,
      password: input.password,
      ssl_mode: input.sslMode,
    },
    'Failed to register your HivaTrace connection.',
  );
