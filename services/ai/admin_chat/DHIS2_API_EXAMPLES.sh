#!/bin/bash
# DHIS2 Outlier Detection & Validation API Examples
#
# Usage:
#   1. Set your credentials below
#   2. Make executable: chmod +x DHIS2_API_EXAMPLES.sh
#   3. Run: ./DHIS2_API_EXAMPLES.sh

# =============================================================================
# CONFIGURATION - UPDATE THESE VALUES
# =============================================================================

BASE_URL="http://localhost:8001"
TOKEN="your-bearer-token-here"
CONNECTION_ID="your-connection-id-here"
ORG_UNIT="your-org-unit-id-here"

# Date range (last 6 months)
START_DATE=$(date -d "6 months ago" +%Y-%m-%d)
END_DATE=$(date +%Y-%m-%d)

# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

print_header() {
    echo ""
    echo "=================================================================="
    echo "$1"
    echo "=================================================================="
    echo ""
}

print_request() {
    echo "📤 REQUEST:"
    echo "   $1"
    echo ""
}

print_response() {
    echo "📥 RESPONSE:"
    echo "$1" | jq '.' 2>/dev/null || echo "$1"
    echo ""
}

check_config() {
    if [ "$TOKEN" = "your-bearer-token-here" ]; then
        echo "❌ ERROR: Please update TOKEN in the script"
        echo ""
        echo "Get your token from:"
        echo "  1. Login to the portal"
        echo "  2. Open browser DevTools → Network"
        echo "  3. Copy Authorization header from any request"
        echo ""
        exit 1
    fi

    if [ "$CONNECTION_ID" = "your-connection-id-here" ]; then
        echo "❌ ERROR: Please update CONNECTION_ID in the script"
        echo ""
        echo "Get your connection ID from:"
        echo "  1. Go to DHIS2 connections page"
        echo "  2. Copy the connection ID from the URL or API"
        echo ""
        exit 1
    fi
}

# =============================================================================
# API TESTS
# =============================================================================

test_outlier_detection() {
    print_header "1. Outlier Detection (Z-Score Algorithm)"

    local endpoint="$BASE_URL/api/v1/portal/connection/dhis2/$CONNECTION_ID/outlier-detection"

    print_request "POST $endpoint"

    local payload=$(cat <<EOF
{
  "start_date": "$START_DATE",
  "end_date": "$END_DATE",
  "ou": ["$ORG_UNIT"],
  "algorithm": "Z_SCORE",
  "threshold": 2.5,
  "max_results": 50
}
EOF
)

    echo "📋 Payload:"
    echo "$payload" | jq '.'
    echo ""

    local response=$(curl -s -X POST "$endpoint" \
        -H "Authorization: Bearer $TOKEN" \
        -H "Content-Type: application/json" \
        -d "$payload")

    print_response "$response"

    # Parse and display summary
    local success=$(echo "$response" | jq -r '.success')
    local total=$(echo "$response" | jq -r '.total')

    if [ "$success" = "true" ]; then
        echo "✅ Success! Found $total outliers"

        # Show first outlier details
        if [ "$total" -gt 0 ]; then
            echo ""
            echo "📊 Sample Outlier:"
            echo "$response" | jq '.outlier_values[0]'
        fi
    else
        local error=$(echo "$response" | jq -r '.error')
        echo "❌ Error: $error"
    fi
}

test_modified_z_score() {
    print_header "2. Outlier Detection (Modified Z-Score Algorithm)"

    local endpoint="$BASE_URL/api/v1/portal/connection/dhis2/$CONNECTION_ID/outlier-detection"

    print_request "POST $endpoint"

    local payload=$(cat <<EOF
{
  "start_date": "$START_DATE",
  "end_date": "$END_DATE",
  "ou": ["$ORG_UNIT"],
  "algorithm": "MOD_Z_SCORE",
  "threshold": 3.0,
  "max_results": 50
}
EOF
)

    echo "📋 Payload:"
    echo "$payload" | jq '.'
    echo ""

    local response=$(curl -s -X POST "$endpoint" \
        -H "Authorization: Bearer $TOKEN" \
        -H "Content-Type: application/json" \
        -d "$payload")

    print_response "$response"

    local success=$(echo "$response" | jq -r '.success')
    local total=$(echo "$response" | jq -r '.total')

    if [ "$success" = "true" ]; then
        echo "✅ Success! Found $total outliers using Modified Z-Score"
    else
        local error=$(echo "$response" | jq -r '.error')
        echo "❌ Error: $error"
    fi
}

test_validation_rule_groups() {
    print_header "3. Get Validation Rule Groups"

    local endpoint="$BASE_URL/api/v1/portal/connection/dhis2/$CONNECTION_ID/validation-rule-groups"

    print_request "GET $endpoint"

    local response=$(curl -s -X GET "$endpoint" \
        -H "Authorization: Bearer $TOKEN")

    print_response "$response"

    local success=$(echo "$response" | jq -r '.success')
    local total=$(echo "$response" | jq -r '.total')

    if [ "$success" = "true" ]; then
        echo "✅ Success! Found $total validation rule groups"

        if [ "$total" -gt 0 ]; then
            echo ""
            echo "📋 Validation Groups:"
            echo "$response" | jq '.groups[] | {id: .id, name: .name, rules: (.validation_rules | length)}'
        fi
    else
        local error=$(echo "$response" | jq -r '.error')
        echo "❌ Error: $error"
    fi
}

