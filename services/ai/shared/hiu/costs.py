"""HIU cost table — the real HIVA Intelligence Unit pricing sheet, mapped onto today's actual
API-key scopes (chatbot_platform: "chatbots"/"documents"/"vetting"; admin_chat: "hivalink"/
"dhis2"). The 13 "Intelligence" capability categories below predate this codebase's current
product names — HivaLink, Hivadox, HivaTrace, DHIS2 Intelligence — but the per-action pricing
itself is the real, current pricing model, not a placeholder.

HIU_ACTIONS is the full reference, faithfully transcribed, action by action — kept in full even
though only one representative action per scope is wired into cost_for() today, so real,
non-placeholder numbers already exist for whenever metering is made action-aware (see the
mapping notes below for exactly which action each scope currently stands in for).

Two real gaps this mapping exercise surfaced, not fixed here (pricing/architecture decisions,
not something to silently correct while updating a cost table):

1. "chatbots" (Hiva Assistant management: create/list/get/update/delete/activate/pause/archive)
   is pure CRUD — none of it is itself an AI-consumption action, so it doesn't map onto any of
   the 13 Intelligence categories below. Priced at the cheapest tracked action (1 HIU) as a
   placeholder for "this scope exists and is metered," not because it corresponds to real
   compute cost.
2. The action that actually costs real inference — a user or partner *chatting* with a Hiva
   Assistant — runs through chatbot_platform's public, unauthenticated chat route (`/api/v1/
   chat`, `/chat/{slug}/query` — this service's "no auth, identified by chatbot slug" tier), not
   through any of the five API-key-scoped routers this ledger currently meters. That route
   consumes zero HIU today. Metering it needs a different mechanism than the scope-check gate
   this ledger hooks into (there is no API key on that path to hang a debit off), which is a
   real design question, not something folded into this pass.
"""

HIU_ACTIONS: dict[str, dict[str, int]] = {
    "enterprise_intelligence": {
        "ask_simple_question": 1,
        "query_database": 2,
        "compare_datasets": 3,
        "generate_dashboard": 5,
        "generate_professional_report": 10,
        "generate_executive_briefing": 15,
    },
    "analytics_intelligence": {
        "kpi_analysis": 3,
        "trend_analysis": 4,
        "cross_program_analysis": 6,
        "root_cause_analysis": 8,
        "advanced_analytics": 10,
    },
    "document_intelligence": {
        "ocr_document": 2,
        "search_pdf": 2,
        "summarize_document": 4,
        "compare_documents": 6,
        "extract_structured_data": 8,
        "review_large_policy_manual": 12,
    },
    "clinical_intelligence": {
        "guideline_lookup": 3,
        "drug_interaction": 5,
        "clinical_recommendation": 6,
        "standing_orders_reasoning": 8,
        "differential_diagnosis_support": 10,
    },
    "fraud_intelligence": {
        "single_claim_verification": 2,
        "fraud_score": 3,
        "duplicate_detection": 3,
        "invoice_validation": 4,
        "full_fraud_investigation": 10,
    },
    "forecasting_intelligence": {
        "medicine_forecast": 8,
        "workforce_forecast": 10,
        "budget_forecast": 10,
        "disease_forecast": 12,
        "multi_variable_forecasting": 20,
    },
    "decision_intelligence": {
        "risk_prioritization": 8,
        "intervention_recommendation": 10,
        "budget_optimization": 15,
        "resource_allocation": 15,
        "executive_decision_briefing": 20,
    },
    "data_quality_intelligence": {
        "dataset_validation": 4,
        "duplicate_detection": 5,
        "missing_data_analysis": 6,
        "outlier_detection": 8,
        "full_data_quality_audit": 15,
    },
    "monitoring_alert_intelligence": {
        # Charged per monitored system, not per alert.
        "monitor_system_per_day": 2,
        "monitor_system_per_month": 50,
        "ai_anomaly_detection": 3,
        "intelligent_alert_generation": 2,
    },
    "knowledge_intelligence": {
        "upload_and_index_document": 5,
        "build_knowledge_base": 20,
        "knowledge_graph_generation": 40,
        "incremental_update": 10,
        "org_wide_knowledge_compilation": 100,
    },
    "simulation_intelligence": {
        "simple_simulation": 10,
        "budget_simulation": 15,
        "disease_spread_simulation": 20,
        "supply_chain_simulation": 25,
        "multi_scenario_simulation": 40,
    },
    "compliance_intelligence": {
        "guideline_compliance_check": 5,
        "donor_compliance_review": 8,
        "procurement_compliance": 10,
        "full_compliance_audit": 20,
    },
    "offline_ai_runtime": {
        # MediChat's offline model compilation — the most expensive category (millions of
        # inference operations at compile time). Kept for completeness: MediChat is confirmed
        # NOT architecturally separate today (it's a chatbot_platform tenant, same backend as
        # everything else — per the earlier platform audit) and no offline-compilation code
        # exists anywhere in this codebase yet. Nothing currently debits from this category.
        "compile_20_page_guideline": 50,
        "compile_100_page_guideline": 200,
        "compile_250_page_manual": 500,
        "compile_national_clinical_guideline": 800,
        "compile_national_knowledge_base": 1500,
        "incremental_update": 25,
    },
}

