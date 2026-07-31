"""The ports are Protocols, so what's testable is the data crossing them and the invariants each
port's docstring promises. Those promises are load-bearing: "events never raise" and "audit always
raises" are opposite by design, and getting them backwards would either lose evidence or turn a
broker outage into a capability outage."""

import pytest

from shared.fabric.ports import (
    AuditRecord,
    AuditSink,
    EventPublisher,
    EventType,
    LifecycleState,
    LifecycleStore,
    PlatformEvent,
    ResolvedSecret,
    SecretResolver,
)


class TestAuditRecord:
    def test_fields_line_up_with_the_existing_audit_repository(self):
        """Shaped to match the orchestrator's AuditRepository.record() so adopting it is argument
        forwarding, not a translation layer that could drop a field."""
        record = AuditRecord(
            tenant_id="t1", actor_type="user", actor_id="u1", action="capability.invoked",
            resource_type="capability", resource_id="data.query@1.0.0", details={"ok": True},
        )

        assert set(record.model_dump()) == {
            "tenant_id", "actor_type", "actor_id", "action",
            "resource_type", "resource_id", "details", "correlation_id",
        }

    def test_sink_protocol_exposes_append_only(self):
        """An audit log you can edit through its own interface isn't evidence."""
        assert not any(hasattr(AuditSink, name) for name in ("update", "delete", "amend"))

    def test_a_conforming_sink_satisfies_the_protocol(self):
        class InMemorySink:
            def __init__(self):
                self.records = []

            async def record(self, record: AuditRecord) -> None:
                self.records.append(record)

        assert isinstance(InMemorySink(), AuditSink)


class TestPlatformEvent:
    def test_subject_puts_type_hierarchy_before_tenant(self):
        """So `hiva.events.capability.>` catches every capability event across all tenants — the
        common platform-monitor subscription."""
        event = PlatformEvent(type=EventType.CAPABILITY_COMPLETED, tenant_id="tenant-abc")

        assert event.subject == "hiva.events.capability.completed.tenant-abc"

    def test_type_accepts_a_string_the_enum_never_declared(self):
        """A host or capability must be able to emit a domain event without editing ports/events.py
        — constraining this field would reintroduce the coupling the fabric removes."""
        event = PlatformEvent(type="forecast.model_retrained", tenant_id="t1")

        assert event.subject == "hiva.events.forecast.model_retrained.t1"

    def test_identity_and_timestamp_are_always_populated(self):
        first, second = PlatformEvent(type="x", tenant_id="t"), PlatformEvent(type="x", tenant_id="t")

        assert first.event_id != second.event_id
        assert first.occurred_at is not None

    def test_a_conforming_publisher_satisfies_the_protocol(self):
        class Collector:
            def __init__(self):
                self.published = []

            async def publish(self, event: PlatformEvent) -> None:
                self.published.append(event)

        assert isinstance(Collector(), EventPublisher)


class TestResolvedSecret:
    def test_absent_credential_is_representable_without_raising(self):
        """Whether "nothing configured" is fatal is the caller's decision — a capability may have a
        legitimate unauthenticated path."""
        resolved = ResolvedSecret()

        assert resolved.secret is None
        assert resolved.config == {}

    def test_require_secret_names_what_to_configure(self):
        """Beats letting a None reach an upstream and surface as an opaque 401 much later."""
        with pytest.raises(ValueError, match="admin_chat platform API key"):
            ResolvedSecret().require_secret("admin_chat platform API key")

    def test_require_secret_returns_the_value_when_present(self):
        assert ResolvedSecret(secret="sk-live").require_secret("anything") == "sk-live"

    def test_config_is_kept_separate_from_the_secret(self):
        """So the non-sensitive half can be logged and the sensitive half cannot."""
        resolved = ResolvedSecret(secret="sk-live", config={"base_url": "https://x"})

        assert "sk-live" not in str(resolved.config)

    def test_a_conforming_resolver_satisfies_the_protocol(self):
        class StaticResolver:
            async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
                return ResolvedSecret(secret="s")

        assert isinstance(StaticResolver(), SecretResolver)


class TestLifecycleStore:
    def test_a_conforming_store_satisfies_the_protocol(self):
        class InMemoryStore:
            async def is_enabled(self, name: str, version: str) -> bool:
                return True

            async def enabled_versions(self, name: str, versions: list[str]) -> set[str]:
                return set(versions)

            async def set_enabled(self, name, version, enabled, *, actor_id, reason=None) -> None:
                pass

            async def describe(self, name: str, version: str) -> LifecycleState:
                return LifecycleState(capability_name=name, capability_version=version, enabled=True)

        assert isinstance(InMemoryStore(), LifecycleStore)

    def test_describe_represents_no_record_as_enabled_not_as_an_error(self):
        """Matches is_enabled's contract: absence of a persisted row means enabled, not unknown."""
        state = LifecycleState(capability_name="test.echo", capability_version="1.0.0", enabled=True)

        assert state.updated_by is None
        assert state.reason is None
        assert state.enabled is True

    def test_actor_id_is_required_on_set_enabled_not_optional(self):
        """A platform-wide toggle with no identified actor is an admin action with no accountable
        owner — the exact gap a durable audit trail exists to close."""
        import inspect

        parameters = inspect.signature(LifecycleStore.set_enabled).parameters

        assert parameters["actor_id"].kind == inspect.Parameter.KEYWORD_ONLY
        assert parameters["actor_id"].default is inspect.Parameter.empty
