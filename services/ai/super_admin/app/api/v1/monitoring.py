"""Evaluation & monitoring: Hiva Ask visibility (a real product gap — see hiva_ask() below)
and an on-demand health check that evaluates real conditions across the platform and writes
them as SystemAlert rows, instead of /alerts staying an empty manual-entry-only table."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.config import settings
from app.models.super_admin import SuperAdmin
from app.models.system_alert import SystemAlert
from app.schemas.monitoring import HealthCheckFinding, HealthCheckResult, HivaAskStats

logger = logging.getLogger("hiva.super_admin.monitoring")
router = APIRouter(prefix="/monitoring", tags=["monitoring"])


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


@router.get("/hiva-ask", response_model=HivaAskStats)
async def hiva_ask_stats(days: int = 30, admin: SuperAdmin = Depends(require_super_admin)):
    """Hiva Ask (the concierge/router chat at ask.hiva.chat) lives entirely in LibreChat's own
    Mongo — chatbot_platform's Postgres (everything else on this dashboard) has never heard of
    it. empty_response_rate_pct is a direct regression guard for a real bug found and fixed in
    this same product: openai/gpt-oss-120b's reasoning tokens shared the same budget as the
    final answer with no cap set, so every real reply came back as an empty string until
    max_tokens/reasoning_effort were added to the request. If this climbs again, that
    regression (or a new variant of it) is back."""
    try:
        from motor.motor_asyncio import AsyncIOMotorClient

        client = AsyncIOMotorClient(settings.LIBRECHAT_MONGO_URI, serverSelectionTimeoutMS=3000)
        db = client[settings.LIBRECHAT_MONGO_DB]
        s = _since(days)

        conv_ids = await db.conversations.find(
            {"model": "hiva-ask", "createdAt": {"$gte": s}}, {"conversationId": 1}
        ).to_list(length=None)
        conversation_count = len(conv_ids)

        cursor = db.messages.find(
            {"sender": "Hiva Ask", "createdAt": {"$gte": s}}, {"text": 1}
        )
        total = 0
        empty = 0
        char_sum = 0
        async for m in cursor:
            total += 1
            text_val = m.get("text") or ""
            if not text_val.strip():
                empty += 1
            else:
                char_sum += len(text_val)
        client.close()

        non_empty = total - empty
        return HivaAskStats(
            period_days=days,
            conversation_count=conversation_count,
            message_count=total,
            empty_response_count=empty,
            empty_response_rate_pct=round(empty / total * 100, 1) if total else None,
            avg_response_chars=round(char_sum / non_empty, 0) if non_empty else None,
            note="Usage lives in LibreChat's own Mongo, not this database — reachability of "
                 "that datastore from this service is a real, separate dependency.",
        )
    except Exception as exc:
        logger.warning("hiva_ask_stats: could not reach LibreChat Mongo: %s", exc)
        return HivaAskStats(
            period_days=days,
            conversation_count=0,
            message_count=0,
            empty_response_count=0,
            empty_response_rate_pct=None,
            avg_response_chars=None,
            note=f"Could not reach LibreChat's Mongo just now ({exc.__class__.__name__}) — "
                 "showing no data rather than guessing.",
        )


async def _create_alert_if_new(
    db: AsyncSession, severity: str, service: str, title: str, message: str, admin_id,
) -> HealthCheckFinding:
    existing = await db.execute(
        select(SystemAlert.id).where(
            SystemAlert.service == service, SystemAlert.title == title, SystemAlert.is_resolved.is_(False),
        )
    )
    if existing.scalar_one_or_none():
        return HealthCheckFinding(severity=severity, service=service, title=title, message=message, created=False)

    db.add(SystemAlert(severity=severity, service=service, title=title, message=message, created_by_id=admin_id))
    await db.commit()
    return HealthCheckFinding(severity=severity, service=service, title=title, message=message, created=True)


@router.post("/health-check", response_model=HealthCheckResult)
async def run_health_check(
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Evaluates real conditions right now and writes any that fire as SystemAlert rows
    (deduped against any already-open alert for the same service+title, so re-running this
    doesn't spam duplicates). Triggered on demand from the dashboard rather than on a
    schedule — see this file's module docstring."""
    findings: list[HealthCheckFinding] = []
    s24 = _since(1)

    from app.api.v1.services import DOCKER_SERVICES, _build_docker_service_status, _build_service_status
    from app.services.systemd_service import KNOWN_SERVICES

    service_statuses = await asyncio.gather(
        *[_build_service_status(unit, meta) for unit, meta in KNOWN_SERVICES.items()],
        *[_build_docker_service_status(name, meta) for name, meta in DOCKER_SERVICES.items()],
    )
    for svc in service_statuses:
        if svc.port > 0 and not svc.http_healthy:
            findings.append(await _create_alert_if_new(
                db, "critical", svc.name, f"{svc.display_name} is unreachable",
                f"HTTP health check failed (systemd state: {svc.systemd_state}/{svc.systemd_sub_state}).",
                admin.id,
            ))

    low_balance_rows = await db.execute(
        text(
            "SELECT o.id, o.name, b.balance FROM hiu_balances b "
            "JOIN organizations o ON o.id::text = b.org_id "
            "WHERE b.balance < 20 AND o.is_active = true "
            "AND EXISTS (SELECT 1 FROM hiu_transactions t WHERE t.org_id = b.org_id AND t.created_at >= :s)"
        ).bindparams(s=_since(30))
    )
    for row in low_balance_rows.mappings().all():
        findings.append(await _create_alert_if_new(
            db, "warning", "platform", f"{row['name']} is low on HIU balance",
            f"Balance is {row['balance']} HIU for an org with recent usage — may hit a 402 soon.",
            admin.id,
        ))

    doc_row = (await db.execute(
        text(
            "SELECT COUNT(*) as total, COUNT(*) FILTER (WHERE status = 'failed') as failed "
            "FROM documents WHERE created_at >= :s"
        ).bindparams(s=s24)
    )).mappings().first()
    doc_total = int(doc_row["total"] or 0) if doc_row else 0
    if doc_total >= 5:
        failed_pct = int(doc_row["failed"] or 0) / doc_total * 100
        if failed_pct > 20:
            findings.append(await _create_alert_if_new(
                db, "warning", "hiva-chatbot-platform", "Hivadox document processing failure rate is high",
                f"{failed_pct:.0f}% of {doc_total} documents failed processing in the last 24h.",
                admin.id,
            ))

    quality_row = (await db.execute(
        text(
            "SELECT AVG(confidence_score) as avg_conf, "
            "100.0 * COUNT(*) FILTER (WHERE is_grounded) / NULLIF(COUNT(*) FILTER (WHERE is_grounded IS NOT NULL), 0) as grounded_pct, "
            "COUNT(*) as total "
            "FROM messages WHERE role = 'assistant' AND created_at >= :s"
        ).bindparams(s=s24)
    )).mappings().first()
    if quality_row and int(quality_row["total"] or 0) >= 10:
        grounded_pct = quality_row["grounded_pct"]
        if grounded_pct is not None and grounded_pct < 70:
            findings.append(await _create_alert_if_new(
                db, "warning", "hiva-chatbot-platform", "Hiva Assistant grounded-response rate has dropped",
                f"Only {grounded_pct:.0f}% of assistant replies in the last 24h were grounded in retrieved content.",
                admin.id,
            ))

    try:
        from motor.motor_asyncio import AsyncIOMotorClient

        client = AsyncIOMotorClient(settings.LIBRECHAT_MONGO_URI, serverSelectionTimeoutMS=3000)
        mongo = client[settings.LIBRECHAT_MONGO_DB]
        total = 0
        empty = 0
        async for m in mongo.messages.find({"sender": "Hiva Ask", "createdAt": {"$gte": s24}}, {"text": 1}):
            total += 1
            if not (m.get("text") or "").strip():
                empty += 1
        client.close()
        if total >= 5 and empty / total > 0.10:
            findings.append(await _create_alert_if_new(
                db, "warning", "hiva-ask", "Hiva Ask empty-response rate is elevated again",
                f"{empty}/{total} Hiva Ask replies in the last 24h came back empty — this is the same "
                f"failure mode fixed by capping max_tokens/reasoning_effort; check if it regressed.",
                admin.id,
            ))
    except Exception as exc:
        logger.warning("health-check: could not reach LibreChat Mongo: %s", exc)

    if any(f.created for f in findings):
        from app.core.audit_middleware import write_audit_log

        await write_audit_log(
            db, "RUN_HEALTH_CHECK", "platform", "POST", "/api/v1/admin/monitoring/health-check",
            new_value={"new_alerts": [f.title for f in findings if f.created]},
        )

    return HealthCheckResult(
        checked_at=datetime.now(timezone.utc).isoformat(),
        findings=findings,
        healthy=len(findings) == 0,
    )
