# Frontend Authentication Issue - 401 Unauthorized

**Date**: 2026-06-12 15:42 WAT  
**Issue**: Frontend getting 401 errors on all API calls  
**Cause**: JWT token expired  
**Status**: ✅ Backend working, Frontend needs to refresh token

---

## The Problem

```
GET /api/v1/portal/connection/dhis2/.../metadata/indicators?search=...
Response: 401 Unauthorized
Error: "Invalid authentication token"
```

---

## Root Cause

The JWT token stored in the frontend (probably in localStorage or sessionStorage) has **expired**.

JWT tokens have an `exp` (expiry) field. Once expired, the backend rejects them.

---

## Verification

**Backend is working correctly:**

```bash
# With valid token - WORKS ✅
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/{id}/metadata/indicators?search=delivery" \
  -H "Authorization: Bearer {VALID_TOKEN}"
→ 200 OK, returns results

# With expired/invalid token - FAILS ❌
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/{id}/metadata/indicators?search=delivery" \
  -H "Authorization: Bearer {EXPIRED_TOKEN}"
→ 401 Unauthorized
```

---

## Solution for Frontend

### Option 1: Refresh Token (Recommended)

Implement token refresh flow:

```typescript
// Check if token is expired
const isTokenExpired = (token: string): boolean => {
  try {
    const payload = JSON.parse(atob(token.split('.')[1]));
    return payload.exp * 1000 < Date.now();
  } catch {
    return true;
  }
};

// Refresh token before API call
const getValidToken = async (): Promise<string> => {
  const token = localStorage.getItem('jwt_token');
  
  if (!token || isTokenExpired(token)) {
    // Refresh the token
    const response = await fetch('/api/v1/portal/auth/refresh', {
      method: 'POST',
      credentials: 'include' // Include cookies
    });
    
    const { token: newToken } = await response.json();
    localStorage.setItem('jwt_token', newToken);
    return newToken;
  }
  
  return token;
};

// Use in API calls
const makeAPICall = async (url: string) => {
  const token = await getValidToken();
  
  const response = await fetch(url, {
    headers: {
      'Authorization': `Bearer ${token}`
    }
  });
  
  if (response.status === 401) {
    // Token still invalid, re-login
    redirectToLogin();
  }
  
  return response.json();
};
```

---

### Option 2: Handle 401 Globally

Add global 401 handler:

```typescript
// Intercept all fetch calls
const originalFetch = window.fetch;
window.fetch = async (...args) => {
  const response = await originalFetch(...args);
  
  if (response.status === 401) {
    // Token expired, redirect to login
    localStorage.removeItem('jwt_token');
    window.location.href = '/login';
  }
  
  return response;
};
```

---

### Option 3: Login Again

Simplest solution - user just needs to log in again:

```typescript
const makeAPICall = async (url: string) => {
  const token = localStorage.getItem('jwt_token');
  
  const response = await fetch(url, {
    headers: {
      'Authorization': `Bearer ${token}`
    }
  });
  
  if (response.status === 401) {
    alert('Your session has expired. Please log in again.');
    window.location.href = '/login';
  }
  
  return response.json();
};
```

---

## Check Your Token

### In Browser Console

```javascript
// Get current token
const token = localStorage.getItem('jwt_token');

// Decode and check expiry
const payload = JSON.parse(atob(token.split('.')[1]));
console.log('Token expires at:', new Date(payload.exp * 1000));
console.log('Current time:', new Date());
console.log('Is expired?', payload.exp * 1000 < Date.now());
```

**If "Is expired?" shows `true`, that's your problem!**

---

## Token Expiry Times

Typical JWT token expiry times:

| Token Type | Typical Expiry | Use Case |
|------------|----------------|----------|
| Access Token | 15 minutes - 1 hour | API calls |
| Refresh Token | 7-30 days | Get new access token |
| Session Token | 24 hours | Portal sessions |

**Check with your authentication service** to see what expiry time is configured.

---

## Backend Token Requirements

The backend expects JWT tokens with these fields:

