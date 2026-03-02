# Frontend API Keys Report

**Generated:** 2026-02-21  
**Platform URL:** `https://api.hiva.chat` (Production) / `http://localhost:8400` (Local)  
**Report Version:** 1.0

---

## 🔑 API Keys for All States

| # | State | Organization ID | Chatbot Slug | API Key (X-API-Key) |
|---|-------|-----------------|--------------|---------------------|
| 1 | **Adamawa** | `80cc3e27-554c-4d08-9265-5389138d5b88` | `adm-health-assistant` | `cp_Q1vMtvyarNmL1tVaLy7hRLcHtooiX8-IOHFeKMP_z8A` |
| 2 | **FCT (Abuja)** | `ac03735e-3d55-45d8-8819-9e79fcf8a0e4` | `fct-health-assistant` | `cp_R30osyE21dTKaWUu8x_u6b8FQ15ySt7oB6RCO2nrhLo` |
| 3 | **Kaduna** | `f7078523-1cbe-4937-9a79-5e98c2068605` | `kad-health-assistant` | `cp_aV0UHKYfyRNeoQ7-X0PGKR0KG-oZQNKxd3MDzH1XBWg` |
| 4 | **Kano** | `708058ca-7907-48bb-b9c5-138264bf759f` | `kan-health-assistant` | `cp_Rrdo5Pb2rTgJ0lXS-1jjd-t9PFCqvvVsuMvoQ1zhFqU` |
| 5 | **Kogi** | `7d2b508b-fca5-4eda-8f4a-27507b5f20ea` | `kog-health-assistant` | `cp_FghZ1X7HoPyWtuHcM5P7Z0k81XI8V_sHbf3Scs_9W7M` |
| 6 | **Osun** | `aabe0acc-7f3e-484a-a250-a1e4caa1ade3` | `ohis-assistant` | `cp_F5NfneseYX6_8OkqiXKAruY9RQLmZSsC_3tYHP48Za0` |
| 7 | **Rivers** | `7ad6a26e-6a49-486a-9b3d-24cca20ddcaa` | `riv-health-assistant` | `cp_IGpamw_MO8XNxcOGEv4XxtxYrfkh_4MS32SOgBcOSD0` |
| 8 | **Sokoto** | `b30c0117-481d-4bb3-bbef-2be56e3bf9b5` | `sok-health-assistant` | `cp_2LuDs_6hpK7GixvXucjhFRoedxZMN2mXa38Bc1U00Bg` |
| 9 | **Zamfara** | `ecb78e13-28ba-44c1-aabe-a544304bda69` | `zam-health-assistant` | `cp_xG0WwEDGGMBF-fQLpb21H8a06cqXgrKOrG0BmsdnrIk` |

---

## 📋 State Configuration Data

