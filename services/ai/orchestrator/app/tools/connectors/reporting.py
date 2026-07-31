"""
Wraps admin_chat's generic outbound-notification route (admin_chat/app/api/v1/portal/
notifications.py — POST /api/v1/portal/notifications/email) as the orchestrator's "send this
externally" capability — the exact scenario graph/nodes/governance_gate.py's original design
named as the reason a real approval gate exists.

Structurally mirrors RestApiConnector's mutation flow (plan_mutation/execute_mutation, same
method names, different plan shape — NotificationPlan instead of MutationPlan) — action_agent.py
and governance_gate.py drive whichever action-capable connector a turn names without needing to
know which one it is; see graph/nodes/action_agent.py's module docstring.

Read-only Connector methods (fetch_schema/query/test_connection) are implemented minimally and
honestly: this connector has nothing to query, only an action to propose.
"""

import json
import time
from typing import Any, ClassVar

from pydantic import BaseModel

from app.providers.task_types import TaskType
from app.tools.connectors.base import (
    Connector,
    ConnectorContext,
    ConnectorQueryResult,
    SchemaDescriptor,
    SchemaEntity,
)
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver
from app.tools.internal.admin_chat_client import get_admin_chat_client

_PLAN_SYSTEM_PROMPT = """You are drafting a notification email based on a user's instruction. \
Default recipients if the user didn't name any (JSON list, may be empty): {default_recipients}

Respond with ONLY a JSON object, no prose: {{"recipients": ["..."], "subject": "...", \
"body_html": "<p>...</p>", "summary": "<one sentence describing what this email says and who \
it's to, for a human approving it before it sends>"}}"""


class NotificationPlan(BaseModel):
    """The reporting counterpart to rest_api.py's MutationPlan — a proposed email, not yet
    sent. Nothing here executes network I/O; that's execute_mutation's job, only after
    approval."""

    recipients: list[str]
    subject: str
    body_html: str
    summary: str


class ReportingConnector:
    connector_type: ClassVar[str] = "reporting"

    def __init__(self, credential_resolver: ConnectionCredentialResolver | None = None) -> None:
        self._client = get_admin_chat_client()
        self._credentials = credential_resolver or ConnectionCredentialResolver(connector_type="reporting")

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=[SchemaEntity(name="email", description="Send an email notification externally.")],
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        return ConnectorQueryResult(
            success=False,
            source="reporting",
            error="The reporting connector only supports action requests (send an email), not queries.",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        try:
            resolved = await self._credentials.resolve(ctx.tenant_id)
            return bool(resolved.secret)
        except Exception:
            return False

    async def plan_mutation(self, instruction: str, ctx: ConnectorContext) -> NotificationPlan:
        resolved = await self._credentials.resolve(ctx.tenant_id)
        if not resolved.secret:
            raise RuntimeError(
                "This tenant's reporting connection is missing an admin_chat platform API key."
            )
        default_recipients = resolved.config.get("default_recipients", [])

        from app.providers.model_router import get_model_router

        router = get_model_router()
        raw = await router.chat(
            [
                {
                    "role": "system",
                    "content": _PLAN_SYSTEM_PROMPT.format(default_recipients=json.dumps(default_recipients)),
                },
                {"role": "user", "content": instruction},
            ],
            task=TaskType.REASONING,
            temperature=0.0,
        )
        plan = json.loads(raw)
        recipients = plan.get("recipients") or default_recipients
        if not recipients:
            raise RuntimeError(
                "No recipients were specified and this tenant has no default_recipients configured."
            )
        return NotificationPlan(
            recipients=recipients,
            subject=str(plan["subject"]),
            body_html=str(plan["body_html"]),
            summary=str(plan.get("summary") or f"Email to {', '.join(recipients)}"),
        )

    async def execute_mutation(self, plan: dict[str, Any], ctx: ConnectorContext) -> ConnectorQueryResult:
        """Takes the plain dict form (as stored on ToolCall.output/proposed_action, round-tripped
        through JSON across the approval pause) rather than a NotificationPlan instance — keeps
        governance_gate.py connector-agnostic; it never needs to import a connector-specific
        plan type to resume one."""
        notification = NotificationPlan.model_validate(plan)
        started = time.monotonic()
        resolved = await self._credentials.resolve(ctx.tenant_id)
        result = await self._client.send_email(
            api_key=resolved.secret,
            recipients=notification.recipients,
            subject=notification.subject,
            body_html=notification.body_html,
        )
        return ConnectorQueryResult(
            success=result.success,
            answer=f"Email sent to {', '.join(notification.recipients)}." if result.success else None,
            error=result.error,
            source="reporting",
            confidence=1.0 if result.success else 0.0,
            execution_ms=int((time.monotonic() - started) * 1000),
        )
