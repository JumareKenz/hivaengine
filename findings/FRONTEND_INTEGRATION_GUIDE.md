# Frontend Integration Guide: Intelligent NLQ Enhancements

**Status:** ✅ **LIVE** — All backend changes are deployed and available  
**Date:** 2026-06-17

---

## ✅ What's Live Now

1. **Enhanced `/api/v1/portal/dhis2/nlq/interpret` endpoint**
   - Accepts `connection_id` and `context` fields
   - Returns `validation` and `metadata_searched` fields
   - Performs intelligent metadata search and period detection

2. **Enhanced `/api/v1/portal/chat/query` endpoint**
   - Returns specific, actionable error messages
   - Tells users exactly what's missing and how to fix it

3. **Fixed org unit level mapping**
   - Level 3 = LGA ✅
   - Level 4 = Ward ✅
   - Level 5 = Community ✅
   - Level 6 = Health Facility ✅

---

## 🎯 Frontend Changes Required

### **Option 1: Minimal Changes (Backward Compatible)**

**No code changes needed.** The enhanced error messages will automatically show up in the UI when queries fail.

**What users will see:**
- Instead of "No data found" → detailed guidance on what was searched and what to try
- Instead of "No indicators found" → helpful examples and common indicator names

**To enable:** Just redeploy frontend, no code changes.

---

### **Option 2: Full Integration (Recommended)**

Enable intelligent query assistance with auto-suggestions and smart field population.

---

## 📝 Integration Steps

### **Step 1: Update API Call in NLQueryWidget**

**File:** Likely `components/dhis2/NLQueryWidget.tsx` or similar

**Current code (assumed):**
```typescript
const askHiva = async (question: string) => {
  const response = await fetch('/api/v1/portal/dhis2/nlq/interpret', {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${token}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      messages: [{ role: 'user', content: question }],
      temperature: 0,
      max_tokens: 500
    })
  });
  
  return response.json();
};
```

**Updated code:**
```typescript
const askHiva = async (question: string) => {
  const response = await fetch('/api/v1/portal/dhis2/nlq/interpret', {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${token}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      messages: [{ role: 'user', content: question }],
      connection_id: connectionId,           // NEW: Pass connection ID
      context: {                              // NEW: Pass current widget state
        selectedIndicators: selectedIndicators.map(i => ({
          id: i.id,
          name: i.name
        })),
        selectedOrgUnits: selectedOrgUnits.map(ou => ({
          id: ou.id,
          name: ou.name,
          level: ou.level
        })),
        selectedPeriod: selectedPeriod
      },
      temperature: 0,
      max_tokens: 500
    })
  });
  
  return response.json();
};
```

---

### **Step 2: Handle Validation Response**

**Add TypeScript types:**
```typescript
interface ValidationSuggestion {
  field: string;
  message: string;
  options?: Array<{ id: string; name: string; type?: string; level?: number }>;
  value?: string;
}

interface ValidationResult {
  is_valid: boolean;
  missing: string[];
  suggestions: ValidationSuggestion[];
  can_auto_resolve: boolean;
}

interface NLQResponse {
  content: string;
  usage: { input_tokens: number; output_tokens: number; total_tokens: number };
  model: string;
  latency_ms: number;
  validation?: ValidationResult;
  metadata_searched?: {
    suggestions: ValidationSuggestion[];
    can_auto_resolve: boolean;
  };
}
```

