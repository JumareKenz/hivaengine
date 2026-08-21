#!/usr/bin/env python3
"""Lago billing-plan/metric provisioning — "a human needs to configure billing plans,
billable metrics, and per-org customer records through Lago's own UI/API" (the gap flagged in
services/ai/chatbot_platform/app/services/lago_client.py and services/ai/shared/hiu/__init__.py
since Lago was first wired in). This script is that provisioning, expressed as idempotent code
against Lago's API instead of manual UI clicks, so it can be re-run safely (e.g. after editing
HIU_PLANS/HIU_PACKS in shared/hiu/costs.py) rather than drifting out of sync with a UI-only setup.

Pricing model this encodes (see shared/hiu/costs.py — the single source of truth for the
numbers; this script only shapes them into Lago's API):

  - One billable metric, "hiu_consumption" (sum_agg over event property "hiu_amount"). Every
    HIU debit — regardless of which of the 13 Intelligence categories/actions it came from —
    is emitted under this one metric code (see lago_client.py's docstring for why: HIU_PACKS
    is a single declining per-unit rate over *total* HIU volume, not a separate rate per
    action, so one graduated charge per plan is the correct shape, not dozens).
  - One plan per non-enterprise HIU_PLANS tier (free/starter/growth/business — "enterprise" is
    explicitly negotiated per HIU_PLANS' own price_usd=None and has no self-serve plan here).
    Each plan charges its monthly price_usd as a flat subscription fee, then a graduated charge
    on hiu_consumption: the plan's own included_hius are free, and every HIU beyond that is
    priced using the same declining per-unit rate an org would pay buying that many HIU in a
    one-off pack (HIU_PACKS) — i.e., the overage rate an org effectively "unlocks" as it uses
    more HIU in a month mirrors the discount it would get buying a bigger pack outright. This is
    a first-cut mapping (the pricing sheet doesn't itself specify how overage stacks on top of
    a plan's base allowance) — re-run this script after adjusting BUILD_GRADUATED_RANGES below
    if that assumption changes.

Idempotent: safe to re-run. Each resource is looked up by its `code` first; created if absent,
updated in place if already there (Lago's plans/billable_metrics are both addressable by code).

Requires LAGO_API_URL and LAGO_API_KEY in the environment (same variables
chatbot_platform/app/core/config.py reads). This whole script (billable metric creation,
plan creation with billable_metric_id-referenced graduated charges, and the underscore-free
"lagodb"/"lagoredis"/"lagoapi" network aliases this stack's docker-compose.yml now defines)
was validated against a live local Lago instance while writing it, not written from API docs
alone — two real gaps that surfaced doing that: (1) Ruby's URI parser rejects any hostname
containing an underscore when parsing DATABASE_URL/REDIS_URL at Rails boot, which is why those
aliases exist; (2) a plan's charge references a billable metric by `billable_metric_id` (the
metric's Lago-assigned UUID from ensure_billable_metric's return value), not the more
plausible-looking `billable_metric_code` — using the wrong field 404s as
"billable_metrics_not_found" instead of a clearer validation error.

Bootstrapping a fresh Lago instance (LAGO_DISABLE_SIGNUP=true means the front-end signup flow
is off, so the first organization/API key has to be created directly):

  docker compose up -d lago_db lago_redis lago_api
  docker exec hiva_lago_api bin/rails runner "
    org = Organization.create!(name: 'HIVA')
    key = org.api_keys.create!
    puts key.value
  "

Run (against that key):
  LAGO_API_URL=http://localhost:3100 LAGO_API_KEY=<key> python /opt/hiva/scripts/lago_billing_setup.py
"""

import os
import sys

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services", "ai", "shared"))
from hiu.costs import HIU_PACKS, HIU_PLANS  # noqa: E402

HIU_CONSUMPTION_METRIC_CODE = "hiu_consumption"  # must match lago_client.py's constant of the same name


def _client() -> httpx.Client:
    api_url = os.environ.get("LAGO_API_URL")
    api_key = os.environ.get("LAGO_API_KEY")
    if not api_url or not api_key:
        raise SystemExit("LAGO_API_URL and LAGO_API_KEY must both be set in the environment.")
    return httpx.Client(base_url=api_url.rstrip("/"), headers={"Authorization": f"Bearer {api_key}"}, timeout=15.0)


