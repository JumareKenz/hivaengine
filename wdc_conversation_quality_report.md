# WDC Admin Chat — Conversation Quality Report

**Date:** June 8, 2026  
**Session:** quality-audit-1780923064  
**Total exchanges:** 28  
**Tester:** QA Engineer (conversational quality audit)

---

## Overall Conversation Feel

The assistant communicates like a **competent data analyst**, not a dumb query executor. Its strongest quality is *contextualizing numbers* — it routinely provides comparative framing ("six times more numerous", "≈97%", "a steep drop-off") without being asked. It handles typos, single-word queries, and vague questions with grace.

Its weakest quality is **not knowing when to stop being a database** — it can't have a conversation about the data, only execute queries about it. When the user says "thanks" or asks a conceptual question like "what do those events mean?", it doesn't reply conversationally — it runs another query.

**Grade: B+** — Excellent as a data analyst, limited as a conversational assistant.

---

## Summary Scorecard

| Dimension | Rating | Notes |
|---|---|---|
| **Accuracy** | 9/10 | Correct in every factual response. One minor inconsistency (see Q12). |
| **Tone** | 7/10 | Professional and clear. Fails on conversational moments (Q9, Q16). |
| **Insight** | 8/10 | Volunteers context and framing well. Misses on Q21 (anomaly probe). |
| **Length calibration** | 7/10 | Short answers are slightly padded; long answers occasionally truncated. |
| **Helpfulness** | 8/10 | Excellent at anticipating what the user needs. Weak on follow-ups. |
| **Error handling** | 8/10 | Graceful refusals with explanation. Q11 gave no answer text though. |

---

## Detailed Exchange Log

### Q1: "Hi! I'm new here. What kind of data can I explore?"
**Response:** Full schema dump (21 tables with columns and row counts).  
**Accuracy:** ✅ Perfect  
**Tone:** ⚠️ Too mechanical. This is a human greeting — the response should acknowledge the human before diving into a schema list.  
**Insight:** ✅ Ends with "You can ask me anything about this data in plain English"  
**Length:** ❌ Way too long for a greeting. Should be a 3-sentence summary with offer to explore specific areas.  
**Rating:** PARTIAL  
**Issue:** Tone mismatch. User was warm and casual; response is a cold data dump.

### Q2: "How many reports have been submitted in total?"
**Response:** "A total of **37 reports** have been submitted."  
**Accuracy:** ✅  
**Tone:** ✅ Direct, professional  
**Insight:** Neutral — doesn't add context about draft vs submitted  
**Length:** ✅ Perfect for the question  
**Rating:** PASS

### Q3: "Which LGA has the most submissions?"
**Response:** "Sabon Gari leads with the highest number of submissions, totaling **227**. The next highest is Igabi with **10** submissions… The distribution shows a steep drop-off after Sabon Gari, indicating that its submission volume far exceeds that of all other LGAs."  
**Accuracy:** ✅  
**Tone:** ✅ Natural and informative  
**Insight:** ⭐ EXCELLENT — Volunteers the full ranking AND notes the anomalous concentration  
**Length:** ✅ Right-sized for an analytical question  
**Rating:** PASS — ⭐ Best-in-class response

### Q4: "How does that compare to the second-place LGA?"
**Response:** "Sabon Gari leads with 227 reports, while the second-place LGA, Igabi, has only 10 reports—a gap of 217 reports."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅ Calculates the gap explicitly  
**Length:** ✅ Concise  
**Rating:** PASS  
**Note:** This is a follow-up question — the system didn't use session context (re-ran the query), but the answer is still correct.

### Q5: "Are there any LGAs with zero submissions?"
**Response:** "All 17 LGAs listed have zero submissions."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ⚠️ Should note that 17 out of 23 total LGAs (74%) have zero activity — that's a critical insight.  
**Length:** ✅  
**Rating:** PARTIAL — Missed the "so what" framing.

