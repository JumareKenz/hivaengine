# HIVA Self-Service Frontend Configuration
## 9 States Login Details & API Endpoints

---

## 🌐 API Base URL

```
Development:  http://localhost:8400/api/v1
Production:   https://api.hiva.chat/api/v1
```

---

## 🔑 State Login Credentials (CORRECT 9 STATES)

### 1. KOGI (Kogi State Health Insurance Agency)
```yaml
State Code: KOGI
Organization: Kogi State Health Insurance Agency
Admin Email: admin@kogi-shia.gov.ng
API Key: hiva-kogi-2025-api-key
```

### 2. OSUN (Osun State Health Insurance Scheme)
```yaml
State Code: OSUN
Organization: Osun State Health Insurance Scheme
Admin Email: admin@ohis.osun.gov.ng
API Key: hiva-osun-2025-api-key
```

### 3. KANO (Kano State Health Insurance Agency)
```yaml
State Code: KANO
Organization: Kano State Health Insurance Agency
Admin Email: admin@kano-shia.gov.ng
API Key: hiva-kano-2025-api-key
```

### 4. RIVERS (Rivers State Health Insurance Agency)
```yaml
State Code: RIVERS
Organization: Rivers State Health Insurance Agency
Admin Email: admin@rivers-shia.gov.ng
API Key: hiva-rivers-2025-api-key
```

### 5. FCT (FCT Health Insurance Agency)
```yaml
State Code: FCT
Organization: FCT Health Insurance Agency
Admin Email: admin@fct-shia.gov.ng
API Key: hiva-fct-2025-api-key
```

### 6. KADUNA (Kaduna State Health Insurance Agency)
```yaml
State Code: KADUNA
Organization: Kaduna State Health Insurance Agency
Admin Email: admin@kaduna-shia.gov.ng
API Key: hiva-kaduna-2025-api-key
```

### 7. ZAMFARA (Zamfara State Health Insurance Agency)
```yaml
State Code: ZAMFARA
Organization: Zamfara State Health Insurance Agency
Admin Email: admin@zamfara-shia.gov.ng
API Key: hiva-zamfara-2025-api-key
```

### 8. SOKOTO (Sokoto State Health Insurance Agency)
```yaml
State Code: SOKOTO
Organization: Sokoto State Health Insurance Agency
Admin Email: admin@sokoto-shia.gov.ng
API Key: hiva-sokoto-2025-api-key
```

### 9. ADAMAWA (Adamawa State Health Insurance Agency)
```yaml
State Code: ADAMAWA
Organization: Adamawa State Health Insurance Agency
Admin Email: admin@adamawa-shia.gov.ng
API Key: hiva-adamawa-2025-api-key
```

---

## 📡 API Endpoints

### Authentication
```http
POST /api/v1/agency/auth/login
Content-Type: application/json

{
  "email": "admin@kogi-shia.gov.ng",
  "password": "your-password",
  "state_code": "KOGI"
}
```

**Response:**
```json
{
  "access_token": "hiva-kogi-2025-api-key",
  "refresh_token": "...",
  "org_id": "uuid",
  "org_name": "Kogi State Health Insurance Agency",
  "state_code": "KOGI",
  "role": "state_admin",
  "expires_in": 3600
}
```

### Chatbot Management

#### Create Chatbot
```http
POST /api/v1/agency/chatbots/create
Authorization: Bearer {API_KEY}
Content-Type: application/json

{
  "name": "KOGI Benefits Assistant",
  "template": "blank",
  "persona": {
    "system_prompt": "You are a KOGI health insurance advisor...",
    "welcome_message": "Welcome to Kogi State Health Insurance!",
    "brand_color": "#2563eb"
  },
  "rag_config": {
    "temperature": 0.1,
    "top_k": 7,
    "strict_domain": true
  }
}
```

**Response:**
```json
{
  "id": "uuid",
  "name": "KOGI Benefits Assistant",
  "slug": "kogi-benefits-assistant",
  "status": "draft",
  "embed_url": "https://api.hiva.chat/c/kogi/kogi-benefits-assistant",
  "widget_code": "<script src=\"https://api.hiva.chat/widget/kogi/kogi-benefits-assistant.js\" async></script>",
  "direct_link": "https://api.hiva.chat/c/kogi/kogi-benefits-assistant",
  "created_at": "2026-02-21T16:00:00Z"
}
```

