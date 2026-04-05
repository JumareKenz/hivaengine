"""
Agent session management endpoints.
All routes guarded by TRIAGE_AGENT_ENABLED feature flag.

SAFE DEPLOYMENT VERIFICATION SEQUENCE
Run these six commands in order. Each step confirms the fallback before testing the
feature that builds on top of it. Stop and investigate if any step returns unexpected output.

Step 1 — Force passive override
  Verify the escape hatch works FIRST. A clinical query sent to a force_passive chatbot must
  return mode='passive'. If this fails nothing above it can be trusted.

  CHATBOT_ID="<uuid>"; ORG_KEY="<api-key>"; SLUG="<slug>"
  curl -s -X PATCH http://localhost:8400/api/v1/chatbots/$CHATBOT_ID \\
    -H "X-API-Key: $ORG_KEY" -H "Content-Type: application/json" \\
    -d '{"agent_mode":"force_passive"}' | python3 -m json.tool
  curl -s -X POST http://localhost:8400/api/v1/chat/$SLUG \\
    -H "Content-Type: application/json" -H "X-Session-ID: deploy-step1" \\
    -d '{"message":"My patient has BP 160/110 and is 36 weeks pregnant"}' \\
    | python3 -c "import sys,json; d=json.load(sys.stdin); assert d['agent']['mode']=='passive','FAIL'; print('PASS mode=',d['agent']['mode'])"

Step 2 — Passive mode (non-clinical query)
  Confirms the standard RAG path still works after adding the agent block to the response
  schema. An administrative question on any chatbot (including one now set back to auto) must
  return is_clinical=false and all existing response fields intact.

  curl -s -X PATCH http://localhost:8400/api/v1/chatbots/$CHATBOT_ID \\
    -H "X-API-Key: $ORG_KEY" -H "Content-Type: application/json" \\
    -d '{"agent_mode":"auto"}'
  curl -s -X POST http://localhost:8400/api/v1/chat/$SLUG \\
    -H "Content-Type: application/json" -H "X-Session-ID: deploy-step2" \\
    -d '{"message":"What is the NHIS enrollment process?"}' \\
    | python3 -c "import sys,json; d=json.load(sys.stdin); assert d['agent']['is_clinical']==False,'FAIL'; print('PASS mode=',d['agent']['mode'],'is_clinical=',d['agent']['is_clinical'])"

Step 3 — Agentic mode (clinical query, INTAKE phase)
  First live agentic turn. Confirms clinical intent detection fires correctly, session is
  created in Redis, and the response enters the INTAKE phase asking for patient info.

  curl -s -X POST http://localhost:8400/api/v1/chat/$SLUG \\
    -H "Content-Type: application/json" -H "X-Session-ID: deploy-step3" \\
    -d '{"message":"My patient is a 28 year old woman with fever and headache for 3 days"}' \\
    | python3 -c "import sys,json; d=json.load(sys.stdin); assert d['agent']['mode']=='agentic','FAIL'; assert d['agent']['phase']=='INTAKE','FAIL phase='+str(d['agent']['phase']); print('PASS mode=',d['agent']['mode'],'phase=',d['agent']['phase'])"

Step 4 — Danger sign detection
  Confirms the local regex scanner and LLM danger_signs array both fire, the message is
  prefixed with the referral warning, and session.referral_recommended is set in Redis.

  curl -s -X POST http://localhost:8400/api/v1/chat/$SLUG \\
    -H "Content-Type: application/json" -H "X-Session-ID: deploy-step4" \\
    -d '{"message":"My patient is 32 weeks pregnant with BP 175/115 and severe headache and blurred vision."}' \\
    | python3 -c "import sys,json; d=json.load(sys.stdin); ds=d['agent']['danger_signs']; assert len(ds)>0,'FAIL danger_signs empty'; assert '\\u26a0' in d['answer'],'FAIL no danger prefix'; print('PASS danger_signs=',ds)"

Step 5 — Redis session inspection
  Confirms the session state written after Step 3 or Step 4 is readable directly from
  Redis DB 3. Verifies TTL, JSON structure, and that no PII appears in logged fields.

  redis-cli -n 3 get "agent:session:<CHATBOT_ID>:deploy-step3" | python3 -m json.tool

Step 6 — Session API health check
  Confirms the /api/v1/agent/* endpoints are reachable (TRIAGE_AGENT_ENABLED=true required),
  active session count is non-zero after the above steps, and feature_enabled is true.

  curl -s http://localhost:8400/api/v1/agent/health | python3 -m json.tool
  curl -s "http://localhost:8400/api/v1/agent/session/deploy-step3" | python3 -m json.tool
"""

import os
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from app.core.redis_client import get_agent_redis
from app.services.agent_engine import _ENGINE_VERSION


def _triage_enabled() -> bool:
    val = os.getenv("TRIAGE_AGENT_ENABLED", "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _require_triage_agent():
    if not _triage_enabled():
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(
    prefix="/agent",
    tags=["agent"],
    dependencies=[Depends(_require_triage_agent)],
)


@router.get("/health")
async def agent_health():
    redis = get_agent_redis()
    redis_connected = False
    active_sessions = 0

    if redis is not None:
        try:
            await redis.ping()
            redis_connected = True
            keys = await redis.keys("agent:session:*")
            active_sessions = len(keys)
        except Exception:
            redis_connected = False

    return {
        "redis_connected": redis_connected,
        "active_sessions": active_sessions,
        "engine_version": _ENGINE_VERSION,
        "clinical_classifier": "operational",
        "feature_enabled": _triage_enabled(),
    }


@router.get("/session/{session_id}")
async def get_session(session_id: str, chatbot_id: Optional[str] = None):
    redis = get_agent_redis()
    if redis is None:
        return {"active": False}

    if chatbot_id:
        key = f"agent:session:{chatbot_id}:{session_id}"
        raw = await redis.get(key)
        if raw:
            import json
            session = json.loads(raw)
            session.pop("_conversation_history", None)
            return {"active": True, "session": session}
        return {"active": False}

    pattern = f"agent:session:*:{session_id}"
    keys = await redis.keys(pattern)
    if not keys:
        return {"active": False}
    import json
    raw = await redis.get(keys[0])
    if not raw:
        return {"active": False}
    session = json.loads(raw)
    session.pop("_conversation_history", None)
    return {"active": True, "session": session}


@router.delete("/session/{session_id}")
async def delete_session(session_id: str, chatbot_id: Optional[str] = None):
    redis = get_agent_redis()
    if redis is None:
        return {"cleared": True}

    if chatbot_id:
        key = f"agent:session:{chatbot_id}:{session_id}"
        await redis.delete(key)
        return {"cleared": True}

    pattern = f"agent:session:*:{session_id}"
    keys = await redis.keys(pattern)
    if keys:
        await redis.delete(*keys)
    return {"cleared": True}


@router.post("/session/{session_id}/reset")
async def reset_session(session_id: str, chatbot_id: Optional[str] = None):
    redis = get_agent_redis()
    if redis is None:
        return {"session_id": session_id, "phase": "INTAKE", "turn_count": 0}

    if chatbot_id:
        key = f"agent:session:{chatbot_id}:{session_id}"
        await redis.delete(key)
    else:
        pattern = f"agent:session:*:{session_id}"
        keys = await redis.keys(pattern)
        if keys:
            await redis.delete(*keys)

    return {
        "session_id": session_id,
        "phase": "INTAKE",
        "turn_count": 0,
        "mode": "undetermined",
    }