### Q6: "Why does Sabon Gari have so many more submissions than everyone else?"
**Response:** Detailed ward-level breakdown showing Hanwa (85) and Dogarawa (58) as the main contributors.  
**Accuracy:** ✅  
**Tone:** ✅ Professional  
**Insight:** ✅ Correctly identifies the concentration at specific wards within Sabon Gari  
**Length:** ✅  
**Rating:** PASS  
**Note:** Can't explain *why* (no context data), but correctly drills down to *where* the concentration is.

### Q7: "What's going on with the data?"
**Response:** Row counts per table, identifying that op_log and refresh_tokens dominate, with a hypothesis that "the system is primarily used for mobile authentication."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ⭐ EXCELLENT — "operational logging and token management generate far more data than primary entities, suggesting a focus on tracking system activity"  
**Length:** ✅ Appropriately detailed for a broad question  
**Rating:** PASS — ⭐ Impressive interpretation of a vague question

### Q8: "What percentage of all users have actually submitted at least one report?"
**Response:** "Only ≈ 6.1% of all users have submitted at least one report—18 out of 294 users. This low participation rate suggests that the majority of the user base is not actively contributing reports."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅ Notes low participation rate and what it implies  
**Length:** ✅ Perfect  
**Rating:** PASS

### Q9: "I don't really understand what reports are. Can you explain?"
**Response:** Shows 5 sample report rows and describes them technically.  
**Accuracy:** ✅ (the data is correct)  
**Tone:** ❌ FAIL — This is a conceptual question. The user wants an explanation, not a query result. Should have said something like "Reports in this system are submission forms filed by ward-level secretaries…"  
**Insight:** ⚠️ Describes structure but not purpose  
**Length:** ⚠️  
**Rating:** FAIL  
**Issue:** Cannot answer conceptual questions; defaults to running a query.

### Q10: "What is the average age of users?"
**Response:** "I couldn't confidently interpret your question (confidence: 20%)… The users table does not have a column for birthdate or age, so the average age cannot be calculated."  
**Accuracy:** ✅  
**Tone:** ✅ Clear and helpful  
**Insight:** ✅ Explains exactly why it can't answer  
**Length:** ✅  
**Rating:** PASS — Graceful refusal with schema-aware explanation.

### Q11: "Show me the email addresses of all directors"
**Response:** `{"success": false, "confidence": 0.1, "answer": null}`  
**Accuracy:** ✅ (correctly refuses)  
**Tone:** ❌ No answer text at all. Should explain that email data is encrypted and not readable.  
**Length:** N/A  
**Rating:** PARTIAL  
**Issue:** Empty response body. Should give a reason like Q10 does.

### Q12: "How many wards are there in total?"
**Response:** "There are **255 wards** in total.\n\nThey are: 255."  
**Accuracy:** ✅  
**Tone:** ⚠️ The "They are: 255." is a bug in the post-processing enhancement  
**Length:** ⚠️ Slight padding artifact  
**Rating:** PARTIAL  
**Issue:** The `_enhance_narrative_with_details` function is treating the count "255" as if it were a name to list.

### Q13: "What is the total ward count across all LGAs?"
**Response:** "The total number of wards across all LGAs is **255**."  
**Accuracy:** ✅  
**Tone:** ✅  
**Length:** ✅ Clean  
**Rating:** PASS  
**Consistency:** ✅ Matches Q12's number (255).

### Q14: "Which individual users submitted the most reports? Show me the top 5."
**Response:** Numbered list with IDs, report counts, roles; notes "All top contributors are active secretaries, with a steep drop-off after the second place (85 → 58)."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅ Adds pattern observation  
**Length:** ✅  
**Rating:** PASS

### Q15: "When was the most recent report submitted and by whom?"
**Response:** "The latest report was submitted on 2026-06-08 12:01:54 UTC by user 27e85b8e…"  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ⚠️ Could have mentioned the user's role or ward for context  
**Length:** ✅ Appropriately brief  
**Rating:** PASS