#### List Chatbots
```http
GET /api/v1/agency/chatbots?page=1&page_size=20
Authorization: Bearer {API_KEY}
```

#### Get Chatbot Details
```http
GET /api/v1/agency/chatbots/{chatbot_id}
Authorization: Bearer {API_KEY}
```

#### Activate Chatbot
```http
POST /api/v1/agency/chatbots/{chatbot_id}/activate
Authorization: Bearer {API_KEY}
```

#### Pause Chatbot
```http
POST /api/v1/agency/chatbots/{chatbot_id}/pause
Authorization: Bearer {API_KEY}
```

### Document Management

#### Upload Document
```http
POST /api/v1/agency/chatbots/{chatbot_id}/documents/upload
Authorization: Bearer {API_KEY}
Content-Type: multipart/form-data

file: @policy.pdf
title: 2024 Policy Document
category: policy
description: Updated policy guidelines
```

**Response:**
```json
{
  "document_id": "uuid",
  "status": "processing",
  "job_id": "celery-task-id",
  "estimated_time_seconds": 45,
  "message": "Document accepted for processing"
}
```

#### Check Document Status
```http
GET /api/v1/agency/documents/{document_id}/status
Authorization: Bearer {API_KEY}
```

**Response:**
```json
{
  "document_id": "uuid",
  "filename": "policy.pdf",
  "status": "ready",
  "progress_percent": 100,
  "chunk_count": 15,
  "error_message": null,
  "created_at": "2026-02-21T16:00:00Z",
  "updated_at": "2026-02-21T16:01:00Z"
}
```

#### List Documents
```http
GET /api/v1/agency/chatbots/{chatbot_id}/documents
Authorization: Bearer {API_KEY}
```

#### Delete Document
```http
DELETE /api/v1/agency/documents/{document_id}
Authorization: Bearer {API_KEY}
```

### Widget & Embed

#### Get Embed Code
```http
GET /api/v1/agency/chatbots/{chatbot_id}/embed-code
Authorization: Bearer {API_KEY}
```

**Response:**
```json
{
  "chatbot_id": "uuid",
  "chatbot_name": "KOGI Benefits Assistant",
  "slug": "kogi-benefits-assistant",
  "iframe_url": "https://api.hiva.chat/widget/kogi/kogi-benefits-assistant",
  "script_tag": "<script src=\"https://api.hiva.chat/api/v1/widget/kogi-benefits-assistant/embed.js\" async></script>",
  "direct_link": "https://api.hiva.chat/c/kogi/kogi-benefits-assistant"
}
```

### Templates

#### List Available Templates
```http
GET /api/v1/agency/templates
```

**Response:**
```json
{
  "templates": [
    {"id": "blank", "name": "Blank", "description": "Start from scratch"},
    {"id": "osun_legacy", "name": "Osun Legacy", "description": "Based on Osun's 15-year OHIS experience"},
    {"id": "zamfara_legacy", "name": "Zamfara Legacy", "description": "Includes BHCPF integration patterns"},
    {"id": "imo_legacy", "name": "Imo Legacy", "description": "Imo State ISCHS configuration"},
    {"id": "kebbi_legacy", "name": "Kebbi Legacy", "description": "Kebbi State KEBSCHMA setup"}
  ]
}
```

---

## 🎨 Frontend Integration Example (JavaScript/Axios)

