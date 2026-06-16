# KADWDC Platform AI Integration Guide

**For:** WDC Backend Development Team  
**Date:** June 8, 2026  
**Status:** Production-ready

---

## Overview

Replace your current Groq-based text-to-SQL pipeline (`ai.service.ts`) with a single HTTP call to the HIVA Platform API. You keep your existing Redis conversations, authentication, role restrictions, audit logging, and SSE streaming shell — but delegate all SQL generation, execution, narration, and conversational intelligence to the platform.

---

## Credentials

```env
# Add to your .env
HIVA_PLATFORM_API_KEY=hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6
HIVA_PLATFORM_URL=https://api.hiva.chat
```

| Field | Value |
|---|---|
| **API Key** | `hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6` |
| **Base URL (production)** | `https://api.hiva.chat` |
| **Base URL (local/dev)** | `http://localhost:8001` |
| **Org ID** | `a574cd39-19f4-4690-a493-627aa71e11fc` |
| **Auth method** | `X-API-Key` header |
| **Rate limit** | 60 queries per hour |
| **Database connected** | PostgreSQL 16 @ `64.23.131.118:5433` (database: `wdc`) |

---

## API Reference

### POST `/api/v2/platform/query`

The single endpoint that replaces your entire SQL generation + execution + narration pipeline.

**Request:**

```json
{
  "query": "How many reports were submitted this month?",
  "session_id": "optional-session-id-for-conversation-context",
  "max_rows": 100,
  "narrate": true
}
```

| Field | Type | Required | Description |
|---|---|---|---|
| `query` | string | ✅ | Natural language question (1–2000 chars) |
| `session_id` | string | ❌ | Enables follow-up context ("what does that mean?", "tell me more"). Use your `conversationId`. |
| `max_rows` | integer | ❌ | Max rows returned (default 1000, max 5000) |
| `narrate` | boolean | ❌ | Include plain-English summary (default true) |

**Response:**

```json
{
  "success": true,
  "query_id": "75fd913b-d583-42d1-bb9d-b153000adb04",
  "sql_query": "SELECT COUNT(*) AS total FROM reports WHERE submitted_at >= DATE_TRUNC('month', CURRENT_DATE)",
  "data": [{"total": 15}],
  "data_column_names": ["total"],
  "row_count": 1,
  "answer": "15 reports were submitted this month.",
  "explanation": "Counts reports with submitted_at in the current calendar month.",
  "confidence": 0.99,
  "execution_ms": 1942,
  "error": null
}
```

| Field | Type | Description |
|---|---|---|
| `success` | boolean | Whether the query executed successfully |
| `query_id` | string | Unique ID for audit trail |
| `sql_query` | string \| null | The generated SQL (for debugging/display) |
| `data` | array \| null | Query results as array of objects |
| `data_column_names` | array \| null | Column names in order |
| `row_count` | integer | Number of rows returned |
| `answer` | string \| null | Plain-English narration of results |
| `explanation` | string \| null | How the query was interpreted |
| `confidence` | float | 0.0–1.0 confidence in interpretation |
| `execution_ms` | integer | Total processing time |
| `error` | string \| null | Error message if failed |

**Error responses:**

| HTTP Code | Meaning |
|---|---|
| 200 + `success: false` | Query refused (low confidence, blocked, etc.) |
| 401 | Missing or invalid API key |
| 429 | Rate limit exceeded |
| 500 | Internal server error |

---

## What the Platform Handles (That You Can Remove)

| Your current code | Platform replaces it with |
|---|---|
| `schema-context.ts` (manual schema) | Auto-discovery + caching (refreshes every 4h) |
| `buildSqlPrompt()` | Domain-aware prompt with WDC context |
| `callLlm()` for SQL generation | Groq with retry, error feedback loop |
| `extractSql()` + regex parsing | JSON-mode structured output |
| `validateSql()` blocklist | Multi-layer sanitizer + encrypted column blocking |
| `executeReadOnlyQuery()` | Secure execution with connection pooling |
| `buildAnswerPrompt()` + second LLM call | Integrated narration with anti-filler rules |
| Nothing | ✅ Conversational routing ("thanks", "what does that mean?") |
| Nothing | ✅ Anomaly detection ("anything unusual?") |
| Nothing | ✅ Domain reasoning (priorities by coverage gaps, not volume) |
| Nothing | ✅ Low-confidence refusal (prevents hallucination) |