**Handle the response:**
```typescript
const handleUserQuery = async (question: string) => {
  const response: NLQResponse = await askHiva(question);
  
  // Step 1: Check if validation exists and has suggestions
  if (response.validation) {
    
    // Step 2: Handle auto-resolvable suggestions
    if (response.validation.can_auto_resolve) {
      response.validation.suggestions.forEach(suggestion => {
        
        // Auto-apply detected period
        if (suggestion.field === 'period' && suggestion.value) {
          setSelectedPeriod(suggestion.value);
          showToast(`Auto-detected period: ${suggestion.value}`, 'info');
        }
        
        // Show indicator suggestions
        if (suggestion.field === 'indicators' && suggestion.options) {
          showSuggestionModal({
            title: 'Found Indicators',
            message: suggestion.message,
            options: suggestion.options,
            onSelect: (selected) => {
              setSelectedIndicators([...selectedIndicators, ...selected]);
            }
          });
        }
        
        // Show org unit suggestions
        if (suggestion.field === 'orgUnits' && suggestion.options) {
          showSuggestionModal({
            title: 'Found Org Units',
            message: suggestion.message,
            options: suggestion.options,
            onSelect: (selected) => {
              setSelectedOrgUnits([...selectedOrgUnits, ...selected]);
            }
          });
        }
      });
    }
    
    // Step 3: Show what's still missing
    if (!response.validation.is_valid && response.validation.missing.length > 0) {
      showWarning({
        title: 'Missing Information',
        message: `To execute this query, please select: ${response.validation.missing.join(', ')}`,
        suggestions: response.validation.suggestions
      });
    }
  }
  
  // Step 4: Display LLM response as usual
  setAiResponse(response.content);
};
```

---

### **Step 3: Create Suggestion Modal Component**

**Component:** `components/dhis2/SuggestionModal.tsx`

```typescript
interface SuggestionModalProps {
  title: string;
  message: string;
  options: Array<{ id: string; name: string; type?: string; level?: number }>;
  onSelect: (selected: Array<{ id: string; name: string }>) => void;
  onCancel: () => void;
}

export const SuggestionModal: React.FC<SuggestionModalProps> = ({
  title,
  message,
  options,
  onSelect,
  onCancel
}) => {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  
  return (
    <Modal open onClose={onCancel}>
      <Box>
        <Typography variant="h6">{title}</Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 1, mb: 2 }}>
          {message}
        </Typography>
        
        <List>
          {options.map(option => (
            <ListItem
              key={option.id}
              button
              onClick={() => {
                const newSelected = new Set(selected);
                if (newSelected.has(option.id)) {
                  newSelected.delete(option.id);
                } else {
                  newSelected.add(option.id);
                }
                setSelected(newSelected);
              }}
            >
              <Checkbox checked={selected.has(option.id)} />
              <ListItemText
                primary={option.name}
                secondary={option.type ? `Type: ${option.type}` : option.level ? `Level: ${option.level}` : undefined}
              />
            </ListItem>
          ))}
        </List>
        
        <Box sx={{ mt: 2, display: 'flex', gap: 1, justifyContent: 'flex-end' }}>
          <Button onClick={onCancel}>Cancel</Button>
          <Button
            variant="contained"
            disabled={selected.size === 0}
            onClick={() => {
              const selectedOptions = options.filter(o => selected.has(o.id));
              onSelect(selectedOptions);
            }}
          >
            Add {selected.size} Selected
          </Button>
        </Box>
      </Box>
    </Modal>
  );
};
```

---

### **Step 4: Enhanced Error Display**

**For `/chat/query` endpoint (DHIS2 data queries):**

The enhanced error messages are already in the `answer` or `narration` fields. Just render them as markdown:

```typescript
const executeQuery = async (query: string) => {
  const response = await fetch('/api/v1/portal/chat/query', {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${token}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      query,
      connection_id: connectionId
    })
  });
  
  const data = await response.json();
  
  // Render narration/answer as markdown (supports bold, bullets, etc.)
  return (
    <ReactMarkdown>
      {data.answer || data.narration || 'No response'}
    </ReactMarkdown>
  );
};
```

**Install markdown renderer if not already:**
```bash
npm install react-markdown
# or
yarn add react-markdown
```

---

## 🎨 UX Recommendations

### **1. Smart Query Bar**

Show validation status as user types:

```typescript
<TextField
  label="Ask a question about your health data"
  value={query}
  onChange={(e) => setQuery(e.target.value)}
  helperText={
    validation?.missing.length > 0
      ? `Missing: ${validation.missing.join(', ')}`
      : validation?.can_auto_resolve
      ? '✓ I can help fill in the details'
      : ''
  }
  InputProps={{
    endAdornment: (
      <IconButton onClick={handleSubmit}>
        {validation?.can_auto_resolve ? <AutoAwesomeIcon /> : <SendIcon />}
      </IconButton>
    )
  }}
/>
```

### **2. Inline Suggestions**

