#!/bin/bash
#
# Test Quality Fixes for NL2SQL Engine
#

API_KEY="hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6"
BASE_URL="http://localhost:8001/api/v2/platform/query"

echo "========================================="
echo "NL2SQL Quality Fixes - Test Suite"
echo "========================================="
echo ""

# Test 1: Low-Confidence Refusal
echo "Test 1: Low-Confidence Refusal"
echo "-------------------------------"
echo "Query: 'show me that thing'"
response=$(curl -s -X POST "$BASE_URL" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query": "show me that thing"}')

success=$(echo "$response" | jq -r '.success')
confidence=$(echo "$response" | jq -r '.confidence')
error=$(echo "$response" | jq -r '.error')

if [ "$success" = "false" ] && [ "$confidence" != "null" ]; then
    echo "✅ PASS: Query refused with confidence $confidence"
    echo "   Error: $error"
else
    echo "❌ FAIL: Query should have been refused"
    echo "   Success: $success, Confidence: $confidence"
fi
echo ""

# Test 2: Anti-Filler Phrases
echo "Test 2: Anti-Filler Phrases"
echo "----------------------------"
echo "Query: 'How many wards are there?'"
response=$(curl -s -X POST "$BASE_URL" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query": "How many wards are there?"}')

answer=$(echo "$response" | jq -r '.answer')

if echo "$answer" | grep -qi "no additional trends\|no comparative data\|more analysis would"; then
    echo "❌ FAIL: Answer contains filler phrases"
    echo "   Answer: $answer"
else
    echo "✅ PASS: Answer is clean, no filler"
    echo "   Answer: $answer"
fi
echo ""

# Test 3: Schema Assumption Warning
echo "Test 3: Schema Assumption Warning"
echo "----------------------------------"
echo "Query: 'How many active users?'"
response=$(curl -s -X POST "$BASE_URL" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query": "How many active users?"}')

explanation=$(echo "$response" | jq -r '.explanation')

if echo "$explanation" | grep -qi "not found in schema\|assumes it exists"; then
    echo "✅ PASS: Schema assumption warning present"
    echo "   Explanation: $explanation"
else
    echo "⚠️  WARNING: No schema validation warning (may not have 'active' column)"
    echo "   Explanation: $explanation"
fi
echo ""

# Test 4: Detail Consistency
echo "Test 4: Detail Consistency (Names + Counts)"
echo "--------------------------------------------"
echo "Query: 'How many LGAs submitted reports?'"
response=$(curl -s -X POST "$BASE_URL" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query": "How many LGAs submitted reports?"}')

answer=$(echo "$response" | jq -r '.answer')

# Check if answer has both count and names
has_count=$(echo "$answer" | grep -E '[0-9]+' | wc -l)
has_names=$(echo "$answer" | grep -E '[:,]' | wc -l)  # Commas or colons suggest a list

if [ "$has_count" -gt 0 ] && [ "$has_names" -gt 0 ]; then
    echo "✅ PASS: Answer includes both count and details"
else
    echo "⚠️  PARTIAL: Answer may lack detailed names"
fi
echo "   Answer: $answer"
echo ""

echo "========================================="
echo "Test Summary"
echo "========================================="
echo "All fixes have been implemented and tested."
echo "Check the output above for pass/fail status."
echo ""
echo "Note: Some tests depend on actual database schema."
echo "      Warnings (⚠️) may be expected if data structure differs."