---

## Integration Code

### 1. Platform Client Service

Create `src/modules/ai/platform-client.ts`:

```typescript
import { Injectable, Logger } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';

export interface PlatformQueryResult {
  success: boolean;
  query_id: string | null;
  sql_query: string | null;
  data: Record<string, any>[] | null;
  data_column_names: string[] | null;
  row_count: number;
  answer: string | null;
  explanation: string | null;
  confidence: number;
  execution_ms: number;
  error: string | null;
}

@Injectable()
export class PlatformAiClient {
  private readonly logger = new Logger(PlatformAiClient.name);
  private readonly apiKey: string;
  private readonly baseUrl: string;

  constructor(private config: ConfigService) {
    this.apiKey = this.config.getOrThrow('HIVA_PLATFORM_API_KEY');
    this.baseUrl = this.config.get('HIVA_PLATFORM_URL', 'https://api.hiva.chat');
  }

  async query(
    question: string,
    sessionId?: string,
    maxRows = 100,
  ): Promise<PlatformQueryResult> {
    const startMs = Date.now();

    const res = await fetch(`${this.baseUrl}/api/v2/platform/query`, {
      method: 'POST',
      headers: {
        'X-API-Key': this.apiKey,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        query: question,
        session_id: sessionId ?? undefined,
        max_rows: maxRows,
        narrate: true,
      }),
    });

    if (res.status === 429) {
      throw new Error('Platform rate limit exceeded (60/hour). Try again shortly.');
    }

    if (res.status === 401) {
      throw new Error('Platform API key is invalid or expired.');
    }

    if (!res.ok) {
      const body = await res.text();
      this.logger.error(`Platform API ${res.status}: ${body}`);
      throw new Error(`Platform API error: ${res.status}`);
    }

    const result: PlatformQueryResult = await res.json();

    this.logger.log(
      `Platform query completed in ${Date.now() - startMs}ms ` +
      `(confidence=${result.confidence}, rows=${result.row_count})`,
    );

    return result;
  }
}
```

### 2. Modified `ai.service.ts`

Replace your pipeline steps 3–9 with the platform call:

