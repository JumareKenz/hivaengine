"""
End-to-end verification of knowledge.answer against real infrastructure.

Chain: real RS256 JWT → throwaway orchestrator → hiva-knowledge → chatbot_platform's live public
chat route → the real Qdrant-backed retrieval index for the "hiva" chatbot (2 ready documents:
cleaned_claimify_guide.docx, provider_faq_retouched.docx — confirmed via a direct DB read before
this script was written).

Run:
    cd services/ai/orchestrator
    venv/bin/python ../capabilities/hiva_knowledge/scripts/e2e_verify.py \
        --base-url http://127.0.0.1:8790 --org-id <chatbot_platform_org_id> --slug hiva \
        --question "What is Claimify?"
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "orchestrator"))

import app.core.bootstrap  # noqa: F401
import httpx


async def ensure_fixtures(org_id: str, slug: str) -> None:
    from app.core.database import async_session
    from app.repositories.connection_repo import ConnectionRepository
    from app.repositories.tenant_repo import TenantRepository

    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(
            org_id, display_name="Phase2 Knowledge E2E Org"
        )
        connections = ConnectionRepository(session)
        existing = await connections.get_default(tenant.tenant_id, "documents")
        if existing is None:
            await connections.create(
                tenant_id=tenant.tenant_id,
                connector_type="documents",
                display_name="Phase2 knowledge E2E documents connection",
                config={"chatbot_slug": slug},
                secret_encrypted=None,
                is_default=True,
            )
        await session.commit()
    print(f"[fixtures] tenant + documents connection (slug={slug}) ready for org {org_id}")


def mint_token(org_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(
        user_id="e2e-phase2-knowledge", roles=["org_admin"], organization_id=org_id
    )


async def verify(base_url: str, token: str, question: str) -> int:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}

    async with httpx.AsyncClient(base_url=base_url, timeout=90.0, headers=headers) as client:
        resp = await client.get("/api/v2/capabilities")
        resp.raise_for_status()
        catalogue = resp.json()
        if isinstance(catalogue, dict):
            catalogue = catalogue.get("capabilities", [])
        names = {c["name"] for c in catalogue}
        print(f"[catalogue] knowledge.answer present: {'knowledge.answer' in names}")
        if "knowledge.answer" not in names:
            failures.append("knowledge.answer missing from catalogue")

        resp = await client.post(
            "/api/v2/capabilities/knowledge.answer/invoke",
            json={"payload": {"question": question}},
        )
        body = resp.json()
        print(f"[invoke] HTTP {resp.status_code}, success={body.get('success')}, "
              f"{body.get('execution_ms')}ms")
        if resp.status_code != 200 or not body.get("success"):
            failures.append(f"invocation failed: {body}")
            return _report(failures)

        output = body["output"]
        print(f"[answer] {output['answer'][:200]!r}")
        print(f"[grounding] is_grounded={output['is_grounded']} "
              f"confidence={output['confidence_level']}/{output['confidence_score']}")
        print(f"[citations] {len(output['citations'])} citation(s)")
        for c in output["citations"]:
            print(f"  - {c['filename']} chunk={c['chunk_index']} score={c['score']:.3f}")
        print(f"[timing] retrieval={output['retrieval_time_ms']}ms "
              f"generation={output['generation_time_ms']}ms")

        if not output["answer"]:
            failures.append("empty answer for a question the corpus should be able to address")
        if output["confidence_level"] not in {"HIGH", "MEDIUM", "LOW", "NONE"}:
            failures.append(f"unexpected confidence_level {output['confidence_level']!r}")

        # Multi-turn: reuse the conversation_id and confirm the follow-up threads correctly.
        follow_up = await client.post(
            "/api/v2/capabilities/knowledge.answer/invoke",
            json={
                "payload": {
                    "question": "Can you say more about that?",
                    "conversation_id": output["conversation_id"],
                }
            },
        )
        follow_body = follow_up.json()
        print(f"[multi-turn] HTTP {follow_up.status_code}, "
              f"conversation_id matches: {follow_body.get('output', {}).get('conversation_id') == output['conversation_id']}")
        if follow_body.get("output", {}).get("conversation_id") != output["conversation_id"]:
            failures.append("follow-up turn did not preserve conversation_id")

        # Unauthorized role really gets 403.
        viewer_token = _viewer_token(ARGS.org_id)
        resp = await client.post(
            "/api/v2/capabilities/knowledge.answer/invoke",
            json={"payload": {"question": question}},
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        print(f"[authz] org_viewer invoking knowledge.answer → HTTP {resp.status_code}")
        if resp.status_code != 403:
            failures.append(f"org_viewer got {resp.status_code}, expected 403")

    return _report(failures)


def _viewer_token(org_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(
        user_id="e2e-phase2-knowledge-viewer", roles=["org_viewer"], organization_id=org_id
    )


def _report(failures: list[str]) -> int:
    print("\n" + "=" * 60)
    if failures:
        print(f"E2E FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("E2E PASSED — knowledge.answer verified against real infrastructure.")
    return 0


async def main() -> int:
    await ensure_fixtures(ARGS.org_id, ARGS.slug)
    token = mint_token(ARGS.org_id)
    return await verify(ARGS.base_url, token, ARGS.question)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--question", default="What is Claimify?")
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