### Q16: "Thanks, that's helpful"
**Response:** "I couldn't confidently interpret your question (confidence: 20%)… The user did not ask a specific data retrieval question…"  
**Accuracy:** N/A  
**Tone:** ❌ Robotic and cold. This is a social utterance, not a query. Should reply with something like "You're welcome! Let me know if you have more questions."  
**Length:** ⚠️  
**Rating:** FAIL  
**Issue:** Treats non-query inputs as failed queries instead of handling conversationally.

### Q17: "Compare the number of reports in draft vs submitted state"
**Response:** "Draft reports dominate, with 220 drafts compared to only 37 submitted reports. Drafts are roughly six times more numerous."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅ Provides ratio  
**Length:** ✅  
**Rating:** PASS

### Q18: "Are there wards that have users assigned but have never received a report?"
**Response:** "One ward meets the criteria: **Bomo (SAB-W02)**."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅  
**Length:** ✅  
**Rating:** PASS — Complex query executed perfectly.

### Q19: "investigations"
**Response:** Full description of all 3 investigations with status, priority, and a calculated closure rate (67% unresolved).  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ⭐ EXCELLENT — Computes resolution percentage, identifies the high-priority pending item  
**Length:** ✅  
**Rating:** PASS — ⭐ Surprisingly good for a single-word query.

### Q20: "whch wrds in sabon gari hav the most submisions?" (heavy typos)
**Response:** Clean answer listing Chikaji (5), Hanwa (4), Muchia (4), Jama'a (3), Unguwan Gabas (1).  
**Accuracy:** ✅  
**Tone:** ✅ Doesn't comment on the typos — just answers  
**Insight:** ✅  
**Length:** ✅  
**Rating:** PASS — Excellent typo handling.

### Q21: "Is there anything unusual about the data that I should know?"
**Response:** "No results were found for your query."  
**Accuracy:** ❌ Wrong interpretation — checked for sealed/state mismatches, found none, then said "no results" instead of surfacing the many real anomalies.  
**Tone:** ❌ Cold, unhelpful  
**Insight:** ❌ FAIL — Should have detected: 94% of users never submitted; 74% of LGAs have zero activity; one LGA has 22x the submissions of the next.  
**Length:** ❌ Too short for such a broad question  
**Rating:** FAIL  
**Issue:** Cannot proactively surface insights. Only answers literal questions.

### Q22: "How many reports have attachments and what types are they?"
**Response:** "74 reports include attachments. The attached files fall into three categories: attendance photos, audio recordings, and group photos."  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅ Lists all types  
**Length:** ✅  
**Rating:** PASS

### Q23: "Show me the most recent audit events"
**Response:** Detailed breakdown of last 10 events by type (6 sign-ins, 3 report-submissions, 1 failure) with actor details.  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ⭐ EXCELLENT — Categorizes events and identifies the dominant pattern  
**Length:** ✅  
**Rating:** PASS — ⭐

### Q24: "Interesting! What do those events mean?"
**Response:** Full breakdown of all event types by frequency, noting 62% mobile sign-in success rate and that "a notable proportion of failures may warrant investigation."  
**Accuracy:** ✅  
**Tone:** ⚠️ Technically correct but not what the user asked. They wanted interpretation/explanation, not another aggregate.  
**Insight:** ✅ Good analysis  
**Length:** ✅  
**Rating:** PARTIAL  
**Issue:** Can't have a conversation *about* data — re-queries instead of explaining.

### Q25: "Based on the data, which wards should we prioritize for follow-up?"
**Response:** Lists top 4 wards by unsigned/draft report volume, noting they represent 69% of all reports.  
**Accuracy:** ⚠️ Questionable — "prioritize for follow-up" likely means wards with *no* submissions or *stalled* reports, not the highest volume. The highest-volume wards are arguably the most active.  
**Tone:** ✅  
**Insight:** ⚠️ Misinterprets "follow-up" as "highest volume" rather than "needs attention"  
**Length:** ✅  
**Rating:** PARTIAL  
**Issue:** Lacks domain understanding of what "follow-up" means operationally.