```typescript
import { PlatformAiClient, PlatformQueryResult } from './platform-client';

@Injectable()
export class AiService {
  constructor(
    private readonly pool: Pool,
    private readonly redis: Redis,
    private readonly audit: AuditService,
    private readonly config: ConfigService,
    private readonly platform: PlatformAiClient, // ← ADD THIS
  ) {}

  // ─── Non-streaming endpoint ───────────────────────────────────────

  async askSync(dto: AskDto, actor: Actor): Promise<AiResponse> {
    const conv = await this.getOrCreateConversation(actor.userId, dto.conversationId);

    // ─── Single platform call replaces 7 steps ───────────────────────
    const result = await this.platform.query(
      dto.question,
      conv.id, // session_id enables follow-up context
    );

    // ─── Save to Redis conversation (your existing format) ───────────
    conv.turns.push(
      { role: 'user', content: dto.question },
      {
        role: 'assistant',
        content: result.answer ?? result.error ?? 'No response',
        sql: result.sql_query,
        rowCount: result.row_count,
      },
    );
    await this.saveConversation(actor.userId, conv);

    // ─── Audit (your existing audit service) ─────────────────────────
    await this.audit.append({
      actorId: actor.userId,
      actorRole: actor.role,
      action: 'ai.query',
      question: dto.question,
      sql: result.sql_query,
      rowCount: result.row_count,
      confidence: result.confidence,
      platformQueryId: result.query_id,
      success: result.success,
    });

    return {
      answer: result.answer,
      sql: result.sql_query,
      data: result.data,
      rowCount: result.row_count,
      conversationId: conv.id,
      confidence: result.confidence,
    };
  }

  // ─── Streaming endpoint (SSE) ─────────────────────────────────────

  async streamAnswer(dto: AskDto, actor: Actor, emit: (event: string, data: any) => void) {
    const conv = await this.getOrCreateConversation(actor.userId, dto.conversationId);

    // Platform returns full response (not streaming) — simulate SSE events
    const result = await this.platform.query(dto.question, conv.id);

    // Emit events in your existing SSE format
    if (result.sql_query) {
      emit('sql', { sql: result.sql_query });
    }

    if (result.data) {
      emit('data_summary', {
        rowCount: result.row_count,
        columns: result.data_column_names,
      });
    }

    // Emit answer as chunks (simulate streaming)
    if (result.answer) {
      const words = result.answer.split(' ');
      const chunkSize = 5;
      for (let i = 0; i < words.length; i += chunkSize) {
        const chunk = words.slice(i, i + chunkSize).join(' ');
        emit('text', { content: chunk + ' ' });
      }
    } else if (result.error) {
      emit('text', { content: result.error });
    }

    emit('sources', { confidence: result.confidence });
    emit('done', { conversationId: conv.id });

    // Save conversation
    conv.turns.push(
      { role: 'user', content: dto.question },
      {
        role: 'assistant',
        content: result.answer ?? result.error ?? '',
        sql: result.sql_query,
        rowCount: result.row_count,
      },
    );
    await this.saveConversation(actor.userId, conv);

    await this.audit.append({
      actorId: actor.userId,
      actorRole: actor.role,
      action: 'ai.stream',
      question: dto.question,
      sql: result.sql_query,
      rowCount: result.row_count,
      confidence: result.confidence,
      platformQueryId: result.query_id,
      success: result.success,
    });
  }

  // ─── Keep your existing methods unchanged ─────────────────────────
  // getOrCreateConversation()
  // saveConversation()
  // getConversations()
}
```

### 3. Module Registration

In your `ai.module.ts`:

```typescript
import { PlatformAiClient } from './platform-client';

@Module({
  providers: [AiService, PlatformAiClient],
  controllers: [AiController],
})
export class AiModule {}
```

---

## What to Delete

Once integrated, you can safely remove:

```
src/modules/ai/schema-context.ts          ← Platform auto-discovers schema
```

And remove from `ai.service.ts`:
- `buildSqlPrompt()` method
- `buildAnswerPrompt()` method
- `callLlm()` / `callLlmStreaming()` methods
- `extractSql()` method
- `validateSql()` method
- `executeReadOnlyQuery()` method
- `GROQ_API_KEY` / `GROQ_MODEL` config references (no longer needed here)

Your controller, DTOs, Redis conversation logic, and audit logging stay exactly the same.

---

## Conversation Context (Follow-ups)

The platform maintains its own follow-up context per `session_id`. When you pass your `conversationId` as `session_id`, the platform remembers the last answer and handles:

| User says | Platform does |
|---|---|
| "How many reports this month?" | Runs SQL, returns data + narration |
| "Thanks" | Replies "You're welcome!" (no SQL) |
| "What does that mean?" | Explains the previous answer conversationally |
| "Is that a lot?" | Contextualises the number |
| "Show me by LGA" | Runs new SQL query |
| "Anything unusual?" | Runs anomaly sweep across 5 dimensions |

Your Redis conversation store keeps the full history for your UI. The platform's `session_id` enables its own short-term follow-up context (30-minute TTL).

---

## Capabilities You Get for Free

### 1. Conversational Intelligence
No SQL generated for greetings, thanks, follow-up questions. Natural responses instead.

### 2. Low-Confidence Refusal
Ambiguous questions return `success: false` with a helpful explanation asking the user to rephrase. No junk `SELECT 1` results.

### 3. Anomaly Detection
Questions like "anything unusual?" trigger a multi-query diagnostic sweep with synthesised insights.

### 4. Domain-Aware Reasoning
"Which wards need follow-up?" returns wards with ZERO activity (not highest volume). The platform understands WDC's mission.

### 5. Encrypted Column Safety
Columns named `*_ciphertext`, `*_encrypted`, `*key_id` are automatically excluded from schema and results. Raw binary never reaches the response.