```javascript
// api.js
import axios from 'axios';

const API_BASE_URL = 'http://localhost:8400/api/v1'; // or production URL

class HIVAAPI {
  constructor(apiKey) {
    this.client = axios.create({
      baseURL: API_BASE_URL,
      headers: {
        'Authorization': `Bearer ${apiKey}`,
        'Content-Type': 'application/json'
      }
    });
  }

  // Auth
  async login(email, password, stateCode) {
    return this.client.post('/agency/auth/login', {
      email,
      password,
      state_code: stateCode
    });
  }

  // Chatbots
  async createChatbot(data) {
    return this.client.post('/agency/chatbots/create', data);
  }

  async getChatbots(page = 1, pageSize = 20) {
    return this.client.get(`/agency/chatbots?page=${page}&page_size=${pageSize}`);
  }

  async activateChatbot(chatbotId) {
    return this.client.post(`/agency/chatbots/${chatbotId}/activate`);
  }

  // Documents
  async uploadDocument(chatbotId, file, metadata) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('title', metadata.title);
    formData.append('category', metadata.category);
    
    return this.client.post(
      `/agency/chatbots/${chatbotId}/documents/upload`,
      formData,
      {
        headers: { 'Content-Type': 'multipart/form-data' },
        onUploadProgress: (progressEvent) => {
          const percent = Math.round((progressEvent.loaded * 100) / progressEvent.total);
          console.log(`Upload progress: ${percent}%`);
        }
      }
    );
  }

  async getDocumentStatus(documentId) {
    return this.client.get(`/agency/documents/${documentId}/status`);
  }

  // Embed
  async getEmbedCode(chatbotId) {
    return this.client.get(`/agency/chatbots/${chatbotId}/embed-code`);
  }

  // Templates
  async getTemplates() {
    return this.client.get('/agency/templates');
  }
}

// Usage example for Kogi state
const kogiAPI = new HIVAAPI('hiva-kogi-2025-api-key');

// Create a chatbot
kogiAPI.createChatbot({
  name: 'KOGI Enrollment Guide',
  template: 'blank',
  persona: {
    welcome_message: 'Welcome to Kogi State Health Insurance!'
  }
}).then(response => {
  console.log('Chatbot created:', response.data);
});
```

---

## 🧪 Testing with cURL

### Test Login (Kogi)
```bash
curl -X POST http://localhost:8400/api/v1/agency/auth/login \
  -H "Content-Type: application/json" \
  -d '{
    "email": "admin@kogi-shia.gov.ng",
    "password": "test123",
    "state_code": "KOGI"
  }'
```

### Test Create Chatbot (Kogi)
```bash
curl -X POST http://localhost:8400/api/v1/agency/chatbots/create \
  -H "Authorization: Bearer hiva-kogi-2025-api-key" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Test Bot",
    "template": "blank"
  }'
```

### Test List Chatbots (Kogi)
```bash
curl http://localhost:8400/api/v1/agency/chatbots \
  -H "Authorization: Bearer hiva-kogi-2025-api-key"
```

### Test Upload Document (Kogi)
```bash
curl -X POST http://localhost:8400/api/v1/agency/chatbots/{CHATBOT_ID}/documents/upload \
  -H "Authorization: Bearer hiva-kogi-2025-api-key" \
  -F "file=@/path/to/document.pdf" \
  -F "title=Policy Document" \
  -F "category=policy"
```

---

## 📊 Dashboard Configuration

### Environment Variables
```bash
# .env file for dashboard
API_URL=http://localhost:8400/api/v1
DEFAULT_STATE=KOGI
ENABLE_ANALYTICS=true
MAX_UPLOAD_SIZE_MB=50
```

### Streamlit Config
```toml
# .streamlit/config.toml
[server]
headless = true
port = 8501
enableCORS = false

[theme]
primaryColor = "#059669"
backgroundColor = "#ffffff"
secondaryBackgroundColor = "#f0fdf4"
textColor = "#1f2937"
```

---

## 🔒 Security Notes

1. **API Keys**: Store securely, rotate quarterly
2. **Passwords**: Use strong passwords, enable 2FA in production
3. **HTTPS**: Always use HTTPS in production
4. **CORS**: Configure allowed origins strictly
5. **Rate Limiting**: 60 requests/minute per API key
6. **File Uploads**: Max 50MB, scanned for PII and malware

---

## 🆘 Support

- **Documentation**: `/opt/hiva/docs/`
- **API Docs**: `http://localhost:8400/docs` (Swagger UI)
- **Health Check**: `http://localhost:8400/api/v1/health`
- **Support Email**: support@hiva.ng

---

*Configuration generated: 2026-02-21*
*Version: 1.0 - Correct 9 States*
