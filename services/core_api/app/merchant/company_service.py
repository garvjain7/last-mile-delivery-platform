"""Merchant contact-profile updates."""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from services.core_api.app.merchant.deps import MerchantContext
from services.core_api.app.merchant.schemas import CompanyContactPatch


async def update_company_contact(db: AsyncSession, ctx: MerchantContext, body: CompanyContactPatch) -> dict:
    for field in body.model_fields_set:
        setattr(ctx.merchant, field, getattr(body, field))
    await db.commit()
    await db.refresh(ctx.merchant)
    return {
        "id": str(ctx.merchant.id), "name": ctx.merchant.name,
        "contact": {"email": str(ctx.merchant.contact_email) if ctx.merchant.contact_email else None,
                    "phone": ctx.merchant.contact_phone},
        "is_active": ctx.merchant.is_active,
    }