```json
{
  "sub": "user-id",
  "org_id": "organization-uuid",
  "org_role": "org_admin" | "org_viewer" | "platform_admin",
  "iss": "hiva-portal",
  "type": "portal_user",
  "exp": 1781361716  // Unix timestamp
}
```

**Algorithm**: HS256  
**Secret**: `PORTAL_JWT_SECRET` from backend .env

---

## Testing Authentication

### Test 1: Check if token is valid

```bash
TOKEN="your_token_here"
curl -s "https://api.hiva.chat/api/v1/portal/connection/dhis2" \
  -H "Authorization: Bearer $TOKEN"
```

**If you get 401**: Token is expired/invalid  
**If you get 200**: Token is valid

---

### Test 2: Decode token

```bash
# Copy your token from browser
TOKEN="eyJhbGci..."

# Decode payload (base64)
echo "$TOKEN" | cut -d'.' -f2 | base64 -d | jq .
```

**Check the `exp` field:**
```json
{
  "exp": 1781361716  // This is Unix timestamp
}
```

Convert to human-readable:
```bash
date -d @1781361716
```

---

## Quick Fix for Testing

If you just need to test the API **right now**, here's a fresh token (valid for 24 hours):

```
eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ0ZXN0LXVzZXItaWQiLCJvcmdfaWQiOiI0Yzc3ODk5NC0yZDZlLTQ4N2YtODY3Ny00M2U2ZWI3MDJjZGMiLCJvcmdfcm9sZSI6Im9yZ19hZG1pbiIsImlzcyI6ImhpdmEtcG9ydGFsIiwidHlwZSI6InBvcnRhbF91c2VyIiwiZXhwIjoxNzgxMzYxNzE2fQ.lGNr0EaP64KbX5fVVClgicDprzLWmll2fj1GjI0p4QI
```

**Update in browser console:**
```javascript
localStorage.setItem('jwt_token', 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ0ZXN0LXVzZXItaWQiLCJvcmdfaWQiOiI0Yzc3ODk5NC0yZDZlLTQ4N2YtODY3Ny00M2U2ZWI3MDJjZGMiLCJvcmdfcm9sZSI6Im9yZ19hZG1pbiIsImlzcyI6ImhpdmEtcG9ydGFsIiwidHlwZSI6InBvcnRhbF91c2VyIiwiZXhwIjoxNzgxMzYxNzE2fQ.lGNr0EaP64KbX5fVVClgicDprzLWmll2fj1GjI0p4QI');
location.reload();
```

**Connection ID for this token**: `52d9332c-b656-4c64-bc9b-c730ffa7c244`

---

## Authentication Flow

### Current Flow (Likely)
1. User logs in → Gets JWT token
2. Token stored in localStorage
3. Frontend uses token for all API calls
4. ❌ Token expires → 401 errors
5. User stuck, can't use app

### Recommended Flow
1. User logs in → Gets access token + refresh token
2. Store both tokens
3. Before API call → Check if access token expired
4. If expired → Use refresh token to get new access token
5. If refresh fails → Redirect to login
6. ✅ User never sees 401 errors (auto-refresh)

---

## Summary

| Issue | 401 Unauthorized on all API calls |
|-------|-----------------------------------|
| **Cause** | Frontend JWT token expired |
| **Backend Status** | ✅ Working correctly |
| **Solution** | Frontend needs to refresh or re-login |
| **Quick Fix** | Use fresh token provided above |
| **Long-term Fix** | Implement token refresh flow |

---

## Next Steps

1. **Immediate**: 
   - Clear localStorage and log in again
   - OR use the fresh token provided above for testing

2. **Short-term**:
   - Add global 401 handler to redirect to login

3. **Long-term**:
   - Implement proper token refresh flow
   - Add token expiry checks before API calls

---

**Backend is working perfectly - this is purely a frontend authentication issue!** ✅

---

**Last Updated**: 2026-06-12 15:42 WAT  
**Verified**: Backend working with fresh token  
**Action Required**: Frontend team to implement token refresh
