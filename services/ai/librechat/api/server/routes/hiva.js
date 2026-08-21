const express = require('express');
const {
  createHivaAssistant,
  getHiuBalance,
  initiateTopup,
  listHiuPacks,
  HivaAssistantError,
  HivaBillingError,
} = require('@librechat/api');
const { getUserKeyValues } = require('~/models');
const { requireJwtAuth } = require('~/server/middleware');

const router = express.Router();

// Matches librechat.yaml's custom-endpoint `name`s — the same keys getUserKeyValues is
// looked up under during a normal chat-completions call (see packages/api/src/endpoints/
// custom/initialize.ts). Billing needs any *one* real HIVA API key (chatbot_platform's
// get_current_org doesn't check scope for balance/topup), so this tries each endpoint a
// user might have configured, in the order they're most likely to have set one up.
const ASSISTANT_ENDPOINT_NAME = 'Hiva Assistant';
const HIVA_ENDPOINT_NAMES = ['HivaLink', 'Hiva Assistant', 'DHIS2 Intelligence'];

/**
 * getUserKeyValues throws (not returns null/undefined) when no key is configured for that
 * endpoint name — confirmed in packages/data-schemas/src/methods/key.ts, which throws a
 * NO_USER_KEY error on a missing key rather than resolving falsy. Every call site here needs
 * "no key configured" treated as a normal, expected outcome, not an unhandled rejection.
 */
async function getStoredApiKey(userId, name) {
  try {
    const userValues = await getUserKeyValues({ userId, name });
    return userValues?.apiKey ?? null;
  } catch {
    return null;
  }
}

async function resolveAnyHivaApiKey(userId) {
  for (const name of HIVA_ENDPOINT_NAMES) {
    const apiKey = await getStoredApiKey(userId, name);
    if (apiKey) {
      return apiKey;
    }
  }
  return null;
}

const NO_KEY_ERROR =
  'Configure your HIVA API key under any endpoint first (Settings > Endpoints — HivaLink, Hiva Assistant, or DHIS2 Intelligence), then try again.';

router.post('/assistants', requireJwtAuth, async (req, res) => {
  const { name, instructions } = req.body ?? {};
  if (!name || typeof name !== 'string') {
    return res.status(400).send({ error: 'name is required' });
  }

  const apiKey = await getStoredApiKey(req.user.id, ASSISTANT_ENDPOINT_NAME);
  if (!apiKey) {
    return res.status(400).send({
      error:
        'Configure your HIVA API key for the "Hiva Assistant" endpoint first (Settings > Endpoints), then try again.',
    });
  }

  try {
    const assistant = await createHivaAssistant({ apiKey, name, instructions });
    res.status(201).send(assistant);
  } catch (error) {
    if (error instanceof HivaAssistantError) {
      return res.status(error.status).send({ error: error.message });
    }
    res.status(502).send({ error: 'Failed to create the Hiva Assistant.' });
  }
});

router.get('/billing/packs', requireJwtAuth, async (_req, res) => {
  try {
    const packs = await listHiuPacks();
    res.status(200).send(packs);
  } catch (error) {
    const status = error instanceof HivaBillingError ? error.status : 502;
    res.status(status).send({ error: error.message });
  }
});

router.get('/billing/balance', requireJwtAuth, async (req, res) => {
  const apiKey = await resolveAnyHivaApiKey(req.user.id);
  if (!apiKey) {
    return res.status(400).send({ error: NO_KEY_ERROR });
  }
  try {
    const balance = await getHiuBalance(apiKey);
    res.status(200).send({ balance });
  } catch (error) {
    const status = error instanceof HivaBillingError ? error.status : 502;
    res.status(status).send({ error: error.message });
  }
});

router.post('/billing/topup', requireJwtAuth, async (req, res) => {
  const { pack_hius: packHius, provider } = req.body ?? {};
  if (!packHius || !['paystack', 'stripe'].includes(provider)) {
    return res.status(400).send({ error: 'pack_hius and provider (paystack|stripe) are required' });
  }

  const apiKey = await resolveAnyHivaApiKey(req.user.id);
  if (!apiKey) {
    return res.status(400).send({ error: NO_KEY_ERROR });
  }

  try {
    const checkoutUrl = await initiateTopup({ apiKey, packHius, provider });
    res.status(200).send({ checkout_url: checkoutUrl });
  } catch (error) {
    const status = error instanceof HivaBillingError ? error.status : 502;
    res.status(status).send({ error: error.message });
  }
});

module.exports = router;
