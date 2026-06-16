#!/usr/bin/env python3
"""
Simplified Vetting Test - Tests endpoint with various scenarios
"""

import asyncio
import json
import httpx
import time
from datetime import datetime


API_BASE_URL = "http://localhost:8400/api/v1"
API_KEY = "cp_4-2Eobqm9JuQeAVx8-Km0BgxzoDKGyH80vvC3PgfNd4"


async def test_vetting(claim_id: str, org_id: str = None, description: str = "") -> dict:
    """Test vetting endpoint."""
    url = f"{API_BASE_URL}/vetting/claim"

    payload = {
        "claim_id": claim_id,
        "options": {
            "include_ai_recommendation": True,
            "checks": ["price", "dosage", "eligibility", "drug_flags"]
        }
    }

    if org_id:
        payload["org_id"] = org_id

    headers = {
        "X-API-Key": API_KEY,
        "Content-Type": "application/json"
    }

    start = time.time()

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.post(url, json=payload, headers=headers)
            elapsed_ms = int((time.time() - start) * 1000)

            return {
                "description": description,
                "claim_id": claim_id,
                "success": response.status_code == 200,
                "status_code": response.status_code,
                "response": response.json() if response.status_code == 200 else None,
                "error": response.text if response.status_code != 200 else None,
                "elapsed_ms": elapsed_ms
            }
        except Exception as e:
            elapsed_ms = int((time.time() - start) * 1000)
            return {
                "description": description,
                "claim_id": claim_id,
                "success": False,
                "status_code": None,
                "response": None,
                "error": str(e),
                "elapsed_ms": elapsed_ms
            }


async def main():
    print("╔══════════════════════════════════════════════════════╗")
    print("║  HIVA AI Vetting - Simplified Test                  ║")
    print("╚══════════════════════════════════════════════════════╝")
    print("")

    # Test scenarios
    test_cases = [
        ("CLM-2026-001", "09f0bda0-2932-4864-8d5c-2d2f50dd7745", "Test claim 1"),
        ("CLM-2026-002", "09f0bda0-2932-4864-8d5c-2d2f50dd7745", "Test claim 2"),
        ("CLM-2026-003", "09f0bda0-2932-4864-8d5c-2d2f50dd7745", "Test claim 3"),
        ("TEST-CLAIM-001", None, "Non-existent claim (should 404)"),
        ("CLM-INVALID<>", None, "Invalid claim ID (should fail validation)"),
    ]

    results = []

    for claim_id, org_id, description in test_cases:
        print(f"\n→ Testing: {description}")
        print(f"  Claim ID: {claim_id}")

        result = await test_vetting(claim_id, org_id, description)

        if result['success']:
            status = result['response'].get('vetting_status', 'UNKNOWN')
            print(f"  ✅ Success: {status} ({result['elapsed_ms']}ms)")
        else:
            print(f"  ❌ Error ({result['status_code']}): {result['error'][:100]}")

        results.append(result)
        await asyncio.sleep(0.5)

    # Generate report
    print("\n" + "="*70)
    print("SUMMARY")
    print("="*70)

    successful = sum(1 for r in results if r['success'])
    print(f"\nSuccessful: {successful}/{len(results)}")

    for result in results:
        status_icon = "✅" if result['success'] else "❌"
        print(f"{status_icon} {result['description']}: {result['status_code']}")

    # Save detailed report
    report_lines = []
    report_lines.append("# HIVA AI Vetting - Test Report")
    report_lines.append(f"\n**Date:** {datetime.now()}")
    report_lines.append(f"\n## Results\n")

    for i, result in enumerate(results, 1):
        report_lines.append(f"\n### Test {i}: {result['description']}")
        report_lines.append(f"- Claim ID: `{result['claim_id']}`")
        report_lines.append(f"- Status Code: {result['status_code']}")
        report_lines.append(f"- Success: {result['success']}")
        report_lines.append(f"- Time: {result['elapsed_ms']}ms")

        if result['success'] and result['response']:
            resp = result['response']
            report_lines.append(f"- Vetting Status: **{resp.get('vetting_status')}**")
            report_lines.append(f"- Checks Run: {len(resp.get('checks', []))}")

            if resp.get('ai_recommendation'):
                report_lines.append(f"- AI Recommendation: {resp['ai_recommendation'].get('overall_recommendation')}")
        elif result['error']:
            report_lines.append(f"- Error: {result['error'][:200]}")

    with open("/opt/hiva/VETTING_LIVE_TEST_REPORT.md", "w") as f:
        f.write("\n".join(report_lines))

    print("\n✅ Report saved to /opt/hiva/VETTING_LIVE_TEST_REPORT.md")


if __name__ == "__main__":
    asyncio.run(main())