test_validation_analysis() {
    print_header "4. Run Validation Analysis"

    local endpoint="$BASE_URL/api/v1/portal/connection/dhis2/$CONNECTION_ID/validation-analysis"

    print_request "POST $endpoint"

    # Use last 3 months for validation (faster)
    local val_start=$(date -d "3 months ago" +%Y-%m-%d)

    local payload=$(cat <<EOF
{
  "start_date": "$val_start",
  "end_date": "$END_DATE",
  "ou": "$ORG_UNIT",
  "send_notifications": false,
  "persist": false
}
EOF
)

    echo "📋 Payload:"
    echo "$payload" | jq '.'
    echo ""

    local response=$(curl -s -X POST "$endpoint" \
        -H "Authorization: Bearer $TOKEN" \
        -H "Content-Type: application/json" \
        -d "$payload")

    print_response "$response"

    local success=$(echo "$response" | jq -r '.success')
    local total=$(echo "$response" | jq -r '.total')

    if [ "$success" = "true" ]; then
        echo "✅ Success! Found $total validation violations"

        if [ "$total" -gt 0 ]; then
            echo ""
            echo "⚠️  Sample Violation:"
            echo "$response" | jq '.violations[0] | {
                rule: .validation_rule.name,
                period: .period,
                left: .left_side_value,
                operator: .validation_rule.operator,
                right: .right_side_value,
                difference: (.left_side_value - .right_side_value)
            }'
        fi
    else
        local error=$(echo "$response" | jq -r '.error')
        echo "❌ Error: $error"
    fi
}

test_health_check() {
    print_header "0. Service Health Check"

    local endpoint="$BASE_URL/health"

    print_request "GET $endpoint"

    local response=$(curl -s -X GET "$endpoint")

    print_response "$response"

    local status=$(echo "$response" | jq -r '.status')

    if [ "$status" = "ok" ]; then
        echo "✅ Service is healthy"
    else
        echo "❌ Service health check failed"
    fi
}

test_without_auth() {
    print_header "5. Test Authentication (Should Fail)"

    local endpoint="$BASE_URL/api/v1/portal/connection/dhis2/test-id/outlier-detection"

    print_request "POST $endpoint (without auth)"

    local response=$(curl -s -w "\nHTTP_CODE:%{http_code}" -X POST "$endpoint" \
        -H "Content-Type: application/json" \
        -d '{}')

    local http_code=$(echo "$response" | grep "HTTP_CODE" | cut -d: -f2)
    local body=$(echo "$response" | grep -v "HTTP_CODE")

    echo "HTTP Status: $http_code"
    print_response "$body"

    if [ "$http_code" = "401" ] || [ "$http_code" = "403" ]; then
        echo "✅ Authentication correctly enforced (HTTP $http_code)"
    else
        echo "❌ Expected 401 or 403, got $http_code"
    fi
}

# =============================================================================
# MAIN MENU
# =============================================================================

show_menu() {
    echo ""
    echo "=================================================================="
    echo "DHIS2 Data Quality API Test Suite"
    echo "=================================================================="
    echo ""
    echo "Configuration:"
    echo "  Base URL:      $BASE_URL"
    echo "  Connection ID: $CONNECTION_ID"
    echo "  Org Unit:      $ORG_UNIT"
    echo "  Date Range:    $START_DATE to $END_DATE"
    echo ""
    echo "Tests:"
    echo "  0) Health Check"
    echo "  1) Outlier Detection (Z-Score)"
    echo "  2) Outlier Detection (Modified Z-Score)"
    echo "  3) Get Validation Rule Groups"
    echo "  4) Run Validation Analysis"
    echo "  5) Test Authentication"
    echo "  a) Run All Tests"
    echo "  q) Quit"
    echo ""
    read -p "Select test: " choice

    case $choice in
        0) test_health_check ;;
        1) test_outlier_detection ;;
        2) test_modified_z_score ;;
        3) test_validation_rule_groups ;;
        4) test_validation_analysis ;;
        5) test_without_auth ;;
        a|A)
            test_health_check
            test_outlier_detection
            test_modified_z_score
            test_validation_rule_groups
            test_validation_analysis
            test_without_auth
            ;;
        q|Q) exit 0 ;;
        *) echo "Invalid choice" ;;
    esac

    echo ""
    read -p "Press Enter to continue..."
    show_menu
}

# =============================================================================
# ENTRY POINT
# =============================================================================

main() {
    # Check if jq is installed
    if ! command -v jq &> /dev/null; then
        echo "❌ ERROR: 'jq' is required for JSON formatting"
        echo "Install with: sudo apt-get install jq"
        exit 1
    fi

    # Check configuration
    check_config

    # Run tests
    if [ "$1" = "--all" ]; then
        test_health_check
        test_outlier_detection
        test_modified_z_score
        test_validation_rule_groups
        test_validation_analysis
        test_without_auth
    else
        show_menu
    fi
}

# Run main function
main "$@"
