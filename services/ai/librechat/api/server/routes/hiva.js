const express = require('express');
const multer = require('multer');
const {
  createHivaAssistant,
  getHiuBalance,
  getHiuUsage,
  initiateTopup,
  listHiuPacks,
  requestSetupOtp,
  verifySetupOtp,
  issueSetupToken,
  createAdminChatAccount,
  createChatbotPlatformAccount,
  connectHivaLink,
  connectDhis2,
  createHivadoxChatbot,
  uploadHivadoxDocument,
  connectHivaTrace,
  HivaAssistantError,
  HivaBillingError,
  HivaSetupError,
} = require('@librechat/api');
const { getUserKeyValues } = require('~/models');
const { requireJwtAuth } = require('~/server/middleware');

const router = express.Router();
const singleDocUpload = multer({ storage: multer.memoryStorage() }).single('file');

function sendSetupError(res, error, fallbackMessage) {
  if (error instanceof HivaSetupError) {
    return res.status(error.status).send({ error: error.message });
  }
  res.status(502).send({ error: fallbackMessage });
}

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

router.get('/billing/usage', requireJwtAuth, async (req, res) => {
  const apiKey = await resolveAnyHivaApiKey(req.user.id);
  if (!apiKey) {
    return res.status(400).send({ error: NO_KEY_ERROR });
  }
  try {
    const usage = await getHiuUsage(apiKey);
    res.status(200).send(usage);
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

// ── Self-service "Connect your HIVA product" flow ──────────────────────────────
// Thin passthrough to librechat_adapter's app/setup/ package (packages/api/src/hiva/setup.ts).
// requireJwtAuth means the caller already has a real, authenticated LibreChat session — the
// UI (SettingsTabs/Hiva/Connect.tsx, components/Hiva/Marketplace.tsx) uses that session's own
// req.user.email via POST /setup/token below rather than asking the user to type and re-verify
// an email LibreChat already verified at login. otp/request+otp/verify still work (an
// independent, OTP-gated path for a caller with no LibreChat session at all) but nothing in
// this app's own UI calls them anymore.

router.post('/setup/otp/request', requireJwtAuth, async (req, res) => {
  const { email } = req.body ?? {};
  if (!email || typeof email !== 'string') {
    return res.status(400).send({ error: 'email is required' });
  }
  try {
    res.status(200).send(await requestSetupOtp(email));
  } catch (error) {
    sendSetupError(res, error, 'Failed to send verification code.');
  }
});

router.post('/setup/otp/verify', requireJwtAuth, async (req, res) => {
  const { email, code } = req.body ?? {};
  if (!email || !code) {
    return res.status(400).send({ error: 'email and code are required' });
  }
  try {
    res.status(200).send(await verifySetupOtp(email, code));
  } catch (error) {
    sendSetupError(res, error, 'Invalid or expired code.');
  }
});

router.post('/setup/token', requireJwtAuth, async (req, res) => {
  try {
    const setupToken = await issueSetupToken(req.user.email);
    res.status(200).send({ ...setupToken, email: req.user.email });
  } catch (error) {
    sendSetupError(res, error, 'Failed to start setup.');
  }
});

router.post('/setup/account/admin_chat', requireJwtAuth, async (req, res) => {
  const { setup_token: setupToken, org_name: orgName } = req.body ?? {};
  if (!setupToken || !orgName) {
    return res.status(400).send({ error: 'setup_token and org_name are required' });
  }
  try {
    res.status(200).send(await createAdminChatAccount(setupToken, orgName));
  } catch (error) {
    sendSetupError(res, error, 'Failed to create your HivaLink/DHIS2 account.');
  }
});

router.post('/setup/account/chatbot_platform', requireJwtAuth, async (req, res) => {
  const { setup_token: setupToken, org_name: orgName } = req.body ?? {};
  if (!setupToken || !orgName) {
    return res.status(400).send({ error: 'setup_token and org_name are required' });
  }
  try {
    res.status(200).send(await createChatbotPlatformAccount(setupToken, orgName));
  } catch (error) {
    sendSetupError(res, error, 'Failed to create your Hiva Assistant/HivaTrace account.');
  }
});

router.post('/setup/hivalink/connection', requireJwtAuth, async (req, res) => {
  try {
    const body = req.body ?? {};
    res.status(200).send(
      await connectHivaLink({
        setupToken: body.setup_token,
        apiKey: body.api_key,
        displayName: body.display_name,
        dbType: body.db_type,
        host: body.host,
        port: body.port,
        databaseName: body.database_name,
        username: body.username,
        password: body.password,
        sslMode: body.ssl_mode,
      }),
    );
  } catch (error) {
    sendSetupError(res, error, 'Failed to register your HivaLink connection.');
  }
});

router.post('/setup/dhis2/connection', requireJwtAuth, async (req, res) => {
  try {
    const body = req.body ?? {};
    res.status(200).send(
      await connectDhis2({
        setupToken: body.setup_token,
        apiKey: body.api_key,
        displayName: body.display_name,
        dhis2Url: body.dhis2_url,
        username: body.username,
        password: body.password,
      }),
    );
  } catch (error) {
    sendSetupError(res, error, 'Failed to register your DHIS2 connection.');
  }
});

router.post('/setup/hivadox/chatbot', requireJwtAuth, async (req, res) => {
  const { setup_token: setupToken, api_key: apiKey, name, description } = req.body ?? {};
  if (!setupToken || !apiKey || !name) {
    return res.status(400).send({ error: 'setup_token, api_key, and name are required' });
  }
  try {
    res.status(201).send(await createHivadoxChatbot(setupToken, apiKey, name, description));
  } catch (error) {
    sendSetupError(res, error, 'Failed to create your Hiva Assistant.');
  }
});

router.post('/setup/hivadox/documents', requireJwtAuth, singleDocUpload, async (req, res) => {
  const { setup_token: setupToken, api_key: apiKey, chatbot_id: chatbotId } = req.body ?? {};
  if (!setupToken || !apiKey || !chatbotId || !req.file) {
    return res.status(400).send({ error: 'setup_token, api_key, chatbot_id, and a file are required' });
  }
  try {
    res.status(200).send(
      await uploadHivadoxDocument(setupToken, apiKey, chatbotId, {
        buffer: req.file.buffer,
        filename: req.file.originalname,
        mimetype: req.file.mimetype,
      }),
    );
  } catch (error) {
    sendSetupError(res, error, 'Failed to upload your document.');
  }
});

router.post('/setup/hivatrace/connection', requireJwtAuth, async (req, res) => {
  try {
    const body = req.body ?? {};
    res.status(200).send(
      await connectHivaTrace({
        setupToken: body.setup_token,
        apiKey: body.api_key,
        orgId: body.org_id,
        displayName: body.display_name,
        dbType: body.db_type,
        host: body.host,
        port: body.port,
        databaseName: body.database_name,
        username: body.username,
        password: body.password,
        sslMode: body.ssl_mode,
      }),
    );
  } catch (error) {
    sendSetupError(res, error, 'Failed to register your HivaTrace connection.');
  }
});

module.exports = router;
