# HIVA Chatbot Platform - State Login Details & Endpoints

**Document Date:** 2026-02-17  
**Platform Version:** 1.0.0  
**Base URL:** `http://localhost:8400` (or production URL)

---

## 🔐 Authentication Summary

### Platform Admin Access
| Key Type | Header | Value |
|----------|--------|-------|
| Platform Admin Key | `X-Platform-Key` | `oshis-platform-admin-key-2025` |

**Use for:** Creating organizations, managing API keys, platform-wide administration

### Organization Admin Access
| Key Type | Header | Value |
|----------|--------|-------|
| Organization API Key | `X-API-Key` | See individual states below |

**Use for:** Managing chatbots, uploading documents, viewing analytics

---

## 📊 All 9 States - Quick Reference

| State | Code | Chatbot Slug | Status | Docs | Chunks |
|-------|------|--------------|--------|------|--------|
| Adamawa | ADM | `adm-health-assistant` | Active | 0 | 0 |
| FCT Abuja | FCT | `fct-health-assistant` | Active | 0 | 0 |
| Kaduna | KAD | `kad-health-assistant` | Active | 0 | 0 |
| Kano | KAN | `kan-health-assistant` | Active | 0 | 0 |
| Kogi | KOG | `kog-health-assistant` | Active | 0 | 0 |
| **Osun** | **OSUN** | **`ohis-assistant`** | **Active** | **4** | **87** |
| Rivers | RIV | `riv-health-assistant` | Active | 0 | 0 |
| Sokoto | SOK | `sok-health-assistant` | Active | 0 | 0 |
| **Zamfara** | **ZAM** | **`zam-health-assistant`** | **Active** | **2** | **282** |

**Note:** Only **Osun** (87 chunks) and **Zamfara** (282 chunks) have documents uploaded. Other states are active but empty (placeholders ready for data).

---

## 🔑 State-by-State Login Details

### 1. ADAMAWA STATE

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Adamawa State Health Insurance Agency |
| Organization ID | `80cc3e27-554c-4d08-9265-5389138d5b88` |
| Organization Slug | `adamawa-state-health-insurance-agency` |
| Contact Email | admin@adamawa-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | ADM Health Assistant |
| Chatbot ID | `2428dee4-f7d0-423a-a211-944df9d11262` |
| Chatbot Slug | `adm-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_3xHLfok` | adamawa-migration-key | 2026-02-17 |
| `cp_y-tko49` | adamawa-migration-key | 2026-02-17 |

**Note:** Full API keys were shown once at creation. Use these prefixes to identify the correct key in your records, or generate new keys using the Platform Admin API.

---

### 2. FCT (ABUJA)

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | FCT Health Insurance Agency |
| Organization ID | `ac03735e-3d55-45d8-8819-9e79fcf8a0e4` |
| Organization Slug | `fct-health-insurance-agency` |
| Contact Email | admin@fct-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | FCT Health Assistant |
| Chatbot ID | `589d2caa-3f35-418c-8b06-27c8edbd77db` |
| Chatbot Slug | `fct-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_h8XrCXK` | fct-migration-key | 2026-02-17 |

---

### 3. KADUNA STATE

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Kaduna State Health Insurance Agency |
| Organization ID | `f7078523-1cbe-4937-9a79-5e98c2068605` |
| Organization Slug | `kaduna-state-health-insurance-agency` |
| Contact Email | admin@kaduna-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | KAD Health Assistant |
| Chatbot ID | `2f036967-97b5-495a-b1d9-9c036bf17c6d` |
| Chatbot Slug | `kad-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_4UYcSm-` | kaduna-migration-key | 2026-02-17 |

---

### 4. KANO STATE

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Kano State Health Insurance Agency |
| Organization ID | `708058ca-7907-48bb-b9c5-138264bf759f` |
| Organization Slug | `kano-state-health-insurance-agency` |
| Contact Email | admin@kano-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | KAN Health Assistant |
| Chatbot ID | `b0aaef8f-79a7-40a4-bd9d-09b32a358eb8` |
| Chatbot Slug | `kan-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp__n8JG_Y` | kano-migration-key | 2026-02-17 |
| `cp_NyjniFg` | kano-migration-key | 2026-02-17 |

---

### 5. KOGI STATE

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Kogi State Health Insurance Agency |
| Organization ID | `7d2b508b-fca5-4eda-8f4a-27507b5f20ea` |
| Organization Slug | `kogi-state-health-insurance-agency` |
| Contact Email | admin@kogi-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | KOG Health Assistant |
| Chatbot ID | `65ae5c9c-da25-439e-b084-e610f901e8e1` |
| Chatbot Slug | `kog-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_mZkT5zD` | kogi-migration-key | 2026-02-17 |

---

