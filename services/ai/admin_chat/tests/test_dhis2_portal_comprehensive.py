# DHIS2 Portal - Comprehensive QA, Security & Performance Test Plan

## Phase 1: Discovery & Mapping

### 1.1 Application Architecture

**Technology Stack:**
- Backend: FastAPI (Python 3.x)
- Database: PostgreSQL (asyncpg) + platform DB
- Cache: Redis
- LLM: Groq/RunPod
- Auth: JWT (RS256)
- Encryption: Fernet (CredentialCrypto)

### 1.2 Complete Route Map

#### DHIS2 Portal Routes (21 endpoints)
| Method | Endpoint | Auth | Purpose |
|--------|----------|------|---------|
| POST | `/api/v1/portal/auth/register` | X-Master-Key | Org registration |
| POST | `/api/v1/portal/connection/dhis2` | X-API-Key (org_admin) | Create DHIS2 connection |
| GET | `/api/v1/portal/connection/dhis2` | X-API-Key (org_member) | List connections |
| POST | `/api/v1/portal/connection/dhis2/{conn_id}/test` | X-API-Key (org_admin) | Test connection |
| DELETE | `/api/v1/portal/connection/dhis2/{conn_id}` | X-API-Key (org_admin) | Revoke connection |
| POST | `/api/v1/portal/hiva-agent/schedule` | X-API-Key (org_admin) | Create schedule |
| GET | `/api/v1/portal/hiva-agent/schedule` | X-API-Key (org_member) | List schedules |
| DELETE | `/api/v1/portal/hiva-agent/schedule/{sched_id}` | X-API-Key (org_admin) | Delete schedule |
| POST | `/api/v1/portal/export/pdf` | X-API-Key (org_member) | Generate PDF |
| POST | `/api/v1/portal/export/pptx` | X-API-Key (org_member) | Generate PPTX |
| POST | `/api/v1/portal/report-builder/query` | X-API-Key (org_admin) | Analytics query |
| GET | `/api/v1/portal/report-builder/indicators` | X-API-Key (org_member) | Search indicators |
| GET | `/api/v1/portal/report-builder/data-elements` | X-API-Key (org_member) | Search data elements |
| GET | `/api/v1/portal/report-builder/org-units` | X-API-Key (org_member) | Search org units |
| POST | `/api/v1/portal/report-builder/{id}/refresh-cache` | X-API-Key (org_admin) | Refresh metadata |
| POST | `/api/v1/portal/report-builder/nl-query` | X-API-Key (org_admin) | NL query |
| GET | `/api/v1/portal/report-builder/periods` | X-API-Key (org_member) | List periods |
| POST | `/api/v1/portal/chat/query` | X-API-Key (org_member) | Chat query |
| GET | `/api/v1/portal/chat/session/{id}` | X-API-Key (org_member) | Session context |
| GET | `/api/v1/portal/chat/health` | X-API-Key (org_member) | Health check |

#### Agency DB Routes (9 endpoints)
| Method | Endpoint | Auth | Purpose |
|--------|----------|------|---------|
| POST | `/api/v1/agency/connections/test` | JWT (org_admin) | Test before save |
| GET | `/api/v1/agency/connections` | JWT (org_member) | List connections |
| POST | `/api/v1/agency/connections` | JWT (org_admin) | Create connection |
| GET | `/api/v1/agency/connections/{id}` | JWT (org_member) | Get connection |
| PATCH | `/api/v1/agency/connections/{id}` | JWT (org_admin) | Update connection |
| DELETE | `/api/v1/agency/connections/{id}` | JWT (org_admin) | Delete connection |
| POST | `/api/v1/agency/connections/{id}/test` | JWT (org_admin) | Test existing |
| POST | `/api/v1/agency/connections/{id}/refresh-schema` | JWT (org_member) | Refresh schema |
| GET | `/api/v1/agency/connections/{id}/schema` | JWT (org_member) | Get cached schema |

### 1.3 Database Tables

**Portal Tables (Migration 005):**
- `dhis2_connections` - DHIS2 connection configs
- `hiva_schedules` - Scheduled report configs
- `dhis2_indicator_cache` - Cached indicators
- `dhis2_data_element_cache` - Cached data elements
- `dhis2_org_unit_cache` - Cached org units

### 1.4 Environment Variables

| Variable | Required | Purpose |
|----------|-----------|---------|
| `PLATFORM_DB_URL` | Yes | Platform PostgreSQL |
| `JWT_SECRET` | Yes | JWT validation |
| `PLATFORM_MASTER_KEY` | Yes | Org registration |
| `GROQ_API_KEY` | No | LLM for chat |
| `REDIS_URL` | No | Cache/sessions |
| `VAULT_ADDR` | No | Credential encryption |
| `ENCRYPTION_KEY` | No | Fallback encryption |

