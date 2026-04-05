# HIVA Engine API - cURL Examples

Complete collection of cURL examples for the HIVA Engine API.

## Table of Contents

1. [Authentication](#authentication)
2. [Health Checks](#health-checks)
3. [Admin Chat](#admin-chat)
4. [Agency Connections](#agency-connections)
5. [Agency Chat](#agency-chat)
6. [Agency Insights](#agency-insights)
7. [Chatbot Management](#chatbot-management)
8. [Error Handling](#error-handling)

---

## Base Configuration

```bash
# Set your base URL
export BASE_URL="http://localhost:8001"
# export BASE_URL="https://api.hiva.chat"

# Set your JWT token (obtained from login)
export TOKEN="your-jwt-token-here"
```

---

## Authentication

### Admin Login

```bash
curl -X POST "${BASE_URL}/api/v1/admin/login" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "admin",
    "password": "your_secure_password"
  }'
```

**Expected Response:**
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIs...",
  "token_type": "bearer",
  "expires_in": 3600
}
```

### Agency Login

```bash
curl -X POST "${BASE_URL}/api/v1/agency/auth/login" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "admin@zamfara.gov.ng",
    "password": "your_secure_password"
  }'
```

---

## Health Checks

### Root Endpoint

```bash
curl -X GET "${BASE_URL}/"
```

### Health Check

```bash
curl -X GET "${BASE_URL}/health"
```

### Liveness Probe (Kubernetes)

```bash
curl -X GET "${BASE_URL}/health/live"
```

### Readiness Probe (Kubernetes)

```bash
curl -X GET "${BASE_URL}/health/ready"
```

### Startup Probe (Kubernetes)

```bash
curl -X GET "${BASE_URL}/health/startup"
```

### Prometheus Metrics

```bash
curl -X GET "${BASE_URL}/metrics"
```

---

## Admin Chat

### Natural Language Query

```bash
curl -X POST "${BASE_URL}/api/v1/admin/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "How many claims were submitted last month?",
    "session_id": "sess-123-abc",
    "refine_query": false
  }'
```

**Example with Complex Query:**

```bash
curl -X POST "${BASE_URL}/api/v1/admin/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Show me the top 5 facilities with the highest claim approval rate in Zamfara state",
    "session_id": "sess-analytics-001",
    "refine_query": true
  }'
```

### Get Database Schema

```bash
# Get all tables
curl -X GET "${BASE_URL}/api/v1/admin/schema" \
  -H "Authorization: Bearer ${TOKEN}"

# Get specific table schema
curl -X GET "${BASE_URL}/api/v1/admin/schema?table_name=claims" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Admin Health Check

```bash
curl -X GET "${BASE_URL}/api/v1/admin/health" \
  -H "Authorization: Bearer ${TOKEN}"
```

---

## Agency Connections

### List All Connections

```bash
curl -X GET "${BASE_URL}/api/v1/agency/connections" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Create New Connection

```bash
curl -X POST "${BASE_URL}/api/v1/agency/connections" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "display_name": "Production DB - Zamfara",
    "db_type": "mysql",
    "host": "db.zamfara.gov.ng",
    "port": 3306,
    "database_name": "health_analytics",
    "username": "hiva_readonly",
    "password": "SecureP@ssw0rd123!",
    "ssl_mode": "require",
    "is_primary": true
  }'
```

**With SSL CA Certificate:**

```bash
curl -X POST "${BASE_URL}/api/v1/agency/connections" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "display_name": "Secure Production DB",
    "db_type": "postgresql",
    "host": "secure.db.zamfara.gov.ng",
    "port": 5432,
    "database_name": "health_data",
    "username": "analytics_user",
    "password": "SecureP@ssw0rd123!",
    "ssl_mode": "verify-full",
    "ssl_ca_cert": "-----BEGIN CERTIFICATE-----\nMIIDXTCCAkWgAwIBAgIJAKoK/heBjcOu...\n-----END CERTIFICATE-----",
    "is_primary": false
  }'
```

### Test Connection Before Saving

```bash
curl -X POST "${BASE_URL}/api/v1/agency/connections/test" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "db_type": "mysql",
    "host": "db.zamfara.gov.ng",
    "port": 3306,
    "database_name": "health_analytics",
    "username": "hiva_readonly",
    "password": "SecureP@ssw0rd123!",
    "ssl_mode": "require"
  }'
```

### Get Connection Details

```bash
export CONN_ID="conn-uuid-here"

curl -X GET "${BASE_URL}/api/v1/agency/connections/${CONN_ID}" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Update Connection

```bash
curl -X PATCH "${BASE_URL}/api/v1/agency/connections/${CONN_ID}" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "display_name": "Updated Production DB",
    "password": "NewSecureP@ssw0rd456!",
    "is_primary": true
  }'
```

### Delete Connection

```bash
curl -X DELETE "${BASE_URL}/api/v1/agency/connections/${CONN_ID}" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Test Existing Connection

```bash
curl -X POST "${BASE_URL}/api/v1/agency/connections/${CONN_ID}/test" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Get Cached Schema

```bash
curl -X GET "${BASE_URL}/api/v1/agency/connections/${CONN_ID}/schema" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Refresh Schema Cache

```bash
curl -X POST "${BASE_URL}/api/v1/agency/connections/${CONN_ID}/refresh-schema" \
  -H "Authorization: Bearer ${TOKEN}"
```

---

## Agency Chat

### Natural Language Query

```bash
curl -X POST "${BASE_URL}/api/v1/agency/chat/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "How many claims were approved this month?",
    "connection_id": "conn-uuid-here",
    "session_id": "sess-chat-001",
    "narrate": true
  }'
