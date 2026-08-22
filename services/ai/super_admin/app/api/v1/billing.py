"""Platform revenue/cost/margin analytics.

Revenue is real: only `hiu_transactions` credits with reason 'paystack_topup'/'stripe_topup'
(chatbot_platform's own `app/api/v1/billing.py` webhook handlers — the only two places that ever
write those exact reason strings) count as paid revenue, priced at the real, published per-HIU
pack rate from `shared/hiu/costs.py`'s HIU_PACKS. Manual admin credits (this service's own
`POST /users/{org_id}/hiu/credit`, reason `manual_credit:...`) and any other credit reason are
free grants, not revenue, and are excluded.

Cost is NOT real — no per-call infra-cost ledger exists anywhere in this codebase (no LLM
token-cost tracking). Cost/margin here are estimates: HIU consumed × an admin-editable
`billing.estimated_cost_per_hiu` platform setting (see settings.py's DEFAULT_SETTINGS). Every
cost/margin field name in the response schemas is prefixed `estimated_` so the frontend never
presents them as measured figures.
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.models.super_admin import SuperAdmin
from app.schemas.billing import (
    AnswerQualityStats,
    BillingOverview,
    CapabilityOrgUsage,
    CapabilityStats,
    OrgBillingRow,
)

router = APIRouter(prefix="/billing", tags=["billing"])

PAID_REASONS = ("paystack_topup", "stripe_topup")

# The 5 real metered scopes today (shared/hiu/costs.py's HIU_COSTS keys) mapped to the product
# names used elsewhere in this codebase/docs (REAL-DATA-VERIFICATION-2026-08.md) — "capability"
# in the sense the user asked for ("HivaLink, Hivadox etc"), not the 13-category HIU_ACTIONS
# reference table, since only these 5 are actually wired into metering.
CAPABILITY_NAMES = {
    "hivalink": "HivaLink",
    "dhis2": "DHIS2 Intelligence",
    "documents": "Hivadox",
    "vetting": "HivaTrace",
    "chatbots": "Hiva Assistant",
}


async def _get_cost_per_hiu(db: AsyncSession) -> float:
    from app.models.platform_setting import PlatformSetting
    from sqlalchemy import select

    result = await db.execute(
        select(PlatformSetting).where(PlatformSetting.key == "billing.estimated_cost_per_hiu")
    )
    setting = result.scalar_one_or_none()
    return float(setting.value) if setting else 0.02


def _price_per_hiu(hius: int) -> float:
    """Real per-HIU price for an exact pack size; falls back to a volume-weighted average
    across all sellable packs for the rare credit that doesn't match a published pack size."""
    from shared.hiu import HIU_PACKS

    for pack in HIU_PACKS:
        if pack["hius"] == hius and pack["price_usd"] is not None:
            return float(pack["price_per_hiu"])

    sellable = [p for p in HIU_PACKS if p["price_usd"] is not None]
    total_hius = sum(p["hius"] for p in sellable)
    return sum(p["price_usd"] for p in sellable) / total_hius if total_hius else 0.0


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