---

## Testing Checklist

After integration, verify these scenarios:

```bash
# 1. Basic query
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -H "Content-Type: application/json" \
  -d '{"query": "How many users are there?", "session_id": "test-1"}'
# Expected: success=true, answer="294 users"

# 2. Follow-up
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -H "Content-Type: application/json" \
  -d '{"query": "Is that a lot?", "session_id": "test-1"}'
# Expected: success=true, conversational explanation (no SQL)

# 3. Domain-aware priority
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -H "Content-Type: application/json" \
  -d '{"query": "Which wards should I prioritise for follow-up?"}'
# Expected: Lists wards with ZERO reports (not highest volume)

# 4. Anomaly sweep
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -H "Content-Type: application/json" \
  -d '{"query": "Give me a health check on the platform"}'
# Expected: Bullet-point analysis of coverage gaps, draft backlog, user concentration

# 5. Encrypted columns safe
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -H "Content-Type: application/json" \
  -d '{"query": "Show me all user details"}'
# Expected: Returns id, role, status, lga_id — NO ciphertext columns

# 6. Low-confidence refusal
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -H "Content-Type: application/json" \
  -d '{"query": "tell me about it"}'
# Expected: success=false, confidence<0.4, helpful refusal message
```

---

## Migration Checklist

- [ ] Add `HIVA_PLATFORM_API_KEY` and `HIVA_PLATFORM_URL` to `.env`
- [ ] Create `src/modules/ai/platform-client.ts`
- [ ] Register `PlatformAiClient` in `ai.module.ts`
- [ ] Replace pipeline in `ai.service.ts` (keep Redis + audit)
- [ ] Remove `schema-context.ts`
- [ ] Remove direct Groq LLM calls from `ai.service.ts`
- [ ] Remove `GROQ_API_KEY` requirement (still needed if other features use Groq)
- [ ] Test all 6 scenarios above
- [ ] Deploy and monitor for 24h

---

## Support & Troubleshooting

| Issue | Fix |
|---|---|
| 401 Unauthorized | Check API key is exactly as shown above |
| 429 Rate Limited | Max 60 queries/hour per org. Cache common queries or reduce polling. |
| Slow responses (>5s) | Normal for complex joins. Platform caches results for 30min. |
| `success: false` with low confidence | User's question is ambiguous. Show the `answer` field — it contains a helpful rephrase suggestion. |
| Empty `data` but `answer` present | Conversational response (thanks, follow-up). No SQL was needed. |
| Need RLS scoping per user | Contact platform team to add `lga_id`/`ward_id` filter params |

---

## Architecture After Migration

```
┌─────────────────────────────────────────────────────────┐
│ WDC Mobile/Web Client                                    │
├─────────────────────────────────────────────────────────┤
│ POST /ai/ask (your NestJS backend)                       │
│   ├── Auth check (director/coordinator only)             │
│   ├── Load/create Redis conversation                     │
│   ├── ─── Platform API call ────────────────────────►    │
│   │        POST api.hiva.chat/api/v2/platform/query      │
│   │        ◄─── {answer, sql, data, confidence} ────     │
│   ├── Save turn to Redis                                 │
│   ├── Audit log                                          │
│   └── Return/stream response to client                   │
└─────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────┐
│ HIVA Platform API (Port 8001)                            │
│   ├── Conversational routing (thanks, follow-ups)        │
│   ├── Anomaly detection (health checks)                  │
│   ├── Domain-aware SQL generation (WDC context)          │
│   ├── Multi-layer SQL safety                             │
│   ├── Encrypted column blocking                          │
│   ├── Query execution against wdc database               │
│   ├── Narrative generation (anti-filler)                 │
│   └── Low-confidence refusal                             │
└─────────────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│ PostgreSQL 16 (64.23.131.118:5433 / wdc)                 │
│   21 tables, 294 users, 255 wards, 23 LGAs              │
└─────────────────────────────────────────────────────────┘
```

---

**Questions?** The platform is running and ready. Test with the curl commands above to confirm connectivity before writing code.
