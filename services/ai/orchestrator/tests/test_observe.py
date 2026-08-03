"""
`observe_node` — reached only after a failed capability/workflow/plan round (build.py's
_after_capability_execution gates this, not observe_node itself). One more prompt-embedded-JSON
LLM call deciding done/replan/ask_user, degrading to "done" on any parse/LLM failure — never
crashes or loops the turn on its own.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import json

import pytest

from pydantic import BaseModel

from app.core.graph_state import AgentName, ToolCall, TurnInput
from app.graph.nodes.observe import observe_node
from shared.fabric.contracts import CapabilityDescriptor, CapabilityHealth, CapabilityPermissions, HealthStatus, Stability
from shared.fabric.registry import CapabilityRegistry


class _FakeInput(BaseModel):
    pass


class _FakeCapability:
    """Enough to satisfy the Capability protocol for CapabilityRegistry.describe() — matches the
    same fixture shape used in tests/test_capability_selection.py."""

    def __init__(self, name: str, *, supported_connector_types: list[str] | None = None) -> None:
        self.descriptor = CapabilityDescriptor(
            name=name, version="0.1.0", title=name, description=f"Test capability {name}.",
            category="test", stability=Stability.STABLE,
            permissions=CapabilityPermissions(),
            supported_connector_types=supported_connector_types or [],
            input_model=_FakeInput, output_model=_FakeInput,
        )

    async def execute(self, request, ctx):
        raise NotImplementedError

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


def _state(*, error: str = "upstream unavailable", replan_count: int = 0, tool_name: str = "data.query_dhis2") -> dict:
    return {
        "turn_input": TurnInput(text="what's the immunization trend in our DHIS2 data?"),
        "tool_calls": [
            ToolCall(
                call_id="c1", tool_name=tool_name, agent=AgentName.CAPABILITY,
                input={}, status="failed", error=error,
            )
        ],
        "replan_count": replan_count,
    }


class _FakeRouter:
    def __init__(self, response: dict | str) -> None:
        self._response = response
        self.messages: list[dict] = []

    async def chat(self, messages, task, temperature=0.0):
        self.messages = messages
        return self._response if isinstance(self._response, str) else json.dumps(self._response)

    async def chat_with_usage(self, messages, task, temperature=0.0):
        from shared.llm.client import LLMResponse, LLMUsage

        content = await self.chat(messages, task, temperature)
        return LLMResponse(
            content=content,
            usage=LLMUsage(provider="fake", model="fake", prompt_tokens=1, completion_tokens=1, total_tokens=2, latency_ms=1),
        )


@pytest.mark.asyncio
class TestObserveNode:
    async def test_replan_decision_sets_context_and_bumps_count(self, monkeypatch):
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router",
            lambda: _FakeRouter({"decision": "replan", "note": "try data.query instead"}),
        )

        update = await observe_node(_state(replan_count=0))
        assert update["replan_decision"] == "replan"
        assert update["replan_context"] == "try data.query instead"
        assert update["replan_count"] == 1

    async def test_ask_user_decision_becomes_final_response(self, monkeypatch):
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router",
            lambda: _FakeRouter(
                {"decision": "ask_user", "note": "You don't have a DHIS2 connection configured — could you connect one?"}
            ),
        )

        update = await observe_node(_state())
        assert update["replan_decision"] == "ask_user"
        assert update["final_response"] == "You don't have a DHIS2 connection configured — could you connect one?"
        assert "replan_context" not in update

    async def test_ask_user_with_known_connector_type_produces_connection_wizard(self, monkeypatch):
        """The Dynamic UI increment's concrete realization of "Connect our PostgreSQL database ->
        AI opens Connection Wizard" — triggered by a real, resolvable capability's real
        supported_connector_types, never invented."""
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("data.query_dhis2", supported_connector_types=["dhis2"]))
        monkeypatch.setattr("app.graph.nodes.observe.get_capability_registry", lambda: registry)
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router",
            lambda: _FakeRouter({"decision": "ask_user", "note": "Could you connect a DHIS2 source?"}),
        )

        update = await observe_node(_state(tool_name="data.query_dhis2"))
        artifacts = update.get("artifacts", [])
        assert len(artifacts) == 1
        assert artifacts[0].type == "connection_wizard"
        assert artifacts[0].spec["connectorType"] == "dhis2"

    async def test_ask_user_with_no_connector_type_produces_no_artifact(self, monkeypatch):
        registry = CapabilityRegistry()
        registry.register(_FakeCapability("knowledge.answer", supported_connector_types=[]))
        monkeypatch.setattr("app.graph.nodes.observe.get_capability_registry", lambda: registry)
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router",
            lambda: _FakeRouter({"decision": "ask_user", "note": "Could you clarify the question?"}),
        )

        update = await observe_node(_state(tool_name="knowledge.answer"))
        assert update.get("artifacts", []) == []

    async def test_ask_user_with_unresolvable_tool_name_produces_no_artifact(self, monkeypatch):
        """A workflow-shaped tool_name ("workflow:...") or anything else the registry can't
        resolve degrades to no artifact — never a guessed connector type."""
        registry = CapabilityRegistry()
        monkeypatch.setattr("app.graph.nodes.observe.get_capability_registry", lambda: registry)
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router",
            lambda: _FakeRouter({"decision": "ask_user", "note": "Could you clarify?"}),
        )

        update = await observe_node(_state(tool_name="workflow:adhoc_x"))
        assert update.get("artifacts", []) == []

    async def test_done_decision_produces_no_final_response_or_context(self, monkeypatch):
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router",
            lambda: _FakeRouter({"decision": "done", "note": ""}),
        )

        update = await observe_node(_state())
        assert update["replan_decision"] == "done"
        assert "final_response" not in update
        assert "replan_context" not in update

    async def test_malformed_response_degrades_to_done(self, monkeypatch):
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _FakeRouter("not json"))

        update = await observe_node(_state())
        assert update["replan_decision"] == "done"

    async def test_llm_exception_degrades_to_done(self, monkeypatch):
        class _RaisingRouter:
            async def chat_with_usage(self, *a, **k):
                raise RuntimeError("provider down")

        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _RaisingRouter())

        update = await observe_node(_state())
        assert update["replan_decision"] == "done"

    async def test_round_number_reflects_prior_replan_count(self, monkeypatch):
        fake = _FakeRouter({"decision": "done", "note": ""})
        monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)

        await observe_node(_state(replan_count=1))
        # round_number = replan_count + 1 = 2, threaded into the prompt
        system_prompt = fake.messages[0]["content"]
        assert "attempt 2" in system_prompt