@router.get("/overview", response_model=BillingOverview)
async def billing_overview(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    cost_per_hiu = await _get_cost_per_hiu(db)

    credit_rows = await db.execute(
        text(
            "SELECT delta, reason FROM hiu_transactions "
            "WHERE delta > 0 AND reason = ANY(:reasons) AND created_at >= :s"
        ).bindparams(reasons=list(PAID_REASONS), s=s)
    )
    hius_sold = 0
    revenue_usd = 0.0
    for r in credit_rows.mappings().all():
        hius_sold += int(r["delta"])
        revenue_usd += r["delta"] * _price_per_hiu(int(r["delta"]))

    debit_rows = await db.execute(
        text(
            "SELECT scope, SUM(-delta) as consumed FROM hiu_transactions "
            "WHERE delta < 0 AND created_at >= :s GROUP BY scope"
        ).bindparams(s=s)
    )
    consumption_by_scope: dict[str, int] = {}
    hius_consumed = 0
    for r in debit_rows.mappings().all():
        amt = int(r["consumed"] or 0)
        consumption_by_scope[r["scope"] or "unknown"] = amt
        hius_consumed += amt

    estimated_cost_usd = round(hius_consumed * cost_per_hiu, 2)
    estimated_margin_usd = round(revenue_usd - estimated_cost_usd, 2)
    estimated_margin_pct = (
        round(estimated_margin_usd / revenue_usd * 100, 1) if revenue_usd else None
    )

    return BillingOverview(
        period_days=days,
        hius_sold=hius_sold,
        hius_consumed=hius_consumed,
        revenue_usd=round(revenue_usd, 2),
        consumption_by_scope=consumption_by_scope,
        estimated_cost_per_hiu=cost_per_hiu,
        estimated_cost_usd=estimated_cost_usd,
        estimated_margin_usd=estimated_margin_usd,
        estimated_margin_pct=estimated_margin_pct,
    )


@router.get("/by-org", response_model=list[OrgBillingRow])
async def billing_by_org(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    s = _since(days)
    cost_per_hiu = await _get_cost_per_hiu(db)

    rows = await db.execute(
        text(
            "SELECT t.org_id, o.name as org_name, "
            "SUM(CASE WHEN t.delta > 0 AND t.reason = ANY(:reasons) THEN t.delta ELSE 0 END) as sold, "
            "SUM(CASE WHEN t.delta < 0 THEN -t.delta ELSE 0 END) as consumed "
            "FROM hiu_transactions t "
            "LEFT JOIN organizations o ON o.id::text = t.org_id "
            "WHERE t.created_at >= :s "
            "GROUP BY t.org_id, o.name"
        ).bindparams(reasons=list(PAID_REASONS), s=s)
    )

    result = []
    for r in rows.mappings().all():
        sold = int(r["sold"] or 0)
        consumed = int(r["consumed"] or 0)
        revenue_usd = round(sold * _price_per_hiu(sold), 2) if sold else 0.0
        estimated_cost_usd = round(consumed * cost_per_hiu, 2)

        balance_row = await db.execute(
            text("SELECT balance FROM hiu_balances WHERE org_id = :oid").bindparams(oid=r["org_id"])
        )
        result.append(OrgBillingRow(
            org_id=r["org_id"],
            org_name=r["org_name"] or "(unknown org)",
            hius_sold=sold,
            hius_consumed=consumed,
            revenue_usd=revenue_usd,
            estimated_cost_usd=estimated_cost_usd,
            estimated_margin_usd=round(revenue_usd - estimated_cost_usd, 2),
            current_balance=balance_row.scalar() or 0,
        ))
    return sorted(result, key=lambda r: r.revenue_usd, reverse=True)


@router.get("/by-capability", response_model=list[CapabilityStats])
async def billing_by_capability(
    days: int = Query(30, ge=1, le=365),
    top_n: int = Query(5, ge=1, le=20),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Usage/spend broken down per product capability — 'who's using HivaLink vs Hivadox vs
    HivaTrace and how much are they spending' (each org's own top-line billing figures already
    exist in /billing/by-org; this slices the same real hiu_transactions ledger by scope
    instead of by org)."""
    s = _since(days)
    cost_per_hiu = await _get_cost_per_hiu(db)

    rows = await db.execute(
        text(
            "SELECT t.scope, t.org_id, o.name as org_name, SUM(-t.delta) as consumed "
            "FROM hiu_transactions t "
            "LEFT JOIN organizations o ON o.id::text = t.org_id "
            "WHERE t.delta < 0 AND t.created_at >= :s "
            "GROUP BY t.scope, t.org_id, o.name"
        ).bindparams(s=s)
    )

    by_scope: dict[str, list[dict]] = {}
    for r in rows.mappings().all():
        scope = r["scope"] or "unknown"
        by_scope.setdefault(scope, []).append(
            {"org_id": r["org_id"], "org_name": r["org_name"] or "(unknown org)", "consumed": int(r["consumed"] or 0)}
        )

    result = []
    for scope, display_name in CAPABILITY_NAMES.items():
        org_rows = sorted(by_scope.get(scope, []), key=lambda x: x["consumed"], reverse=True)
        total_consumed = sum(x["consumed"] for x in org_rows)
        result.append(CapabilityStats(
            scope=scope,
            display_name=display_name,
            hius_consumed=total_consumed,
            estimated_spend_usd=round(total_consumed * cost_per_hiu, 2),
            distinct_orgs=len(org_rows),
            top_orgs=[
                CapabilityOrgUsage(
                    org_id=x["org_id"], org_name=x["org_name"], hius_consumed=x["consumed"],
                    estimated_spend_usd=round(x["consumed"] * cost_per_hiu, 2),
                )
                for x in org_rows[:top_n]
            ],
        ))
    return sorted(result, key=lambda r: r.hius_consumed, reverse=True)


@router.get("/answer-quality", response_model=AnswerQualityStats)
async def answer_quality(
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Whether Hiva is 'giving the right answer' — the only real, already-collected signal for
    this is `messages.confidence_score` (this service's own RAG retrieval confidence) and
    `conversations.satisfaction_rating` (explicit user feedback, if ever submitted). Both are
    scoped to chatbot_platform's own conversations (Hiva Assistant + Hivadox document Q&A) —
    HivaLink and DHIS2 Intelligence run through admin_chat's separate `hiva_db` database, whose
    conversation-quality data isn't reachable from here yet, so this deliberately does not
    fabricate a number for those two."""
    s = _since(days)

    msg_row = await db.execute(
        text(
            "SELECT COUNT(*) as total, "
            "COUNT(confidence_score) as scored, "
            "AVG(confidence_score) as avg_conf, "
            "COUNT(*) FILTER (WHERE is_grounded IS NOT NULL) as grounded_scored, "
            "COUNT(*) FILTER (WHERE is_grounded) as grounded_true "
            "FROM messages WHERE role = 'assistant' AND created_at >= :s"
        ).bindparams(s=s)
    )
    m = msg_row.mappings().first()

    sat_row = await db.execute(
        text(
            "SELECT COUNT(*) as rated, AVG(satisfaction_rating) as avg_sat "
            "FROM conversations WHERE satisfaction_rating IS NOT NULL AND created_at >= :s"
        ).bindparams(s=s)
    )
    sat = sat_row.mappings().first()
    sat_count = int(sat["rated"] or 0) if sat else 0

    grounded_scored = int(m["grounded_scored"] or 0)
    note = (
        "Reflects Hiva Assistant / Hivadox RAG confidence only (chatbot_platform's own data). "
        "HivaLink and DHIS2 Intelligence conversation quality lives in admin_chat's separate "
        "database and isn't wired into this dashboard yet."
    )
    if not sat_count:
        note += " No user satisfaction ratings have been collected yet — that feature exists but isn't in use."

    return AnswerQualityStats(
        scored_message_count=int(m["scored"] or 0),
        total_message_count=int(m["total"] or 0),
        avg_confidence_score=round(float(m["avg_conf"]), 3) if m["avg_conf"] is not None else None,
        grounded_message_count=int(m["grounded_true"] or 0),
        grounded_pct=round(int(m["grounded_true"] or 0) / grounded_scored * 100, 1) if grounded_scored else None,
        satisfaction_ratings_collected=sat_count,
        avg_satisfaction_rating=round(float(sat["avg_sat"]), 2) if sat and sat["avg_sat"] is not None else None,
        note=note,
    )