### 6. OSUN STATE (✅ DATA LOADED)

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Osun State Health Insurance Scheme |
| Organization ID | `aabe0acc-7f3e-484a-a250-a1e4caa1ade3` |
| Organization Slug | `osun-state-health-insurance-scheme` |
| Contact Email | info@osunhealth.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | OHIS Virtual Assistant |
| Chatbot ID | `8041f62e-715b-4af6-be2b-95b79bc24a94` |
| Chatbot Slug | `ohis-assistant` |
| Status | Active |
| **Documents** | **4** |
| **Chunks** | **87** |

**Uploaded Documents:**
| Filename | Chunks | Status |
|----------|--------|--------|
| OSHIS_Services_Pricing.md | 12 | Ready |
| OSHIS_FAQs.md | 9 | Ready |
| OSHIS_Drug_Pricing.md | 49 | Ready |
| OSHIS_Benefit_Package.md | 17 | Ready |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `oshis` | Production Key | 2026-02-16 |

---

### 7. RIVERS STATE

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Rivers State Health Insurance Agency |
| Organization ID | `7ad6a26e-6a49-486a-9b3d-24cca20ddcaa` |
| Organization Slug | `rivers-state-health-insurance-agency` |
| Contact Email | admin@rivers-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | RIV Health Assistant |
| Chatbot ID | `f1c0c77e-2b26-4ca6-a3ca-3caf1519d001` |
| Chatbot Slug | `riv-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_X5oZhI0` | rivers-migration-key | 2026-02-17 |

---

### 8. SOKOTO STATE

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Sokoto State Health Insurance Agency |
| Organization ID | `b30c0117-481d-4bb3-bbef-2be56e3bf9b5` |
| Organization Slug | `sokoto-state-health-insurance-agency` |
| Contact Email | admin@sokoto-shia.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | SOK Health Assistant |
| Chatbot ID | `10b49f46-c78c-4a31-a507-9282eb5160b3` |
| Chatbot Slug | `sok-health-assistant` |
| Status | Active |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_nEWaFzQ` | sokoto-migration-key | 2026-02-17 |

---

### 9. ZAMFARA STATE (✅ DATA LOADED)

**Organization Details:**
| Field | Value |
|-------|-------|
| Name | Zamfara State Health Insurance (ZAMCHEMA) |
| Organization ID | `ecb78e13-28ba-44c1-aabe-a544304bda69` |
| Organization Slug | `zamfara-state-health-insurance-zamchema` |
| Contact Email | admin@zamchema.gov.ng |

**Chatbot Details:**
| Field | Value |
|-------|-------|
| Name | ZAM Health Assistant |
| Chatbot ID | `fd7221e8-a1a1-4d73-8988-f5e0e05f4c90` |
| Chatbot Slug | `zam-health-assistant` |
| Status | Active |
| **Documents** | **2** |
| **Chunks** | **282** |

**Uploaded Documents:**
| Filename | Chunks | Status |
|----------|--------|--------|
| ZAMCHEMA GAZETTE.docx | 111 | Ready |
| ZAMCHEMA OPG.docx | 171 | Ready |

**API Keys:**
| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_JJWB_ac` | zamfara-migration-key | 2026-02-17 |
| `cp_S2gw9pk` | zamfara-migration-key | 2026-02-17 |
| `cp_W-WFQPT` | zamfara-migration-key | 2026-02-17 |

---

## 🔌 API Endpoints by State

### Public Chat Endpoints (No Authentication)

These endpoints are publicly accessible without API keys:

| State | Chatbot Slug | Config Endpoint | Chat Endpoint |
|-------|--------------|-----------------|---------------|
| Adamawa | `adm-health-assistant` | `GET /api/v1/chat/adm-health-assistant/config` | `POST /api/v1/chat/adm-health-assistant` |
| FCT | `fct-health-assistant` | `GET /api/v1/chat/fct-health-assistant/config` | `POST /api/v1/chat/fct-health-assistant` |
| Kaduna | `kad-health-assistant` | `GET /api/v1/chat/kad-health-assistant/config` | `POST /api/v1/chat/kad-health-assistant` |
| Kano | `kan-health-assistant` | `GET /api/v1/chat/kan-health-assistant/config` | `POST /api/v1/chat/kan-health-assistant` |
| Kogi | `kog-health-assistant` | `GET /api/v1/chat/kog-health-assistant/config` | `POST /api/v1/chat/kog-health-assistant` |
| **Osun** | **`ohis-assistant`** | **`GET /api/v1/chat/ohis-assistant/config`** | **`POST /api/v1/chat/ohis-assistant`** |
| Rivers | `riv-health-assistant` | `GET /api/v1/chat/riv-health-assistant/config` | `POST /api/v1/chat/riv-health-assistant` |
| Sokoto | `sok-health-assistant` | `GET /api/v1/chat/sok-health-assistant/config` | `POST /api/v1/chat/sok-health-assistant` |
| **Zamfara** | **`zam-health-assistant`** | **`GET /api/v1/chat/zam-health-assistant/config`** | **`POST /api/v1/chat/zam-health-assistant`** |

