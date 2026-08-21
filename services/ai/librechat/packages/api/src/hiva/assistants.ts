import axios, { isAxiosError } from 'axios';

/**
 * Creates a real HIVA "Hiva Assistant" chatbot (document-RAG, HIU-billed, org-scoped —
 * chatbot_platform's own product, not a LibreChat-native Agent) via services/ai/
 * librechat_adapter's POST /v1/hiva-assistants, which itself creates then activates the
 * chatbot against chatbot_platform. See api/server/routes/hiva.js for the thin Express
 * route that resolves the calling user's stored API key and calls this.
 */

const ADAPTER_BASE_URL = process.env.HIVA_ADAPTER_BASE_URL || 'http://librechat_adapter:8500';

export interface CreateHivaAssistantParams {
  apiKey: string;
  name: string;
  instructions?: string;
}

export interface HivaAssistant {
  slug: string;
  name: string;
  model: string;
}

export class HivaAssistantError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function createHivaAssistant({
  apiKey,
  name,
  instructions,
}: CreateHivaAssistantParams): Promise<HivaAssistant> {
  try {
    const { data } = await axios.post<HivaAssistant>(
      `${ADAPTER_BASE_URL}/v1/hiva-assistants`,
      { name, instructions },
      { headers: { Authorization: `Bearer ${apiKey}` } },
    );
    return data;
  } catch (error) {
    if (isAxiosError(error) && error.response) {
      const message =
        (error.response.data as { error?: { message?: string } })?.error?.message ??
        'Failed to create the Hiva Assistant.';
      throw new HivaAssistantError(error.response.status, message);
    }
    throw new HivaAssistantError(502, 'The HIVA adapter is temporarily unavailable.');
  }
}
