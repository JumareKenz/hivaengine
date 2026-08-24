import axios, { isAxiosError } from 'axios';

/**
 * HIU balance/top-up — calls chatbot_platform directly (services/ai/chatbot_platform/app/
 * api/v1/billing.py), not through librechat_adapter, since billing isn't a chat-completion
 * concern. See api/server/routes/hiva.js for the Express routes that resolve the calling
 * user's stored HIVA API key and call these.
 */

const CHATBOT_PLATFORM_BASE_URL =
  process.env.HIVA_CHATBOT_PLATFORM_BASE_URL || 'http://chatbot_platform:8400';

export class HivaBillingError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

interface ChatbotPlatformErrorDetail {
  code?: string;
  message?: string;
  details?: unknown;
}

function toBillingError(error: unknown, fallbackMessage: string): HivaBillingError {
  if (isAxiosError(error) && error.response) {
    // chatbot_platform wraps every HTTPException in a standard {code, message, details}
    // envelope (services/ai/shared/middleware/error_handling.py), not a plain string detail —
    // a route that raised `detail="some string"` still comes back as detail.message here.
    const detail = (error.response.data as { detail?: string | ChatbotPlatformErrorDetail })
      ?.detail;
    const message =
      typeof detail === 'string' ? detail : (detail?.message ?? fallbackMessage);
    return new HivaBillingError(error.response.status, message);
  }
  return new HivaBillingError(502, 'chatbot_platform is temporarily unavailable.');
}

export interface HiuPack {
  hius: number;
  price_usd: number;
  price_per_hiu: number;
}

export async function listHiuPacks(): Promise<HiuPack[]> {
  try {
    const { data } = await axios.get<HiuPack[]>(
      `${CHATBOT_PLATFORM_BASE_URL}/api/v1/billing/topup/packs`,
    );
    return data;
  } catch (error) {
    throw toBillingError(error, 'Failed to load HIU packs.');
  }
}

export async function getHiuBalance(apiKey: string): Promise<number> {
  try {
    const { data } = await axios.get<{ balance: number }>(
      `${CHATBOT_PLATFORM_BASE_URL}/api/v1/billing/hiu-balance`,
      { headers: { 'X-API-Key': apiKey } },
    );
    return data.balance;
  } catch (error) {
    throw toBillingError(error, 'Failed to load your HIU balance.');
  }
}

export interface HiuUsage {
  balance: number;
  dailyAllowance: number | null;
  dailyUsed: number;
  resetsAt: string | null;
}

/** `dailyAllowance` is non-null only for free-plan orgs (app/models/hiu.py's HiuBalance) — a
 * paid org has no fixed daily ceiling to draw a quota bar against, just its running balance. */
export async function getHiuUsage(apiKey: string): Promise<HiuUsage> {
  try {
    const { data } = await axios.get<{
      balance: number;
      daily_allowance: number | null;
      daily_used: number;
      resets_at: string | null;
    }>(`${CHATBOT_PLATFORM_BASE_URL}/api/v1/billing/hiu-usage`, {
      headers: { 'X-API-Key': apiKey },
    });
    return {
      balance: data.balance,
      dailyAllowance: data.daily_allowance,
      dailyUsed: data.daily_used,
      resetsAt: data.resets_at,
    };
  } catch (error) {
    throw toBillingError(error, 'Failed to load your HIU usage.');
  }
}

export interface InitiateTopupParams {
  apiKey: string;
  packHius: number;
  provider: 'paystack' | 'stripe';
}

export async function initiateTopup({
  apiKey,
  packHius,
  provider,
}: InitiateTopupParams): Promise<string> {
  try {
    const { data } = await axios.post<{ checkout_url: string }>(
      `${CHATBOT_PLATFORM_BASE_URL}/api/v1/billing/topup`,
      { pack_hius: packHius, provider },
      { headers: { 'X-API-Key': apiKey } },
    );
    return data.checkout_url;
  } catch (error) {
    throw toBillingError(error, 'Failed to start the top-up.');
  }
}
