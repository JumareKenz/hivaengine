"""WhatsApp channel configuration management per state."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import write_audit_log
from app.models.super_admin import SuperAdmin
from app.models.state_deployment import StateDeployment
from app.schemas.channels import WhatsAppChannelConfig, WhatsAppChannelUpdate, WhatsAppTestRequest

router = APIRouter(prefix="/channels", tags=["channels"])


def _state_to_channel(state: StateDeployment) -> WhatsAppChannelConfig:
    return WhatsAppChannelConfig(
        state_code=state.state_code,
        state_name=state.state_name,
        whatsapp_number=state.whatsapp_number,
        whatsapp_phone_number_id=state.whatsapp_phone_number_id,
        feature_whatsapp=state.feature_whatsapp,
        is_active=state.is_active,
    )


@router.get("/whatsapp", response_model=list[WhatsAppChannelConfig])
async def list_whatsapp_channels(
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(StateDeployment).order_by(StateDeployment.state_name)
    )
    states = result.scalars().all()
    return [_state_to_channel(s) for s in states]


@router.get("/whatsapp/{state_code}", response_model=WhatsAppChannelConfig)
async def get_whatsapp_channel(
    state_code: str,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    state = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == state_code.upper())
    )).scalar_one_or_none()
    if not state:
        raise HTTPException(status_code=404, detail="State deployment not found")
    return _state_to_channel(state)


@router.put("/whatsapp/{state_code}", response_model=WhatsAppChannelConfig)
async def update_whatsapp_channel(
    state_code: str,
    body: WhatsAppChannelUpdate,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    state = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == state_code.upper())
    )).scalar_one_or_none()
    if not state:
        raise HTTPException(status_code=404, detail="State deployment not found")

    updates = body.model_dump(exclude_none=True)
    for k, v in updates.items():
        setattr(state, k, v)
    await db.commit()
    await db.refresh(state)
    await write_audit_log(
        db, "UPDATE_WHATSAPP_CHANNEL", "channel", "PUT",
        f"/api/v1/admin/channels/whatsapp/{state_code}",
        resource_id=state_code, new_value=updates,
    )
    return _state_to_channel(state)


@router.post("/whatsapp/{state_code}/test")
async def test_whatsapp_channel(
    state_code: str,
    body: WhatsAppTestRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    state = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == state_code.upper())
    )).scalar_one_or_none()
    if not state:
        raise HTTPException(status_code=404, detail="State deployment not found")
    if not state.whatsapp_phone_number_id:
        raise HTTPException(status_code=400, detail="WhatsApp phone number ID not configured")
    if not state.feature_whatsapp:
        raise HTTPException(status_code=400, detail="WhatsApp feature not enabled for this state")
    # The access token is envelope-encrypted and only decryptable by chatbot_platform (Port 8400).
    # Direct test messages must be sent via the chatbot_platform admin interface or the
    # WhatsApp Business Cloud API directly with the token retrieved from Port 8400.
    raise HTTPException(
        status_code=501,
        detail=(
            "Test message send is not available from the super admin API. "
            "Use the chatbot_platform admin interface (Port 8400) to send test messages, "
            "or call the WhatsApp Business Cloud API directly using the access token "
            f"for phone_number_id={state.whatsapp_phone_number_id}."
        ),
    )
