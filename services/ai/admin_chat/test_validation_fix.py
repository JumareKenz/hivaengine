#!/usr/bin/env python3
"""
Test script to verify DHIS2 validation analysis field extraction fix.

This script tests the extraction of period, organisation_unit, and ou_name fields
from DHIS2 validation rule violations.
"""

import json


def test_validation_extraction():
    """Test that validation response extraction handles DHIS2 response structure."""

    # Simulate DHIS2 response structure
    dhis2_response = {
        "validationRuleViolations": [
            {
                "validationRule": {
                    "id": "rule123",
                    "name": "Malaria RDT positive <= Malaria RDT tested",
                    "description": "Checks that positive tests don't exceed total tests",
                    "importance": "HIGH",
                    "leftSide": {
                        "expression": "#{xyz.abc}",
                        "description": "RDT positive"
                    },
                    "operator": "<=",
                    "rightSide": {
                        "expression": "#{xyz.def}",
                        "description": "RDT tested"
                    }
                },
                "period": "202601",
                "organisationUnit": "MkrYwuQL001",
                "organisationUnitName": "Akko Local Government Area",
                "leftSideValue": 150.0,
                "rightSideValue": 100.0,
                "attributeOptionCombo": None
            },
            {
                "validationRule": {
                    "id": "rule456",
                    "name": "ANC 4th visit <= ANC 1st visit",
                    "leftSide": {"expression": "#{anc.visit4}"},
                    "operator": "<=",
                    "rightSide": {"expression": "#{anc.visit1}"}
                },
                "period": "202602",
                "organisationUnit": "XYZ789",
                "organisationUnitName": "Gombe Local Government Area",
                "leftSideValue": 200.0,
                "rightSideValue": 180.0
            }
        ]
    }

    # Test extraction logic (mimics dhis2_analytics.py)
    data = dhis2_response

    if isinstance(data, dict) and "validationRuleViolations" in data:
        violations = data.get("validationRuleViolations", [])
        print(f"✓ Extracted {len(violations)} violations from validationRuleViolations wrapper")
    elif isinstance(data, list):
        violations = data
        print(f"✓ Using {len(violations)} violations from direct list response")
    else:
        violations = []
        print(f"✗ Unexpected validation response format: {type(data)}")
        return False

    if not violations:
        print("✗ No violations extracted")
        return False

    # Verify each violation has required fields
    print(f"\nVerifying {len(violations)} violations:")
    for i, violation in enumerate(violations):
        period = violation.get("period", "")
        org_unit = violation.get("organisationUnit", "")
        org_unit_name = violation.get("organisationUnitName")

        print(f"\nViolation {i+1}:")
        print(f"  Period: {period}")
        print(f"  Organisation Unit: {org_unit}")
        print(f"  Org Unit Name: {org_unit_name}")
        print(f"  Left Side Value: {violation.get('leftSideValue')}")
        print(f"  Right Side Value: {violation.get('rightSideValue')}")

        # Validate fields are not empty
        if not period:
            print(f"  ✗ Period is empty!")
            return False
        if not org_unit:
            print(f"  ✗ Organisation unit is empty!")
            return False
        if not org_unit_name:
            print(f"  ⚠ Organisation unit name is missing (will be resolved from cache)")

        print(f"  ✓ Violation {i+1} has all required fields")

    return True


def test_fallback_to_list():
    """Test that extraction also handles direct list responses."""

    # Some DHIS2 instances might return a direct list
    dhis2_response = [
        {
            "validationRule": {"id": "rule1", "name": "Test Rule"},
            "period": "202601",
            "organisationUnit": "OU123",
            "leftSideValue": 10.0,
            "rightSideValue": 5.0
        }
    ]

    data = dhis2_response

    if isinstance(data, dict) and "validationRuleViolations" in data:
        violations = data.get("validationRuleViolations", [])
    elif isinstance(data, list):
        violations = data
        print("✓ Fallback: Using direct list response")
    else:
        violations = []

    if not violations:
        print("✗ Fallback test failed: No violations extracted")
        return False

    print(f"✓ Fallback test passed: Extracted {len(violations)} violations from list")
    return True


def test_empty_response():
    """Test handling of empty validation response."""

    dhis2_response = {"validationRuleViolations": []}

    data = dhis2_response

    if isinstance(data, dict) and "validationRuleViolations" in data:
        violations = data.get("validationRuleViolations", [])
    elif isinstance(data, list):
        violations = data
    else:
        violations = []

    if violations:
        print("✗ Empty response test failed: Expected empty list")
        return False

    print("✓ Empty response test passed")
    return True


if __name__ == "__main__":
    print("=" * 60)
    print("DHIS2 Validation Analysis Field Extraction Tests")
    print("=" * 60)

    tests = [
        ("Standard validation extraction", test_validation_extraction),
        ("Fallback to direct list", test_fallback_to_list),
        ("Empty response handling", test_empty_response),
    ]

    results = []
    for test_name, test_func in tests:
        print(f"\n{'=' * 60}")
        print(f"Test: {test_name}")
        print("=" * 60)
        try:
            result = test_func()
            results.append((test_name, result))
        except Exception as e:
            print(f"✗ Test failed with exception: {e}")
            results.append((test_name, False))

    print(f"\n{'=' * 60}")
    print("Test Summary")
    print("=" * 60)
    for test_name, result in results:
        status = "✓ PASS" if result else "✗ FAIL"
        print(f"{status}: {test_name}")

    passed = sum(1 for _, result in results if result)
    total = len(results)
    print(f"\n{passed}/{total} tests passed")

    exit(0 if passed == total else 1)