def ensure_billable_metric(client: httpx.Client) -> str:
    """Returns the metric's lago_id — plans reference charges by billable_metric_id (Lago's
    internal UUID), not by the human-assigned code; confirmed against a live instance, since
    a plausible-looking `billable_metric_code` field on a charge is silently *not* how Lago's
    API resolves it and fails with a 404 ("billable_metrics_not_found") instead of a 422."""
    existing = client.get(f"/api/v1/billable_metrics/{HIU_CONSUMPTION_METRIC_CODE}")
    payload = {
        "billable_metric": {
            "name": "HIU Consumption",
            "code": HIU_CONSUMPTION_METRIC_CODE,
            "description": "Every HIVA Intelligence Unit debit across all products/scopes, tagged with scope/category/action as event properties.",
            "aggregation_type": "sum_agg",
            "field_name": "hiu_amount",
        }
    }
    if existing.status_code == 200:
        resp = client.put(f"/api/v1/billable_metrics/{HIU_CONSUMPTION_METRIC_CODE}", json=payload)
        action = "updated"
    else:
        resp = client.post("/api/v1/billable_metrics", json=payload)
        action = "created"
    resp.raise_for_status()
    print(f"billable_metric '{HIU_CONSUMPTION_METRIC_CODE}': {action}")
    return resp.json()["billable_metric"]["lago_id"]


def build_graduated_ranges(included_hius: int) -> list[dict]:
    """Free range covering the plan's own included_hius, then one range per HIU_PACKS tier
    (excluding the negotiated-enterprise 50000 tier, which has no price_per_hiu) applied to
    volume beyond that allowance, at that tier's declining per-HIU rate. The last priced range
    is left open-ended (to_value=None) at the lowest per-unit rate — a real enterprise-scale
    overage negotiation happens outside this self-serve plan, not by extrapolating further."""
    ranges = [{"from_value": 0, "to_value": included_hius, "per_unit_amount": "0.0", "flat_amount": "0.0"}]

    cumulative = included_hius
    priced_tiers = [p for p in HIU_PACKS if p["price_per_hiu"] is not None]
    for i, pack in enumerate(priced_tiers):
        from_value = cumulative + 1
        is_last = i == len(priced_tiers) - 1
        to_value = None if is_last else cumulative + pack["hius"]
        ranges.append({
            "from_value": from_value,
            "to_value": to_value,
            "per_unit_amount": f"{pack['price_per_hiu']:.4f}",
            "flat_amount": "0.0",
        })
        cumulative += pack["hius"]

    return ranges


def ensure_plan(
    client: httpx.Client, code: str, name: str, price_usd: float, included_hius: int, metric_id: str
) -> None:
    payload = {
        "plan": {
            "name": name,
            "code": code,
            "interval": "monthly",
            "amount_cents": round(price_usd * 100),
            "amount_currency": "USD",
            "pay_in_advance": True,  # the flat subscription fee is billed upfront each cycle
            "bill_charges_monthly": True,
            "charges": [
                {
                    "billable_metric_id": metric_id,
                    "charge_model": "graduated",
                    "pay_in_advance": False,  # usage overage is billed in arrears, once known
                    "properties": {"graduated_ranges": build_graduated_ranges(included_hius)},
                }
            ],
        }
    }
    existing = client.get(f"/api/v1/plans/{code}")
    if existing.status_code == 200:
        resp = client.put(f"/api/v1/plans/{code}", json=payload)
        action = "updated"
    else:
        resp = client.post("/api/v1/plans", json=payload)
        action = "created"
    resp.raise_for_status()
    print(f"plan '{code}' (${price_usd}/mo, {included_hius} included HIU): {action}")


def main() -> None:
    with _client() as client:
        metric_id = ensure_billable_metric(client)
        for code, plan in HIU_PLANS.items():
            if plan["price_usd"] is None:
                print(f"plan '{code}': skipped — negotiated/enterprise, no self-serve plan")
                continue
            ensure_plan(
                client, code, name=code.capitalize(), price_usd=plan["price_usd"],
                included_hius=plan["included_hius"], metric_id=metric_id,
            )


if __name__ == "__main__":
    main()