```javascript
const STATE_CONFIG = {
  adamawa: {
    name: "Adamawa State Health Insurance Agency",
    orgId: "80cc3e27-554c-4d08-9265-5389138d5b88",
    chatbotSlug: "adm-health-assistant",
    apiKey: "cp_Q1vMtvyarNmL1tVaLy7hRLcHtooiX8-IOHFeKMP_z8A",
    status: "Active",
    hasData: false
  },
  fct: {
    name: "FCT Health Insurance Agency",
    orgId: "ac03735e-3d55-45d8-8819-9e79fcf8a0e4",
    chatbotSlug: "fct-health-assistant",
    apiKey: "cp_R30osyE21dTKaWUu8x_u6b8FQ15ySt7oB6RCO2nrhLo",
    status: "Active",
    hasData: false
  },
  kaduna: {
    name: "Kaduna State Health Insurance Agency",
    orgId: "f7078523-1cbe-4937-9a79-5e98c2068605",
    chatbotSlug: "kad-health-assistant",
    apiKey: "cp_aV0UHKYfyRNeoQ7-X0PGKR0KG-oZQNKxd3MDzH1XBWg",
    status: "Active",
    hasData: false
  },
  kano: {
    name: "Kano State Health Insurance Agency",
    orgId: "708058ca-7907-48bb-b9c5-138264bf759f",
    chatbotSlug: "kan-health-assistant",
    apiKey: "cp_Rrdo5Pb2rTgJ0lXS-1jjd-t9PFCqvvVsuMvoQ1zhFqU",
    status: "Active",
    hasData: false
  },
  kogi: {
    name: "Kogi State Health Insurance Agency",
    orgId: "7d2b508b-fca5-4eda-8f4a-27507b5f20ea",
    chatbotSlug: "kog-health-assistant",
    apiKey: "cp_FghZ1X7HoPyWtuHcM5P7Z0k81XI8V_sHbf3Scs_9W7M",
    status: "Active",
    hasData: false
  },
  osun: {
    name: "Osun State Health Insurance Scheme (OSHIS)",
    orgId: "aabe0acc-7f3e-484a-a250-a1e4caa1ade3",
    chatbotSlug: "ohis-assistant",
    apiKey: "cp_F5NfneseYX6_8OkqiXKAruY9RQLmZSsC_3tYHP48Za0",
    status: "Active",
    hasData: true,
    documents: 4,
    chunks: 87
  },
  rivers: {
    name: "Rivers State Health Insurance Agency",
    orgId: "7ad6a26e-6a49-486a-9b3d-24cca20ddcaa",
    chatbotSlug: "riv-health-assistant",
    apiKey: "cp_IGpamw_MO8XNxcOGEv4XxtxYrfkh_4MS32SOgBcOSD0",
    status: "Active",
    hasData: false
  },
  sokoto: {
    name: "Sokoto State Health Insurance Agency",
    orgId: "b30c0117-481d-4bb3-bbef-2be56e3bf9b5",
    chatbotSlug: "sok-health-assistant",
    apiKey: "cp_2LuDs_6hpK7GixvXucjhFRoedxZMN2mXa38Bc1U00Bg",
    status: "Active",
    hasData: false
  },
  zamfara: {
    name: "Zamfara State Health Insurance (ZAMCHEMA)",
    orgId: "ecb78e13-28ba-44c1-aabe-a544304bda69",
    chatbotSlug: "zam-health-assistant",
    apiKey: "cp_xG0WwEDGGMBF-fQLpb21H8a06cqXgrKOrG0BmsdnrIk",
    status: "Active",
    hasData: true,
    documents: 2,
    chunks: 282
  }
};

export default STATE_CONFIG;
```

---

## 🔌 API Endpoints

### Base URL
```
Production:  https://api.hiva.chat/api/v1
Local:       http://localhost:8400/api/v1
```

### Public Endpoints (No Auth Required)
| Endpoint | Method | Description |
|----------|--------|-------------|
| `/chat/{slug}` | POST | Send message to chatbot |
| `/chat/{slug}/config` | GET | Get chatbot configuration |
| `/widget/{slug}/config.json` | GET | Widget configuration |

### Authenticated Endpoints (Requires X-API-Key Header)
| Endpoint | Method | Description |
|----------|--------|-------------|
| `/chatbots` | GET | List organization's chatbots |
| `/chatbots/{id}` | GET | Get chatbot details |
| `/chatbots/{id}/documents` | GET | List uploaded documents |
| `/chatbots/{id}/conversations` | GET | View conversations |
| `/analytics/chatbots/{id}/summary` | GET | Get analytics summary |

---

## 💻 Frontend Implementation Examples

### 1. Fetch Chatbot List (Requires Auth)
```javascript
const BASE_URL = 'https://api.hiva.chat/api/v1';

// Get chatbots for a specific state
async function getChatbots(stateKey) {
  const state = STATE_CONFIG[stateKey];
  
  const response = await fetch(`${BASE_URL}/chatbots`, {
    headers: {
      'X-API-Key': state.apiKey,
      'Content-Type': 'application/json'
    }
  });
  
  if (!response.ok) {
    throw new Error(`HTTP error! status: ${response.status}`);
  }
  
  return await response.json();
}

// Usage
getChatbots('osun')
  .then(data => console.log(data))
  .catch(error => console.error('Error:', error));
```

