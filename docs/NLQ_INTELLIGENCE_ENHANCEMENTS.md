# Natural Language Query Intelligence Enhancements

## Overview
Enhanced the `/api/v1/portal/dhis2/nlq/interpret` endpoint with LLM-powered intelligence to make it much smarter at understanding user intent and finding matching DHIS2 metadata.

## Key Enhancements

### 1. **LLM-Powered Search Query Generation**
**Problem:** Users had to use exact terms that match indicator names.

**Solution:** The LLM generates multiple search query variations based on:
- Healthcare domain knowledge
- Synonyms (e.g., "ANC" = "antenatal" = "prenatal")
- Abbreviations (e.g., "SBA" = "skilled birth attendant")
- Common phrasings
- Sample indicators from the actual DHIS2 instance

**Example:**
```
User query: "What percentage of births are attended by trained personnel?"
LLM generates: ["skilled birth attendant", "SBA", "delivery skilled", "trained midwife"]
```

### 2. **Semantic Ranking of Results**
**Problem:** When multiple indicators match, hard to know which is most relevant.

**Solution:** The LLM ranks all search results by relevance to the user's original question.

**Example:**
```
User query: "skilled birth attendant deliveries"
Found: 
  - "Deliveries taken by skilled birth attendants (SBA)" ← Ranked #1 (best match)
  - "Percentage of deliveries taken by a skilled birth attendant" ← Ranked #2
  - "Percentage of deliveries monitored with Partograph" ← Ranked #3
```

### 3. **Fuzzy Location Matching**
**Problem:** Misspellings or partial location names failed to find org units.

**Solution:** When exact search fails, LLM performs fuzzy matching considering:
- Misspellings (e.g., "Kadna" → "Kaduna")
- Partial names (e.g., "Akko" → "Akko LGA", "Akko Ward")
- Common abbreviations (e.g., "LGA" = "Local Government Area")

**Example:**
```
User query: "Show data for Kadna state"  (misspelled)
LLM finds: "Kaduna State" ← Corrects the spelling
```

### 4. **Multi-Word Search Improvement**
**Technical:** Enhanced database search to match ALL words in a phrase, not just the exact phrase.

**Example:**
```
Before: "skilled birth attendant" → No match (exact phrase not in DB)
After: "skilled" AND "birth" AND "attendant" → Match found!
```

## User Benefits

### 🎯 **Natural Language Understanding**
Users can now ask questions naturally without memorizing exact indicator names:
- ❌ Before: "Show indicator DHIS2_IND_002 for location XYZ"
- ✅ After: "What percentage of deliveries are attended by trained health workers in Akko?"

### 🔤 **Synonym Support**
Works with common healthcare abbreviations and synonyms:
- "ANC" / "antenatal" / "prenatal care"
- "SBA" / "skilled birth attendant" / "trained midwife"
- "immunization" / "vaccination" / "EPI"

### 🔍 **Typo Tolerance**
Handles misspellings and partial matches:
- "Kadna" → finds "Kaduna"
- "Akko" → finds "Akko LGA", "Akko Ward", etc.
- "delivery" → finds indicators with "deliveries"

### 📊 **Better Results**
Returns the most relevant indicators first, so users get what they need immediately.

## API Response Structure

The enhanced endpoint returns:

```json
{
  "content": "{...LLM interpretation...}",
  "validation": {
    "is_valid": true,
    "suggestions": [
      {
        "field": "indicators",
        "message": "Found 2 indicators matching your query",
        "options": [
          {
            "id": "DD480KjzWyI",
            "name": "Percentage of deliveries taken by a skilled birth attendant",
            "type": "indicator"
          }
        ]
      },
      {
        "field": "orgUnits",
        "message": "Found org units matching 'akko'",
        "options": [
          {
            "id": "MkrYwuQL001",
            "name": "Akko Local Government Area",
            "level": 3
          }
        ]
      },
      {
        "field": "period",
        "message": "Detected period: last year",
        "value": "LAST_YEAR"
      }
    ],
    "can_auto_resolve": true
  }
}
```

## Performance Considerations

**LLM Calls:** 2-3 additional LLM calls per query
- Search query generation: ~200ms
- Result ranking: ~300ms
- Fuzzy matching (fallback only): ~300ms

**Total latency:** ~1-1.5 seconds (acceptable for better UX)

**Caching:** Consider caching LLM-generated search queries for common terms.

## Configuration

The enhancements work automatically with no configuration needed. They use the existing `OpenRouterClient` configured in the service.

## Testing Examples

Try these queries to see the intelligence in action:

### Healthcare Abbreviations
- "Show me ANC coverage in Kaduna" → Finds antenatal care indicators
- "Get TB cases for last year" → Finds tuberculosis indicators
- "List EPI data for children" → Finds immunization indicators

### Synonyms
- "trained birth attendants" → Finds "skilled birth attendant" indicators
- "pregnancy care visits" → Finds ANC indicators
- "child vaccination" → Finds immunization indicators

### Misspellings
- "Kadna state" → Finds "Kaduna State"
- "Sokto" → Finds "Sokoto"
- "deliveries" vs "delivery" → Both work

### Natural Questions
- "What percentage of women attend ANC before 20 weeks in Gombe?"
- "How many children are fully vaccinated in Lagos?"
- "Show me malaria cases in northern states last quarter"

## Future Enhancements

1. **Learning from user selections:** Track which results users actually select to improve ranking
2. **Multi-language support:** Handle queries in Hausa, Yoruba, etc.
3. **Context awareness:** Remember user's previous queries in the session
4. **Suggest related indicators:** "Users who viewed this also viewed..."

## Technical Notes

- Uses existing `OpenRouterClient` (Groq API)
- Graceful fallback to regex-based search if LLM fails
- All LLM calls have timeout protection
- Error handling preserves backward compatibility
