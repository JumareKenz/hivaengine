# 🚀 Quick Start: Frontend Changes for Intelligent NLQ

**Status:** ✅ Backend is LIVE and ready  
**Time to implement:** 30-60 minutes for basic integration

---

## ✨ What You Get

1. **Auto-detect periods** from queries like "last 3 months" → `LAST_3_MONTHS`
2. **Search and suggest indicators** when user mentions "ANC" or "malaria"
3. **Find org units** when user says "in Kaduna"
4. **Helpful error messages** instead of generic "not found"

---

## 🎯 Minimum Viable Change (5 lines of code)

**File:** `NLQueryWidget.tsx` (or wherever you call the interpret endpoint)

```typescript
// BEFORE
body: JSON.stringify({
  messages: [{ role: 'user', content: question }]
})

// AFTER
body: JSON.stringify({
  messages: [{ role: 'user', content: question }],
  connection_id: connectionId,                    // ADD THIS
  context: {                                       // ADD THIS
    selectedIndicators: selectedIndicators,
    selectedOrgUnits: selectedOrgUnits,
    selectedPeriod: selectedPeriod
  }
})
```

That's it! Now the backend will:
- Detect what's missing
- Search for matching indicators/org units
- Parse periods from natural language
- Return suggestions in the response

---

## 📥 Response Format

**New fields in response:**

```typescript
{
  content: string,              // Same as before (AI response)
  usage: {...},                 // Same as before
  model: string,                // Same as before
  latency_ms: number,           // Same as before
  
  // NEW:
  validation?: {
    is_valid: boolean,          // false if required fields missing
    missing: string[],          // e.g., ["indicators", "period"]
    suggestions: [              // What to show user
      {
        field: "period",
        message: "Detected period: last 3 months",
        value: "LAST_3_MONTHS"  // Auto-apply this
      },
      {
        field: "indicators",
        message: "Found 3 indicators matching 'ANC'",
        options: [              // Show these in a dropdown/modal
          { id: "Uvn6LCg7dVU", name: "ANC 1 Coverage", type: "indicator" },
          { id: "sB79w2hiLp8", name: "ANC 4 Coverage", type: "indicator" }
        ]
      }
    ],
    can_auto_resolve: true      // true = we found suggestions
  }
}
```

---

## 🎨 Display Suggestions (Simple Version)

```typescript
const handleResponse = (response: NLQResponse) => {
  // Show AI response as usual
  setAiResponse(response.content);
  
  // NEW: Handle validation suggestions
  if (response.validation?.suggestions) {
    response.validation.suggestions.forEach(sug => {
      
      // Auto-apply period
      if (sug.field === 'period' && sug.value) {
        setSelectedPeriod(sug.value);
        toast.success(`Applied: ${sug.value}`);
      }
      
      // Show indicator options
      if (sug.field === 'indicators' && sug.options) {
        toast.info(
          <div>
            <p>{sug.message}</p>
            {sug.options.slice(0, 3).map(opt => (
              <button onClick={() => addIndicator(opt)}>
                + {opt.name}
              </button>
            ))}
          </div>
        );
      }
    });
  }
};
```

---

## 🧪 Test It

**1. Period detection:**
```
User: "show malaria cases for last year"
→ Backend detects: period = "LAST_YEAR"
→ Frontend auto-applies it to dropdown
```

**2. Indicator search:**
```
User: "show ANC coverage"
→ Backend searches metadata
→ Returns: "ANC 1 Coverage", "ANC 4 Coverage", "ANC 1-4 Dropout Rate"
→ Frontend shows: "Found 3 indicators. Which ones?"
```

**3. Missing fields:**
```
User: "show data"
→ Backend validates: missing ["indicators", "orgUnits", "period"]
→ Frontend shows: "Please select: indicators, org units, period"
```

---

## 📝 Example Implementation

**Full example with Material-UI:**

```typescript
import { useState } from 'react';
import { Snackbar, Alert, Button, Chip, Box } from '@mui/material';

const NLQueryWidget = () => {
  const [validation, setValidation] = useState(null);
  
  const askHiva = async (question: string) => {
    const res = await fetch('/api/v1/portal/dhis2/nlq/interpret', {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${token}`,
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        messages: [{ role: 'user', content: question }],
        connection_id: connectionId,
        context: {
          selectedIndicators,
          selectedOrgUnits,
          selectedPeriod
        }
      })
    });
    
    const data = await res.json();
    setValidation(data.validation);
    
    // Auto-apply period
    const periodSuggestion = data.validation?.suggestions?.find(
      s => s.field === 'period' && s.value
    );
    if (periodSuggestion) {
      setSelectedPeriod(periodSuggestion.value);
    }
    
    return data;
  };
  
  return (
    <Box>
      {/* Show validation chips */}
      {validation?.suggestions?.map(sug => (
        <Chip
          key={sug.field}
          label={sug.message}
          color={sug.value ? 'success' : 'info'}
          onClick={() => sug.options && showModal(sug)}
        />
      ))}
      
      {/* Rest of your UI */}
    </Box>
  );
};
```

---

## ❓ FAQs

**Q: Will this break existing functionality?**  
A: No. All changes are backward compatible. If you don't send `connection_id` and `context`, it works exactly as before.

**Q: What if the connection doesn't have metadata cached?**  
A: Backend handles gracefully. Returns validation with messages but no options. User can still use dropdowns.

**Q: Do I need to show all suggestions?**  
A: No. Start simple:
- Auto-apply `period` if `value` present
- Show a simple alert for `indicators` and `orgUnits` options
- Iterate based on user feedback

**Q: What about the `/chat/query` endpoint?**  
A: No changes needed! Enhanced error messages are already in the `answer`/`narration` field. Just render them (use markdown renderer for better formatting).

---

## 🎯 Next Steps

1. **5 minutes:** Add `connection_id` and `context` to API call
2. **10 minutes:** Display `validation.missing` if present
3. **15 minutes:** Auto-apply detected periods
4. **30 minutes:** Add simple alerts for indicator/org unit suggestions
5. **Future:** Build full suggestion modal with multi-select

---

## 📚 Full Documentation

- **Backend details:** `/opt/hiva/findings/intelligent-nlq-enhancements.md`
- **Frontend guide:** `/opt/hiva/findings/FRONTEND_INTEGRATION_GUIDE.md`
- **API docs:** `http://localhost:8001/docs`

---

## ✅ Ready to Start

The backend is live and waiting for you! Start with the 5-line change above, test it, and iterate from there.

**Any questions?** Check the full integration guide or test the API directly at `/docs`.