HIU_PLANS: dict[str, dict[str, object]] = {
    "free": {"price_usd": 0, "included_hius": 100},
    "starter": {"price_usd": 25, "included_hius": 300},
    "growth": {"price_usd": 99, "included_hius": 1500},
    "business": {"price_usd": 299, "included_hius": 6000},
    "enterprise": {"price_usd": None, "included_hius": None},  # negotiated
}

HIU_PACKS: list[dict[str, object]] = [
    {"hius": 100, "price_usd": 10, "price_per_hiu": 0.100},
    {"hius": 250, "price_usd": 22, "price_per_hiu": 0.088},
    {"hius": 500, "price_usd": 40, "price_per_hiu": 0.080},
    {"hius": 1000, "price_usd": 70, "price_per_hiu": 0.070},
    {"hius": 2500, "price_usd": 165, "price_per_hiu": 0.066},
    {"hius": 5000, "price_usd": 300, "price_per_hiu": 0.060},
    {"hius": 10000, "price_usd": 550, "price_per_hiu": 0.055},
    {"hius": 25000, "price_usd": 1250, "price_per_hiu": 0.050},
    {"hius": 50000, "price_usd": None, "price_per_hiu": None},  # negotiated enterprise
]


def cost_for_action(category: str, action: str) -> int:
    """The granular lookup — not wired into any route yet, but real numbers, ready for when
    metering is made action-aware (each scope's routes would need to say which action they are,
    not just which scope)."""
    return HIU_ACTIONS[category][action]


# ── Mapping: today's actual API-key scopes -> one representative action each ─────────────────
#
# hivalink  (admin_chat agency/chat.py + agency/insights.py + v2/platform query/schema/
#            connections — HivaLink's org-DB connect-and-chat surface): the core action is a
#            natural-language question against an org's own database — Enterprise
#            Intelligence's "query_database".
# dhis2     (admin_chat portal/dhis2.py, nlq.py, chat.py, chat_sessions.py, connections.py,
#            report_builder.py — DHIS2 Intelligence): the core action is asking about health-
#            indicator trends across wards/LGAs/programs — Analytics Intelligence's
#            "trend_analysis". (report_builder.py's actual report generation is closer to
#            Enterprise Intelligence's "generate_professional_report"=10 — worth splitting out
#            if/when this becomes action-aware.)
# documents (chatbot_platform documents.py — Hivadox): the core action is processing an
#            uploaded file (OCR fallback, chunk, embed) — Document Intelligence's
#            "extract_structured_data", the closest match to that whole pipeline (plain
#            "ocr_document"=2 undersells the chunk+embed work that follows OCR).
# vetting   (chatbot_platform vetting.py — HivaTrace): four deterministic checks plus
#            historical drug-stats/provider-risk scoring plus an optional LLM recommendation —
#            Fraud Intelligence's "full_fraud_investigation", not the lighter single-metric
#            checks, since it already does the multi-signal, historical-pattern work that tier
#            describes.
# chatbots  (chatbot_platform chatbots.py — Hiva Assistant lifecycle CRUD): administrative, not
#            an Intelligence action at all — see this module's docstring. Priced at the floor.
HIU_COSTS: dict[str, int] = {
    "hivalink": HIU_ACTIONS["enterprise_intelligence"]["query_database"],
    "dhis2": HIU_ACTIONS["analytics_intelligence"]["trend_analysis"],
    "documents": HIU_ACTIONS["document_intelligence"]["extract_structured_data"],
    "vetting": HIU_ACTIONS["fraud_intelligence"]["full_fraud_investigation"],
    "chatbots": HIU_ACTIONS["enterprise_intelligence"]["ask_simple_question"],
}

DEFAULT_COST = 1
"""Applied to any scope not listed above, so a new product surface added later still gets
metered (at the conservative floor) instead of silently metering nothing until someone
remembers to add it here."""


def cost_for(scope: str) -> int:
    return HIU_COSTS.get(scope, DEFAULT_COST)