```

**Example with Follow-up Question:**

```bash
curl -X POST "${BASE_URL}/api/v1/agency/chat/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "Show me the breakdown by facility",
    "connection_id": "conn-uuid-here",
    "session_id": "sess-chat-001",
    "narrate": true
  }'
```

**Example with Complex Analytics:**

```bash
curl -X POST "${BASE_URL}/api/v1/agency/chat/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What is the average claim amount by diagnosis code for the last quarter?",
    "connection_id": "conn-uuid-here",
    "session_id": "sess-analytics-002",
    "narrate": true
  }'
```

---

## Agency Insights

### Generate Monthly Summary

```bash
curl -X POST "${BASE_URL}/api/v1/agency/insights/generate" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": "conn-uuid-here",
    "insight_type": "monthly_summary",
    "period": {
      "start": "2024-01-01",
      "end": "2024-01-31"
    },
    "format": "narrative"
  }'
```

### Top Diagnoses

```bash
curl -X POST "${BASE_URL}/api/v1/agency/insights/generate" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": "conn-uuid-here",
    "insight_type": "top_diagnoses",
    "format": "table"
  }'
```

### Claims Trend

```bash
curl -X POST "${BASE_URL}/api/v1/agency/insights/generate" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": "conn-uuid-here",
    "insight_type": "claims_trend",
    "format": "chart_data"
  }'
```

### Facility Performance

```bash
curl -X POST "${BASE_URL}/api/v1/agency/insights/generate" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": "conn-uuid-here",
    "insight_type": "facility_performance",
    "dimensions": ["approval_rate", "volume", "average_amount"],
    "format": "narrative"
  }'
```

### Anomaly Detection

```bash
curl -X POST "${BASE_URL}/api/v1/agency/insights/generate" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": "conn-uuid-here",
    "insight_type": "anomaly_detection",
    "format": "table"
  }'
```

---

## Chatbot Management

### List Chatbots

```bash
# List all chatbots
curl -X GET "${BASE_URL}/api/v1/chatbots" \
  -H "Authorization: Bearer ${TOKEN}"

# With pagination
curl -X GET "${BASE_URL}/api/v1/chatbots?page=1&page_size=20" \
  -H "Authorization: Bearer ${TOKEN}"

# Filter by status
curl -X GET "${BASE_URL}/api/v1/chatbots?status=active" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Create Chatbot

```bash
curl -X POST "${BASE_URL}/api/v1/chatbots" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Zamfara Health Assistant",
    "system_prompt": "You are the Zamfara Health Assistant, providing information about the Zamfara State Health Insurance Scheme and BHCPF integration. Help users understand their health rights, available services, and how to access care.",
    "welcome_message": "Sannu! Welcome to Zamfara Health Scheme. How may I assist you today?",
    "fallback_message": "I apologize, I do not have that information. Please contact Zamfara SHIA for assistance.",
    "brand_color": "#059669",
    "temperature": 0.7,
    "min_confidence": 0.8,
    "enable_citations": true,
    "enable_grounding": true,
    "domain_keywords": ["zamfara", "bhcpf", "health scheme", "primary healthcare", "insurance"]
  }'
```

### Get Chatbot Details

```bash
export BOT_ID="bot-uuid-here"

curl -X GET "${BASE_URL}/api/v1/chatbots/${BOT_ID}" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Update Chatbot

```bash
curl -X PATCH "${BASE_URL}/api/v1/chatbots/${BOT_ID}" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Updated Health Assistant",
    "system_prompt": "Updated system prompt...",
    "temperature": 0.8,
    "min_confidence": 0.75
  }'