Show suggestions as chips below the query input:

```typescript
{validation?.suggestions.map(suggestion => (
  <Chip
    key={suggestion.field}
    label={`${suggestion.field}: ${suggestion.message}`}
    onClick={() => handleSuggestionClick(suggestion)}
    icon={suggestion.value ? <CheckCircleIcon /> : <InfoIcon />}
    color={suggestion.value ? 'success' : 'default'}
  />
))}
```

### **3. Auto-Apply with Confirmation**

For auto-detected values (like periods), show a confirmation toast:

```typescript
if (suggestion.field === 'period' && suggestion.value) {
  toast.info(
    <Box>
      <Typography>Auto-detected period: <strong>{suggestion.value}</strong></Typography>
      <Button size="small" onClick={() => setSelectedPeriod(suggestion.value)}>
        Apply
      </Button>
    </Box>,
    { autoClose: false }
  );
}
```

---

## 📊 Example User Flows

### **Flow 1: User asks vague question**

**User types:** "show ANC coverage"

**System response:**
1. Validation detects missing: `["orgUnits", "period"]`
2. Searches metadata, finds 3 ANC indicators
3. Shows modal: "Found 3 indicators matching 'ANC coverage'. Select which ones you want."
4. User selects "ANC 1 Coverage"
5. System shows: "I added ANC 1 Coverage. Please also select an org unit and time period."

### **Flow 2: User provides complete query**

**User types:** "show ANC 1 coverage in Kaduna for last 3 months"

**System response:**
1. Validation detects: period = `LAST_3_MONTHS` (auto-applied)
2. Searches org units, finds "Kaduna State"
3. Searches indicators, finds "ANC 1 Coverage"
4. Shows modal: "I found these matches. Should I use them?"
5. User confirms → query executes with all fields populated

### **Flow 3: User query returns no data**

**User queries with valid selections but no data**

**System shows:**
```
No data found for your query. I searched for **ANC 1 Coverage** 
in **LAST_3_MONTHS** at **Kaduna State**. 

**Try:**
• Select a different time period - data may not be reported yet for recent months
• Check if Kaduna State has submitted data for this indicator
• Try a broader org unit (e.g., all states) to see where data exists
```

---

## 🧪 Testing Checklist

Before deploying frontend changes:

- [ ] Test with `connection_id` and `context` provided
- [ ] Test without `connection_id` (should work as before)
- [ ] Test with empty context (should detect missing fields)
- [ ] Test with partial context (e.g., indicators but no period)
- [ ] Test auto-period detection ("last year", "last 3 months")
- [ ] Test metadata search suggestions (show indicators/org units)
- [ ] Test enhanced error messages are displayed as markdown
- [ ] Test suggestion modal selection flow
- [ ] Test that existing queries still work (backward compatibility)

---

## 🔧 Configuration

**No environment variables needed.** The backend is already configured.

**API Endpoints:**
- `/api/v1/portal/dhis2/nlq/interpret` — Intelligent NLQ agent (enhanced)
- `/api/v1/portal/chat/query` — Data query execution (enhanced errors)

**Authentication:** Same as before (portal JWT token in Authorization header)

---

## 📞 Support

**Issues or questions?**
- Check `/opt/hiva/findings/intelligent-nlq-enhancements.md` for detailed backend documentation
- Test with `/tmp/test_intelligent_nlq.py` script for API validation
- Check logs at `/tmp/admin_chat.log` for backend errors

**Backend endpoint OpenAPI docs:** `http://localhost:8001/docs`

---

## 🎯 Summary: What to Change

### **Minimal (5 minutes):**
✅ Nothing! Enhanced errors already work. Just redeploy.

### **Basic (30 minutes):**
1. Add `connection_id` and `context` to API call
2. Display `validation.missing` if present
3. Show `validation.suggestions` as info alerts

### **Full (2-3 hours):**
1. Add TypeScript types for validation response
2. Implement suggestion modal component
3. Add auto-apply logic for detected periods
4. Add inline suggestion chips
5. Handle metadata search results
6. Add confirmation toasts for auto-applied values

**Recommended:** Start with Basic, then iterate to Full based on user feedback.