### 2. Send Message to Chatbot (Public - No Auth)
```javascript
async function sendMessage(stateKey, message, userId) {
  const state = STATE_CONFIG[stateKey];
  
  const response = await fetch(`${BASE_URL}/chat/${state.chatbotSlug}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      message: message,
      external_user_id: userId,
      channel: 'web'
    })
  });
  
  return await response.json();
}

// Usage
sendMessage('osun', 'What drugs are covered for malaria?', 'user-123')
  .then(data => console.log(data));
```

### 3. Get Chatbot Configuration (Public)
```javascript
async function getChatbotConfig(stateKey) {
  const state = STATE_CONFIG[stateKey];
  
  const response = await fetch(`${BASE_URL}/chat/${state.chatbotSlug}/config`);
  return await response.json();
}
```

### 4. Get Analytics (Requires Auth)
```javascript
async function getAnalytics(stateKey, chatbotId) {
  const state = STATE_CONFIG[stateKey];
  
  const response = await fetch(`${BASE_URL}/analytics/chatbots/${chatbotId}/summary`, {
    headers: {
      'X-API-Key': state.apiKey
    }
  });
  
  return await response.json();
}
```

### 5. React Hook Example
```javascript
import { useState, useEffect } from 'react';
import STATE_CONFIG from './stateConfig';

const BASE_URL = 'https://api.hiva.chat/api/v1';

export function useChatbots(stateKey) {
  const [chatbots, setChatbots] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  
  const state = STATE_CONFIG[stateKey];
  
  useEffect(() => {
    if (!state) {
      setError('Invalid state key');
      setLoading(false);
      return;
    }
    
    fetch(`${BASE_URL}/chatbots`, {
      headers: { 'X-API-Key': state.apiKey }
    })
      .then(res => {
        if (res.status === 401) throw new Error('Unauthorized - Invalid API Key');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then(data => {
        setChatbots(data);
        setLoading(false);
      })
      .catch(err => {
        setError(err.message);
        setLoading(false);
      });
  }, [stateKey]);
  
  return { chatbots, loading, error };
}
```

---

## ⚠️ Important Security Notes

1. **Store API Keys Securely**
   - Never commit API keys to version control
   - Use environment variables for production
   - Consider using a backend proxy for sensitive operations

2. **Environment Variables Setup**
   ```bash
   # .env file (add to .gitignore!)
   REACT_APP_ADAMAWA_API_KEY=cp_Q1vMtvyarNmL1tVaLy7hRLcHtooiX8-IOHFeKMP_z8A
   REACT_APP_FCT_API_KEY=cp_R30osyE21dTKaWUu8x_u6b8FQ15ySt7oB6RCO2nrhLo
   # ... etc for all states
   ```

3. **Key Expiration**
   - All keys expire on: **February 21, 2027**
   - Renew keys before expiration using Platform Admin API

4. **Rate Limiting**
   - Implement rate limiting on your frontend
   - Cache responses where appropriate

---

## 📊 Data Availability Status

| State | Documents | Chunks | Status |
|-------|-----------|--------|--------|
| Osun | 4 | 87 | ✅ Ready for production |
| Zamfara | 2 | 282 | ✅ Ready for production |
| All others | 0 | 0 | ⚠️ Placeholder (needs data) |

---

## 🔧 Troubleshooting

### 401 Unauthorized Error
- Ensure `X-API-Key` header is set correctly
- Check that the key matches the organization
- Verify key hasn't expired

### 404 Not Found
- Verify chatbot slug is correct
- Check organization ID matches

### CORS Errors
- Ensure `Content-Type: application/json` header is set
- Use proper HTTP methods (GET, POST, etc.)

---

## 📞 Support

- **Platform Admin Key:** `oshis-platform-admin-key-2025`
- **API Documentation:** `https://api.hiva.chat/docs`
- **Internal Docs:** `/opt/hiva/docs/STATE_CHATBOT_LOGINS.md`

---

**Last Updated:** 2026-02-21  
**Generated By:** API Key Generator Script