```

### Delete (Archive) Chatbot

```bash
curl -X DELETE "${BASE_URL}/api/v1/chatbots/${BOT_ID}" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Chatbot State Transitions

```bash
# Activate
curl -X POST "${BASE_URL}/api/v1/chatbots/${BOT_ID}/activate" \
  -H "Authorization: Bearer ${TOKEN}"

# Pause
curl -X POST "${BASE_URL}/api/v1/chatbots/${BOT_ID}/pause" \
  -H "Authorization: Bearer ${TOKEN}"

# Archive
curl -X POST "${BASE_URL}/api/v1/chatbots/${BOT_ID}/archive" \
  -H "Authorization: Bearer ${TOKEN}"
```

---

## Error Handling

### Handling 401 Unauthorized

```bash
# Missing token
curl -X GET "${BASE_URL}/api/v1/agency/connections"
# Response: {"detail": "Not authenticated"}

# Invalid token
curl -X GET "${BASE_URL}/api/v1/agency/connections" \
  -H "Authorization: Bearer invalid_token"
# Response: {"detail": "Invalid authentication credentials"}
```

### Handling 404 Not Found

```bash
curl -X GET "${BASE_URL}/api/v1/agency/connections/non-existent-uuid" \
  -H "Authorization: Bearer ${TOKEN}"
# Response: {"detail": "Connection 'non-existent-uuid' not found."}
```

### Handling 409 Conflict

```bash
# Chatbot quota reached
curl -X POST "${BASE_URL}/api/v1/chatbots" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"name": "New Bot"}'
# Response: {"detail": "Chatbot quota reached (5)"}

# Invalid state transition
curl -X POST "${BASE_URL}/api/v1/chatbots/${BOT_ID}/activate" \
  -H "Authorization: Bearer ${TOKEN}"
# Response: {"detail": "Cannot transition from archived to active"}
```

### Handling 422 Validation Error

```bash
curl -X POST "${BASE_URL}/api/v1/agency/connections" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "display_name": "Test",
    "port": 99999
  }'
# Response: {"detail": [{"loc": ["body", "port"], "msg": "...", "type": "..."}]}
```

### Handling 429 Rate Limit

```bash
curl -X POST "${BASE_URL}/api/v1/agency/chat/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"query": "test"}'
# Response: {"detail": "Rate limit exceeded: 100 queries per hour..."}
# Headers: X-RateLimit-Remaining: 0, X-RateLimit-Reset: 2453
```

---

## Advanced Examples

### Batch Operations

```bash
#!/bin/bash

# Create multiple connections
CONNECTIONS='[
  {"name": "DB1", "host": "db1.zamfara.gov.ng"},
  {"name": "DB2", "host": "db2.zamfara.gov.ng"}
]'

echo "$CONNECTIONS" | jq -c '.[]' | while read conn; do
  name=$(echo $conn | jq -r '.name')
  host=$(echo $conn | jq -r '.host')
  
  curl -X POST "${BASE_URL}/api/v1/agency/connections" \
    -H "Authorization: Bearer ${TOKEN}" \
    -H "Content-Type: application/json" \
    -d "{
      \"display_name\": \"$name\",
      \"db_type\": \"mysql\",
      \"host\": \"$host\",
      \"port\": 3306,
      \"database_name\": \"health_data\",
      \"username\": \"user\",
      \"password\": \"pass\",
      \"ssl_mode\": \"require\"
    }"
done
```

### Export Data to CSV

```bash
# Query and convert to CSV
curl -X POST "${BASE_URL}/api/v1/agency/chat/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "List all claims from last month",
    "connection_id": "conn-uuid",
    "narrate": false
  }' | jq -r '.data[] | [.claim_id, .amount, .status, .created_at] | @csv'
```

### Monitor Rate Limits

```bash
#!/bin/bash

# Make request and capture headers
response=$(curl -s -D - -X POST "${BASE_URL}/api/v1/agency/chat/query" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"query": "test", "connection_id": "conn-uuid"}' \
  -o /dev/null)

# Extract rate limit headers
echo "$response" | grep -i "X-RateLimit"
```

---

## Tips & Best Practices

1. **Always use environment variables** for tokens and base URLs
2. **Handle rate limits** by checking `X-RateLimit-Remaining` header
3. **Use session IDs** for multi-turn conversations
4. **Test connections** before saving to avoid errors
5. **Monitor health endpoints** for service status
6. **Use SSL in production** - never use `ssl_mode: disable`

---

For more examples, see:
- [Python Examples](examples_python.py)
- [JavaScript Examples](examples_javascript.js)