### Widget Embed Endpoints (Public)

| State | Slug | JavaScript Embed | Config JSON |
|-------|------|------------------|-------------|
| All | `{slug}` | `/api/v1/widget/{slug}/embed.js` | `/api/v1/widget/{slug}/config.json` |

### Organization Admin Endpoints (Requires X-API-Key)

**Base:** `http://localhost:8400/api/v1`

| Endpoint | Method | Description | Auth |
|----------|--------|-------------|------|
| `/chatbots` | GET | List organization's chatbots | X-API-Key |
| `/chatbots` | POST | Create new chatbot | X-API-Key |
| `/chatbots/{id}` | GET | Get chatbot details | X-API-Key |
| `/chatbots/{id}` | PATCH | Update chatbot | X-API-Key |
| `/chatbots/{id}/activate` | POST | Activate chatbot | X-API-Key |
| `/chatbots/{id}/pause` | POST | Pause chatbot | X-API-Key |
| `/chatbots/{id}/documents` | GET | List documents | X-API-Key |
| `/chatbots/{id}/documents` | POST | Upload document | X-API-Key |
| `/chatbots/{id}/conversations` | GET | View conversations | X-API-Key |
| `/analytics/chatbots/{id}/summary` | GET | Analytics summary | X-API-Key |

### Platform Admin Endpoints (Requires X-Platform-Key)

**Base:** `http://localhost:8400/api/v1`

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/organizations` | GET | List all organizations |
| `/organizations` | POST | Create new organization |
| `/organizations/{id}` | GET | Get organization details |
| `/organizations/{id}/api-keys` | POST | Create new API key |

---

## 💻 Usage Examples

### 1. Query Osun Chatbot (Public)

```bash
curl -X POST http://localhost:8400/api/v1/chat/ohis-assistant \
  -H "Content-Type: application/json" \
  -d '{
    "message": "What drugs are covered for malaria treatment?",
    "external_user_id": "user-123",
    "channel": "web"
  }'
```

### 2. Query Zamfara Chatbot (Public)

```bash
curl -X POST http://localhost:8400/api/v1/chat/zam-health-assistant \
  -H "Content-Type: application/json" \
  -d '{
    "message": "How do I enroll in ZAMCHEMA?",
    "external_user_id": "user-456",
    "channel": "web"
  }'
```

### 3. Upload Document to Osun (Org Admin)

```bash
curl -X POST http://localhost:8400/api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/documents \
  -H "X-API-Key: <oshis-full-key>" \
  -F "file=@/path/to/new_document.pdf"
```

### 4. Generate New API Key (Platform Admin)

```bash
curl -X POST http://localhost:8400/api/v1/organizations/aabe0acc-7f3e-484a-a250-a1e4caa1ade3/api-keys \
  -H "X-Platform-Key: oshis-platform-admin-key-2025" \
  -H "Content-Type: application/json" \
  -d '{
    "label": "New Production Key",
    "expires_in_days": 365
  }'
```

---

## ⚠️ Important Notes

### API Key Security
1. **Full API keys are only shown once** at creation time
2. Only key prefixes are stored in the database
3. If you lost your full API key, you must generate a new one using the Platform Admin API
4. Never commit API keys to version control

### Missing Full Keys
If you don't have the full API keys for the migration-generated keys, you have two options:

1. **Use Platform Admin Key** to manage all organizations
2. **Generate new API keys** using the Platform Admin API:
   ```bash
   curl -X POST http://localhost:8400/api/v1/organizations/{org_id}/api-keys \
     -H "X-Platform-Key: oshis-platform-admin-key-2025" \
     -H "Content-Type: application/json" \
     -d '{"label": "New Key", "expires_in_days": 365}'
   ```

### Chatbot States Without Data
7 states (Adamawa, FCT, Kaduna, Kano, Kogi, Rivers, Sokoto) have active chatbots but no documents uploaded yet. To add data:

1. Get the organization API key
2. Upload documents to the chatbot:
   ```bash
   curl -X POST http://localhost:8400/api/v1/chatbots/{chatbot_id}/documents \
     -H "X-API-Key: <org-api-key>" \
     -F "file=@/path/to/state_policy.pdf"
   ```

---

## 📞 Support

For issues or questions:
- Platform Admin: Use `X-Platform-Key: oshis-platform-admin-key-2025`
- Documentation: `/opt/hiva/docs/production_endpoints.md`
- API Docs: `http://localhost:8400/docs`

---

**Document Version:** 1.0  
**Last Updated:** 2026-02-17  
**Maintainer:** HIVA Platform Team
