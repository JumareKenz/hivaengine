const express = require('express');
const { createHivaAssistant, HivaAssistantError } = require('@librechat/api');
const { getUserKeyValues } = require('~/models');
const { requireJwtAuth } = require('~/server/middleware');

const router = express.Router();

// Matches librechat.yaml's custom-endpoint `name` for Hiva Assistant — the same key
// getUserKeyValues is looked up under during a normal chat-completions call (see
// packages/api/src/endpoints/custom/initialize.ts).
const ASSISTANT_ENDPOINT_NAME = 'Hiva Assistant';

router.post('/assistants', requireJwtAuth, async (req, res) => {
  const { name, instructions } = req.body ?? {};
  if (!name || typeof name !== 'string') {
    return res.status(400).send({ error: 'name is required' });
  }

  const userValues = await getUserKeyValues({ userId: req.user.id, name: ASSISTANT_ENDPOINT_NAME });
  if (!userValues?.apiKey) {
    return res.status(400).send({
      error:
        'Configure your HIVA API key for the "Hiva Assistant" endpoint first (Settings > Endpoints), then try again.',
    });
  }

  try {
    const assistant = await createHivaAssistant({ apiKey: userValues.apiKey, name, instructions });
    res.status(201).send(assistant);
  } catch (error) {
    if (error instanceof HivaAssistantError) {
      return res.status(error.status).send({ error: error.message });
    }
    res.status(502).send({ error: 'Failed to create the Hiva Assistant.' });
  }
});

module.exports = router;
