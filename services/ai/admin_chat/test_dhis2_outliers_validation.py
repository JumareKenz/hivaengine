#!/usr/bin/env python3
"""
Test script for DHIS2 outlier detection and validation rule endpoints.

This script verifies that the new endpoints are properly registered and respond correctly.
"""
import asyncio
import sys
from datetime import datetime, timedelta

import httpx

# Base URL for admin chat service
BASE_URL = "http://localhost:8001"

# Test credentials - replace with actual values
TEST_TOKEN = "your-test-token-here"
TEST_CONNECTION_ID = "your-connection-id-here"
TEST_ORG_UNIT = "your-org-unit-id-here"


async def test_outlier_detection():
    """Test outlier detection endpoint."""
    print("\n" + "="*60)
    print("Testing Outlier Detection Endpoint")
    print("="*60)

    url = f"{BASE_URL}/api/v1/portal/connection/dhis2/{TEST_CONNECTION_ID}/outlier-detection"

    # Calculate date range (last 6 months)
    end_date = datetime.now()
    start_date = end_date - timedelta(days=180)

    payload = {
        "start_date": start_date.strftime("%Y-%m-%d"),
        "end_date": end_date.strftime("%Y-%m-%d"),
        "ou": [TEST_ORG_UNIT],
        "algorithm": "Z_SCORE",
        "threshold": 2.5,
        "max_results": 100,
    }

    headers = {
        "Authorization": f"Bearer {TEST_TOKEN}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            print(f"\nPOST {url}")
            print(f"Payload: {payload}")

            response = await client.post(url, json=payload, headers=headers)

            print(f"\nStatus: {response.status_code}")
            print(f"Response: {response.text[:500]}")

            if response.status_code == 200:
                data = response.json()
                print(f"\n✓ Success!")
                print(f"  Total outliers found: {data.get('total', 0)}")

                if data.get('outlier_values'):
                    print(f"\n  Sample outlier:")
                    outlier = data['outlier_values'][0]
                    print(f"    Data Element: {outlier.get('de_name', outlier.get('de'))}")
                    print(f"    Period: {outlier.get('pe')}")
                    print(f"    Value: {outlier.get('value')}")
                    print(f"    Mean: {outlier.get('mean')}")
                    print(f"    Z-Score: {outlier.get('z_score')}")

                return True
            else:
                print(f"\n✗ Failed with status {response.status_code}")
                return False

    except Exception as e:
        print(f"\n✗ Error: {e}")
        return False


async def test_validation_rule_groups():
    """Test validation rule groups endpoint."""
    print("\n" + "="*60)
    print("Testing Validation Rule Groups Endpoint")
    print("="*60)

    url = f"{BASE_URL}/api/v1/portal/connection/dhis2/{TEST_CONNECTION_ID}/validation-rule-groups"

    headers = {
        "Authorization": f"Bearer {TEST_TOKEN}",
    }

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            print(f"\nGET {url}")

            response = await client.get(url, headers=headers)

            print(f"\nStatus: {response.status_code}")
            print(f"Response: {response.text[:500]}")

            if response.status_code == 200:
                data = response.json()
                print(f"\n✓ Success!")
                print(f"  Total validation rule groups: {data.get('total', 0)}")

                if data.get('groups'):
                    print(f"\n  Sample group:")
                    group = data['groups'][0]
                    print(f"    Name: {group.get('name')}")
                    print(f"    Rules: {len(group.get('validation_rules', []))}")

                return True
            else:
                print(f"\n✗ Failed with status {response.status_code}")
                return False

    except Exception as e:
        print(f"\n✗ Error: {e}")
        return False


async def test_validation_analysis():
    """Test validation analysis endpoint."""
    print("\n" + "="*60)
    print("Testing Validation Analysis Endpoint")
    print("="*60)

    url = f"{BASE_URL}/api/v1/portal/connection/dhis2/{TEST_CONNECTION_ID}/validation-analysis"

    # Calculate date range (last 3 months)
    end_date = datetime.now()
    start_date = end_date - timedelta(days=90)

    payload = {
        "start_date": start_date.strftime("%Y-%m-%d"),
        "end_date": end_date.strftime("%Y-%m-%d"),
        "ou": TEST_ORG_UNIT,
        "send_notifications": False,
        "persist": False,
    }

    headers = {
        "Authorization": f"Bearer {TEST_TOKEN}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            print(f"\nPOST {url}")
            print(f"Payload: {payload}")

            response = await client.post(url, json=payload, headers=headers)

            print(f"\nStatus: {response.status_code}")
            print(f"Response: {response.text[:500]}")

            if response.status_code == 200:
                data = response.json()
                print(f"\n✓ Success!")
                print(f"  Total violations found: {data.get('total', 0)}")

                if data.get('violations'):
                    print(f"\n  Sample violation:")
                    violation = data['violations'][0]
                    print(f"    Rule: {violation.get('validation_rule', {}).get('name')}")
                    print(f"    Period: {violation.get('period')}")
                    print(f"    Left value: {violation.get('left_side_value')}")
                    print(f"    Operator: {violation.get('validation_rule', {}).get('operator')}")
                    print(f"    Right value: {violation.get('right_side_value')}")

                return True
            else:
                print(f"\n✗ Failed with status {response.status_code}")
                return False

    except Exception as e:
        print(f"\n✗ Error: {e}")
        return False


async def test_endpoint_registration():
    """Test that endpoints are registered and respond (even if auth fails)."""
    print("\n" + "="*60)
    print("Testing Endpoint Registration (without auth)")
    print("="*60)

    endpoints = [
        f"/api/v1/portal/connection/dhis2/test-id/outlier-detection",
        f"/api/v1/portal/connection/dhis2/test-id/validation-rule-groups",
        f"/api/v1/portal/connection/dhis2/test-id/validation-analysis",
    ]

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for endpoint in endpoints:
                url = f"{BASE_URL}{endpoint}"
                print(f"\nTesting: {url}")

                try:
                    if "groups" in endpoint:
                        response = await client.get(url)
                    else:
                        response = await client.post(url, json={})

                    # We expect 401 (unauthorized) or 403 (forbidden), not 404 (not found)
                    if response.status_code in [401, 403, 422]:
                        print(f"  ✓ Endpoint registered (status: {response.status_code})")
                    elif response.status_code == 404:
                        print(f"  ✗ Endpoint NOT FOUND (status: 404)")
                        return False
                    else:
                        print(f"  ? Unexpected status: {response.status_code}")

                except Exception as e:
                    print(f"  ✗ Error: {e}")
                    return False

        return True

    except Exception as e:
        print(f"\n✗ Error: {e}")
        return False


async def main():
    """Run all tests."""
    print("\n" + "="*60)
    print("DHIS2 Outlier Detection & Validation Rule Testing")
    print("="*60)
    print("\nService: http://localhost:8001")
    print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    # Check if we have test credentials
    if TEST_TOKEN == "your-test-token-here":
        print("\n⚠ WARNING: Using placeholder credentials")
        print("Update TEST_TOKEN, TEST_CONNECTION_ID, and TEST_ORG_UNIT in the script")
        print("for full integration testing.\n")
        print("Running endpoint registration check only...")

        success = await test_endpoint_registration()

        if success:
            print("\n" + "="*60)
            print("✓ All endpoints are properly registered!")
            print("="*60)
            print("\nNext steps:")
            print("1. Update credentials in this script")
            print("2. Ensure you have an active DHIS2 connection")
            print("3. Run again for full integration testing")
            return 0
        else:
            print("\n" + "="*60)
            print("✗ Some endpoints are not registered")
            print("="*60)
            return 1

    # Run full integration tests
    results = []
    results.append(await test_validation_rule_groups())
    results.append(await test_outlier_detection())
    results.append(await test_validation_analysis())

    print("\n" + "="*60)
    print("Test Summary")
    print("="*60)
    print(f"Passed: {sum(results)}/{len(results)}")

    if all(results):
        print("\n✓ All tests passed!")
        return 0
    else:
        print("\n✗ Some tests failed")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