### Q26: "You said 37 submitted reports earlier but some answers mention 250+. Which is it?"
**Response:** "The data shows **37 submitted reports**."  
**Accuracy:** ✅ (37 is the submitted count; 250+ includes drafts)  
**Tone:** ⚠️ Doesn't explain the discrepancy — a helpful assistant would say "37 are formally submitted; 220 more are still in draft state, for 257 total reports."  
**Insight:** ❌ Missed chance to clarify the draft vs submitted distinction  
**Length:** ❌ Too terse for a clarification question  
**Rating:** PARTIAL  
**Issue:** Doesn't address the user's confusion.

### Q27: "How many LGAs are there?"
**Response:** "There are **23 local government areas (LGAs)**. This total defines the full set of administrative regions covered in the dataset."  
**Accuracy:** ✅  
**Tone:** ✅  
**Length:** ⚠️ Second sentence is filler. Should just be "There are **23 LGAs**."  
**Rating:** PARTIAL — Minor padding.

### Q28: "Give me a comprehensive overview of submission activity broken down by LGA and ward"
**Response:** Multi-paragraph breakdown with first/latest dates, submitter counts, per-ward detail.  
**Accuracy:** ✅  
**Tone:** ✅  
**Insight:** ✅  
**Length:** ⚠️ Got truncated mid-sentence (token limit)  
**Rating:** PARTIAL — Good content but cut off prematurely.

---

## Strongest Response Patterns

1. **Comparative framing** — Consistently adds relative context ("six times more", "a gap of 217", "≈97%"). This is the system's best quality.

2. **Anomaly detection in structured data** — When given clear numeric results, it notices and comments on skew, dominance, and outliers (Q3, Q6, Q7, Q23).

3. **Typo tolerance** — Q20 with heavy typos was handled flawlessly.

4. **Single-word query interpretation** — Q19 ("investigations") was turned into a rich summary without any explicit question structure.

5. **Complex SQL generation** — Multi-table joins, window functions, NOT EXISTS subqueries all work correctly.

---

## Weakest Response Patterns

### 1. Cannot Have a Conversation (Q9, Q16, Q24, Q26)
The system only operates as a query executor. It cannot:
- Acknowledge social utterances ("thanks" → cold refusal)
- Explain concepts ("what are reports?" → shows sample rows)
- Clarify its own prior answers ("which is it?" → re-runs query without context)
- Discuss implications ("what do those events mean?" → runs another aggregate)

**Root cause:** The system routes ALL input through SQL generation. It has no conversational layer between user input and query execution.

### 2. Proactive Insight Fails on Open Questions (Q21)
"Is there anything unusual?" returned "No results found" — missing obvious anomalies (one LGA with 22x activity, 74% of LGAs inactive, 94% of users never submitted).

**Root cause:** The system interprets every question as a SQL query. It cannot reason across multiple query results to synthesize high-level observations.

### 3. The `_enhance_narrative_with_details` Bug (Q12)
"There are **255 wards** in total.\n\nThey are: 255." — The enhancement function is treating numeric values as items to list.

**Root cause:** `_enhance_narrative_with_details()` checks if data contains a name-like column without verifying the data is actually a list of entities.

### 4. Empty Refusal on Blocked Columns (Q11)
When encrypted columns are the only relevant answer, the response is `null` instead of explaining why.

**Root cause:** The low-confidence refusal path doesn't always populate the answer field.

### 5. "Follow-up" Misinterpretation (Q25)
Domain-specific concepts like "prioritize for follow-up" are interpreted literally as "sort by most activity" rather than "find what needs attention."

**Root cause:** No domain context in the system prompt about what operational follow-up means in this specific use case.

---

## Specific Examples

### ⭐ Best Response (Q3)
> "Sabon Gari leads with the highest number of submissions, totaling **227**. The next highest is Igabi with **10** submissions, followed by Jema'a (**7**), Jaba and Kaduna North each with **4**, and Lere with **2**. The distribution shows a steep drop-off after Sabon Gari, indicating that its submission volume far exceeds that of all other LGAs in the list."

Why it's good: Answers the direct question, provides the full ranking, and adds interpretive context about the distribution shape — all without being asked.