### 1.5 User Roles

| Role | Permissions |
|------|-------------|
| `platform_admin` | Full system access |
| `org_admin` | Manage org, connections, schedules |
| `org_member` | Read connections, query data, export |

---

## Phase 2: Functional Testing Checklist

### 2.1 DHIS2 Connection Management

- [ ] Create connection with valid credentials
- [ ] Create connection with invalid URL (non-HTTPS)
- [ ] Create connection with wrong credentials
- [ ] List all connections for org
- [ ] Test existing connection
- [ ] Delete/revoke connection
- [ ] Verify credentials encrypted at rest

### 2.2 Report Builder - Dropdown Mode

- [ ] Search indicators dropdown
- [ ] Search data elements dropdown
- [ ] Search org units dropdown
- [ ] Get period options
- [ ] Execute query with explicit params
- [ ] Query with multiple indicators
- [ ] Query with invalid indicator code
- [ ] Query with invalid period
- [ ] Query with invalid org unit

### 2.3 Natural Language Queries

- [ ] "Show TB cases"
- [ ] "Show coverage for last quarter"
- [ ] "What data do we have?"
- [ ] "Show everything"
- [ ] "Trend over time"
- [ ] Query with program filter
- [ ] Empty result handling

### 2.4 Chat Endpoint

- [ ] Single query
- [ ] Query with session ID
- [ ] Response matches agency chat format
- [ ] Visualization type detection
- [ ] Error handling

### 2.5 Scheduled Reports

- [ ] Create daily schedule
- [ ] Create weekly schedule
- [ ] List schedules
- [ ] Delete schedule
- [ ] Schedule runs at correct time

### 2.6 Export

- [ ] Generate PDF with data
- [ ] Generate PPTX with data
- [ ] Export with empty data
- [ ] Export with large dataset

### 2.7 Auth & Permissions

- [ ] Register org with valid master key
- [ ] Register org with invalid master key
- [ ] Access with valid API key
- [ ] Access with expired API key
- [ ] Access with no API key
- [ ] org_member cannot create connections
- [ ] org_member cannot delete schedules
- [ ] org_admin can do all

---

## Phase 3: Edge Cases & Security

### 3.1 Input Validation

- [ ] Empty connection_id
- [ ] Connection ID not found (404)
- [ ] Invalid UUID format
- [ ] Connection ID from different org (403)
- [ ] Empty question in chat
- [ ] Question > 1000 chars
- [ ] SQL injection in question
- [ ] XSS in question
- [ ] Period with special chars
- [ ] Indicator code with quotes

### 3.2 Security Tests

- [ ] No credentials in response
- [ ] No API keys in logs
- [ ] No passwords in logs
- [ ] CORS allows only approved origins
- [ ] CSRF protection (if applicable)
- [ ] Rate limiting on sensitive endpoints
- [ ] IDOR - access other org's connection
- [ ] JWT tampering attempt
- [ ] Mass assignment prevention

### 3.3 Error Handling

- [ ] DHIS2 instance unreachable
- [ ] DHIS2 returns 500
- [ ] DHIS2 returns 401
- [ ] Network timeout
- [ ] Database connection failure
- [ ] Redis unavailable

---

## Phase 4-8: Implementation Notes

Given the scope, I'll create test files that can be run to verify each component. Here's a comprehensive test file that covers the critical paths:

```python
# test_dhis2_portal_comprehensive.py
# Run with: cd /root/hiva/services/ai/admin_chat && python -m pytest test_dhis2_portal_comprehensive.py -v
```

---

## Test Execution Guide

To run the full test suite:

1. **Unit Tests**: Run individual service tests
2. **Integration Tests**: Run API endpoint tests  
3. **Security Tests**: Run auth and permission tests
4. **Performance Tests**: Run load tests

**Coverage Target:** 100% of DHIS2 Portal endpoints

---

## Known Gaps & Limitations

1. **Frontend Testing**: Not covered in this backend-focused test plan
2. **Cross-browser**: Requires manual testing
3. **Dark mode**: UI-specific, not backend
4. **Accessibility**: UI-specific

---

## Critical Issues Found

[TO BE COMPLETED AFTER TESTING]

- Critical: 
- High:
- Medium:
- Low:

---

## Performance Metrics

[TO BE COMPLETED AFTER LOAD TESTING]

- P50 Response Time:
- P90 Response Time:
- P99 Response Time:
- Max Concurrent Users:
- Memory Usage:
- CPU Usage:

---

## Recommended Fixes

[TO BE COMPLETED AFTER ANALYSIS]

1. 
2. 
3.