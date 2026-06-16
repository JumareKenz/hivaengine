"""State deployment management."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import write_audit_log
from app.models.super_admin import SuperAdmin
from app.models.state_deployment import StateDeployment
from app.schemas.common import PaginatedResponse
from app.schemas.states import (
    FeatureToggleRequest,
    StateDeploymentCreate,
    StateDeploymentResponse,
    StateDeploymentUpdate,
)

router = APIRouter(prefix="/states", tags=["states"])

VALID_FEATURES = {
    "voice": "feature_voice",
    "triage": "feature_triage",
    "nl_to_sql": "feature_nl_to_sql",
    "whatsapp": "feature_whatsapp",
    "clinical_pph": "feature_clinical_pph",
}


@router.get("", response_model=PaginatedResponse[StateDeploymentResponse])
async def list_states(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    is_active: bool | None = Query(None),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import func
    q = select(StateDeployment)
    cq = select(func.count(StateDeployment.id))
    if is_active is not None:
        q = q.where(StateDeployment.is_active == is_active)
        cq = cq.where(StateDeployment.is_active == is_active)

    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(StateDeployment.state_name)
        .offset((page - 1) * page_size).limit(page_size)
    )
    items = result.scalars().all()
    pages = (total + page_size - 1) // page_size
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.post("", response_model=StateDeploymentResponse, status_code=201)
async def create_state(
    body: StateDeploymentCreate,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    existing = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == body.state_code.upper())
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="State code already registered")

    state = StateDeployment(
        state_code=body.state_code.upper(),
        state_name=body.state_name,
        whatsapp_number=body.whatsapp_number,
        whatsapp_phone_number_id=body.whatsapp_phone_number_id,
        feature_voice=body.feature_voice,
        feature_triage=body.feature_triage,
        feature_nl_to_sql=body.feature_nl_to_sql,
        feature_whatsapp=body.feature_whatsapp,
        feature_clinical_pph=body.feature_clinical_pph,
        enabled_languages=body.enabled_languages,
        extra_config=body.extra_config,
    )
    db.add(state)
    await db.commit()
    await db.refresh(state)
    await write_audit_log(
        db, "CREATE_STATE_DEPLOYMENT", "state_deployment", "POST", "/api/v1/admin/states",
        resource_id=body.state_code, new_value=body.model_dump(),
    )
    return StateDeploymentResponse.model_validate(state)


@router.get("/{state_code}", response_model=StateDeploymentResponse)
async def get_state(
    state_code: str,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    state = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == state_code.upper())
    )).scalar_one_or_none()
    if not state:
        raise HTTPException(status_code=404, detail="State deployment not found")
    return StateDeploymentResponse.model_validate(state)


@router.patch("/{state_code}", response_model=StateDeploymentResponse)
async def update_state(
    state_code: str,
    body: StateDeploymentUpdate,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    state = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == state_code.upper())
    )).scalar_one_or_none()
    if not state:
        raise HTTPException(status_code=404, detail="State deployment not found")

    old_value = StateDeploymentResponse.model_validate(state).model_dump()
    updates = body.model_dump(exclude_none=True)
    for k, v in updates.items():
        setattr(state, k, v)
    await db.commit()
    await db.refresh(state)
    await write_audit_log(
        db, "UPDATE_STATE_DEPLOYMENT", "state_deployment", "PATCH",
        f"/api/v1/admin/states/{state_code}",
        resource_id=state_code, old_value=old_value, new_value=updates,
    )
    return StateDeploymentResponse.model_validate(state)


@router.post("/{state_code}/features/{feature}", response_model=StateDeploymentResponse)
async def toggle_feature(
    state_code: str,
    feature: str,
    body: FeatureToggleRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    if feature not in VALID_FEATURES:
        raise HTTPException(status_code=400, detail=f"Unknown feature: {feature}. "
                            f"Valid: {list(VALID_FEATURES.keys())}")
    state = (await db.execute(
        select(StateDeployment).where(StateDeployment.state_code == state_code.upper())
    )).scalar_one_or_none()
    if not state:
        raise HTTPException(status_code=404, detail="State deployment not found")

    col = VALID_FEATURES[feature]
    setattr(state, col, body.enabled)
    await db.commit()
    await db.refresh(state)
    await write_audit_log(
        db, f"TOGGLE_FEATURE_{feature.upper()}", "state_deployment", "POST",
        f"/api/v1/admin/states/{state_code}/features/{feature}",
        resource_id=state_code,
        new_value={"feature": feature, "enabled": body.enabled},
    )
    return StateDeploymentResponse.model_validate(state)
