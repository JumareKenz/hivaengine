"""
Tests for MorningBriefingGenerator and BriefingScheduler.
"""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from app.core.briefing import MorningBriefingGenerator, BriefingScheduler, Briefing


@pytest.fixture
def state_config_setup():
    from app.core.state_config import state_config_manager
    if not state_config_manager._initialized:
        state_config_manager.initialize()
    return state_config_manager


@pytest.fixture
def generator(state_config_setup):
    return MorningBriefingGenerator()


class TestBriefingGeneration:
    @pytest.mark.asyncio
    async def test_generate_for_state(self, generator):
        """Test briefing generation with mocked DB and Groq."""
        mock_db = MagicMock()
        mock_db.pool = True

        async def fake_query(sql):
            if "COUNT" in sql and "INTERVAL 1 DAY" in sql and "GROUP BY" not in sql:
                return [{"total_claims": 42}]
            elif "GROUP BY c.status" in sql:
                return [{"status": 0, "claim_count": 30}, {"status": 1, "claim_count": 12}]
            elif "GROUP BY DATE" in sql:
                return [
                    {"claim_date": "2026-02-07", "daily_count": 5},
                    {"claim_date": "2026-02-08", "daily_count": 7},
                    {"claim_date": "2026-02-09", "daily_count": 8},
                    {"claim_date": "2026-02-10", "daily_count": 6},
                    {"claim_date": "2026-02-11", "daily_count": 9},
                    {"claim_date": "2026-02-12", "daily_count": 4},
                    {"claim_date": "2026-02-13", "daily_count": 3},
                ]
            return []

        mock_db.execute_query = AsyncMock(side_effect=fake_query)

        with patch("app.services.database_service.database_service", mock_db), \
             patch("app.core.groq_state_manager.get_state_groq_manager", return_value=None):
            briefing = await generator.generate_for_state("zamfara")

        assert briefing.state_code == "zamfara"
        assert briefing.state_name == "Zamfara State"
        assert "zamfara" in briefing.narrative.lower() or "Zamfara" in briefing.narrative
        assert briefing.generated_at is not None

    @pytest.mark.asyncio
    async def test_generate_with_db_unavailable(self, generator):
        """Briefing should still generate even without database."""
        mock_db = MagicMock()
        mock_db.pool = None

        with patch("app.services.database_service.database_service", mock_db), \
             patch("app.core.groq_state_manager.get_state_groq_manager", return_value=None):
            briefing = await generator.generate_for_state("zamfara")
            assert briefing.state_code == "zamfara"
            assert briefing.narrative is not None
            assert len(briefing.narrative) > 0

    @pytest.mark.asyncio
    async def test_generate_unknown_state(self, generator):
        with pytest.raises(ValueError, match="Unknown state"):
            await generator.generate_for_state("lagos")


class TestRecommendedActions:
    def test_no_claims_action(self, generator):
        briefing = Briefing(
            state_code="zamfara",
            state_name="Zamfara State",
            generated_at="2026-02-14",
            narrative="",
            yesterday_snapshot={"total_claims_yesterday": 0},
        )
        actions = generator._generate_actions(briefing)
        assert any("verify" in a.lower() or "pipeline" in a.lower() for a in actions)

    def test_anomaly_generates_action(self, generator):
        briefing = Briefing(
            state_code="zamfara",
            state_name="Zamfara State",
            generated_at="2026-02-14",
            narrative="",
            anomalies=[{"description": "claims unusually high (100 vs avg 20)"}],
        )
        actions = generator._generate_actions(briefing)
        assert any("anomaly" in a.lower() for a in actions)

    def test_default_action_when_normal(self, generator):
        briefing = Briefing(
            state_code="zamfara",
            state_name="Zamfara State",
            generated_at="2026-02-14",
            narrative="",
            yesterday_snapshot={"total_claims_yesterday": 50},
        )
        actions = generator._generate_actions(briefing)
        assert len(actions) >= 1
        assert any("no immediate" in a.lower() or "normal" in a.lower() for a in actions)


class TestTemplateNarrative:
    def test_basic_template(self, generator):
        briefing = Briefing(
            state_code="zamfara",
            state_name="Zamfara State",
            generated_at="2026-02-14T08:00:00+00:00",
            narrative="",
            yesterday_snapshot={"total_claims_yesterday": 42},
            trends=[{"column": "daily_count", "direction": "increasing"}],
            anomalies=[{"description": "value 100 is unusually high"}],
            recommended_actions=["Investigate anomaly"],
        )
        narrative = generator._template_narrative(briefing, "Zamfara State")
        assert "Zamfara State" in narrative
        assert "42" in narrative
        assert "increasing" in narrative
        assert "anomal" in narrative.lower()


class TestBriefingScheduler:
    def test_scheduler_creation(self, state_config_setup):
        scheduler = BriefingScheduler()
        assert scheduler.last_run is None

    @pytest.mark.asyncio
    async def test_schedule_and_start(self, state_config_setup):
        """Scheduler requires an event loop (async test provides one)."""
        scheduler = BriefingScheduler()
        scheduler.schedule_for_all_states(hour=8, minute=0)
        scheduler.start()
        assert scheduler.is_running is True
        scheduler.shutdown()

    def test_schedule_uses_wat_timezone(self, state_config_setup):
        """Scheduler must use Africa/Lagos (WAT) timezone."""
        scheduler = BriefingScheduler()
        scheduler.schedule_for_all_states(hour=8, minute=0)

        job = scheduler.scheduler.get_job("morning_briefing")
        assert job is not None
        trigger = job.trigger
        assert "Lagos" in str(trigger.timezone) or "WAT" in str(trigger.timezone)

    @pytest.mark.asyncio
    async def test_trigger_now(self, state_config_setup):
        """Manual trigger should generate a briefing."""
        scheduler = BriefingScheduler()

        mock_db = MagicMock()
        mock_db.pool = None
        with patch("app.services.database_service.database_service", mock_db), \
             patch("app.core.groq_state_manager.get_state_groq_manager", return_value=None):
            briefing = await scheduler.trigger_now("zamfara")
            assert briefing.state_code == "zamfara"
            assert len(briefing.narrative) > 0


class TestImportability:
    def test_import_generator(self):
        from app.core.briefing import MorningBriefingGenerator
        gen = MorningBriefingGenerator()
        assert gen is not None

    def test_import_scheduler(self):
        from app.core.briefing import BriefingScheduler
        sched = BriefingScheduler()
        assert sched is not None