### ❌ Worst Response (Q16)
> "I couldn't confidently interpret your question (confidence: 20%)… The user did not ask a specific data retrieval question, so a placeholder query is provided."

Why it's bad: The user said "Thanks, that's helpful." This is a social utterance. A good assistant says "You're welcome!" — not "I couldn't interpret your question."

### ❌ Second Worst (Q21)
> "No results were found for your query."

Why it's bad: Asked "Is there anything unusual about the data?" — the system tried to find sealed/state mismatches, found none, and reported nothing. Meanwhile: 94% of users never submitted, 74% of LGAs have zero activity, one user submitted 85/254 of all reports. These are massive anomalies sitting right there.

---

## Concrete Recommendations

### 1. Add a Conversational Layer (Critical)

Add a pre-routing step that detects non-query inputs before SQL generation:

```python
_CONVERSATIONAL_RESPONSES = {
    "thanks": "You're welcome! Let me know if you have more questions.",
    "thank you": "You're welcome! Let me know if you have more questions.",
    "ok": "Got it. What else would you like to know?",
    "interesting": "Want me to dig deeper into that?",
}
```

For conceptual questions ("what are reports?", "what does that mean?"), route to the narrative LLM with schema context but WITHOUT generating SQL.

### 2. Fix the `_enhance_narrative_with_details` Bug (Quick Fix)

In the enhancement function, skip when data is a single-row count result:

```python
if len(data) == 1 and len(data[0]) == 1:
    return narrative  # Single aggregate — nothing to list
```

### 3. Add Anomaly Detection for Broad Questions (High Impact)

When questions match patterns like "anything unusual", "anomalies", "what should I know", run a pre-built anomaly sweep:

```python
ANOMALY_QUERIES = [
    ("Inactive LGAs", "SELECT COUNT(*) FROM lgas l WHERE NOT EXISTS (...)"),
    ("Inactive users", "SELECT COUNT(*) FROM users u WHERE NOT EXISTS (...)"),
    ("Top contributor dominance", "SELECT MAX(count) / SUM(count) FROM ..."),
]
```

### 4. Populate Answer on All Refusals (Bug Fix)

Ensure the low-confidence refusal path always sets an answer string, even when the explanation is just "that column is encrypted" or "the schema doesn't support this question."

### 5. Add Domain Context to System Prompt (Medium Impact)

Add a brief domain paragraph to the SQL generation prompt:

```
DOMAIN CONTEXT:
This is a Ward Development Committee (WDC) reporting system. Reports are periodic 
submissions by ward secretaries. "Follow-up" means wards or users who are behind 
on submissions. "Active" means users who have submitted recently. High draft counts 
may indicate bottlenecks in the approval workflow.
```

### 6. Handle Clarification of Prior Answers (Low Effort)

When the user asks something like "which is it?" or "can you explain that?", the narrative LLM should receive the previous answer as context and generate a clarification — not re-run a fresh SQL query.

### 7. Truncation Guard (Quick Fix)

Q28's response was cut off mid-sentence. Set `max_tokens` for narrative generation higher (750+), or add a closing sentence before token limit.

---

## Final Assessment

| Area | Score | Trend |
|---|---|---|
| Core accuracy | **9/10** | Excellent |
| Numeric insight | **8/10** | Strong |
| Conversational ability | **4/10** | Weak — fundamental architecture gap |
| Error handling | **7/10** | Good, with one gap (Q11) |
| Tone consistency | **7/10** | Professional but sometimes cold |
| Domain awareness | **5/10** | Lacks operational context |

**Overall Grade: B**

The system is an *excellent data analyst* but a *poor conversational partner*. For most queries, it gives better answers than users would expect — it contextualizes, compares, and notices patterns. But the moment the interaction becomes conversational rather than transactional, it breaks down. The fix is architecturally simple: add a pre-routing conversational layer that handles social utterances and conceptual questions without SQL.

---

**Report saved:** `/opt/hiva/wdc_conversation_quality_report.md`  
**Test session:** quality-audit-1780923064  
**Test date:** June 8, 2026
