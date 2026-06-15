"""
app/api/routes.py — All API endpoints
"""
import re, uuid, logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import create_token, generate_api_key, get_current_tenant, hash_password, verify_password
from app.models.models import Call
from app.repositories.repos import AgentRepository, AppointmentRepository, CallRepository, KnowledgeRepository, PhoneNumberRepository, UsageRepository
from app.repositories.tenant_repo import TenantRepository
from app.schemas.schemas import *
from app.providers.llm.factory import LLM_PROVIDER_OPTIONS
from app.providers.tts.providers import TTS_PROVIDER_OPTIONS
from app.providers.telephony.providers import TELEPHONY_OPTIONS, get_telephony_provider

logger = logging.getLogger(__name__)
router = APIRouter()


# ════════════════════════════════════════════════════════════
# SYSTEM
# ════════════════════════════════════════════════════════════

@router.get("/health", tags=["System"])
async def health():
    return {"status": "ok", "service": "VoicePlatform"}


@router.get("/providers", response_model=ProvidersInfo, tags=["System"])
async def list_providers():
    """List all supported AI/telephony providers."""
    return ProvidersInfo(
        llm=LLM_PROVIDER_OPTIONS,
        tts=TTS_PROVIDER_OPTIONS,
        telephony=TELEPHONY_OPTIONS,
        stt={"whisper": {"name": "Faster-Whisper", "languages": "99+", "cost": "free"}},
    )


# ════════════════════════════════════════════════════════════
# AUTH
# ════════════════════════════════════════════════════════════

@router.post("/auth/signup", response_model=TokenResponse, tags=["Auth"])
async def signup(body: SignupRequest, db: AsyncSession = Depends(get_db)):
    repo = TenantRepository(db)
    if await repo.get_by_email(body.email):
        raise HTTPException(409, "Email already registered")

    base = re.sub(r'[^a-z0-9]', '-', body.name.lower())[:30]
    slug, i = base, 1
    while await repo.get_by_slug(slug):
        slug = f"{base}-{i}"; i += 1

    tenant = await repo.create(
        name=body.name, slug=slug, email=body.email,
        password_hash=hash_password(body.password), website=body.website,
    )
    token = create_token({"tenant_id": tenant.id, "role": "owner", "plan": tenant.plan})
    return TokenResponse(access_token=token, tenant_id=tenant.id, plan=tenant.plan)


@router.post("/auth/login", response_model=TokenResponse, tags=["Auth"])
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)):
    repo = TenantRepository(db)
    tenant = await repo.get_by_email(body.email)
    if not tenant or not verify_password(body.password, tenant.password_hash):
        raise HTTPException(401, "Invalid credentials")
    if tenant.status == "suspended":
        raise HTTPException(402, "Account suspended")
    token = create_token({"tenant_id": tenant.id, "role": "owner", "plan": tenant.plan})
    return TokenResponse(access_token=token, tenant_id=tenant.id, plan=tenant.plan)


# ════════════════════════════════════════════════════════════
# TENANT
# ════════════════════════════════════════════════════════════

@router.get("/tenants/me", response_model=TenantOut, tags=["Tenant"])
async def get_me(ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    t = await TenantRepository(db).get(ctx["tenant_id"])
    if not t: raise HTTPException(404, "Not found")
    return t

@router.patch("/tenants/me", response_model=TenantOut, tags=["Tenant"])
async def update_me(body: TenantUpdate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    return await TenantRepository(db).update(ctx["tenant_id"], **data)

@router.put("/tenants/me/providers", response_model=TenantOut, tags=["Tenant"])
async def update_provider_settings(body: ProviderSettingsUpdate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    """Configure which AI/telephony providers this tenant uses."""
    repo = TenantRepository(db)
    tenant = await repo.get(ctx["tenant_id"])
    current = dict(tenant.provider_settings or {})
    current.update({k: v for k, v in body.model_dump().items() if v is not None})
    return await repo.update(ctx["tenant_id"], provider_settings=current)

@router.get("/tenants/me/usage", tags=["Tenant"])
async def get_usage(ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    t = await TenantRepository(db).get(ctx["tenant_id"])
    remaining = max(0, (t.minutes_included or 0) - (t.minutes_used or 0))
    return {
        "plan": t.plan, "minutes_included": t.minutes_included,
        "minutes_used": round(t.minutes_used or 0, 2),
        "minutes_remaining": round(remaining, 2),
        "pct_used": round((t.minutes_used or 0) / max(1, t.minutes_included) * 100, 1),
    }


# ════════════════════════════════════════════════════════════
# API KEYS
# ════════════════════════════════════════════════════════════

@router.post("/api-keys", response_model=APIKeyCreated, status_code=201, tags=["API Keys"])
async def create_api_key(body: APIKeyCreate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    full, hashed, prefix = generate_api_key()
    expires = None
    if body.expires_days:
        expires = datetime.now(timezone.utc) + timedelta(days=body.expires_days)
    k = await TenantRepository(db).create_api_key(ctx["tenant_id"], body.name, hashed, prefix, expires)
    return APIKeyCreated(id=k.id, name=k.name, key_prefix=k.key_prefix, status=k.status,
                        last_used_at=k.last_used_at, created_at=k.created_at, key=full)

@router.get("/api-keys", response_model=list[APIKeyOut], tags=["API Keys"])
async def list_api_keys(ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await TenantRepository(db).list_api_keys(ctx["tenant_id"])

@router.delete("/api-keys/{key_id}", response_model=MessageResponse, tags=["API Keys"])
async def delete_api_key(key_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    await TenantRepository(db).revoke_api_key(key_id, ctx["tenant_id"])
    return MessageResponse(message="API key revoked")


# ════════════════════════════════════════════════════════════
# AGENTS
# ════════════════════════════════════════════════════════════

@router.post("/agents", response_model=AgentOut, status_code=201, tags=["Agents"])
async def create_agent(body: AgentCreate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    repo = AgentRepository(db)
    tenant = await TenantRepository(db).get(ctx["tenant_id"])
    if await repo.count_active(ctx["tenant_id"]) >= tenant.max_agents:
        raise HTTPException(402, f"Agent limit ({tenant.max_agents}) reached. Upgrade plan.")
    return await repo.create(ctx["tenant_id"], **body.model_dump())

@router.get("/agents", response_model=list[AgentOut], tags=["Agents"])
async def list_agents(ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await AgentRepository(db).list(ctx["tenant_id"])

@router.get("/agents/{agent_id}", response_model=AgentOut, tags=["Agents"])
async def get_agent(agent_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    a = await AgentRepository(db).get(agent_id, ctx["tenant_id"])
    if not a: raise HTTPException(404, "Agent not found")
    return a

@router.patch("/agents/{agent_id}", response_model=AgentOut, tags=["Agents"])
async def update_agent(agent_id: str, body: AgentUpdate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    repo = AgentRepository(db)
    if not await repo.get(agent_id, ctx["tenant_id"]): raise HTTPException(404, "Agent not found")
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    return await repo.update(agent_id, ctx["tenant_id"], **data)

@router.delete("/agents/{agent_id}", response_model=MessageResponse, tags=["Agents"])
async def delete_agent(agent_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    await AgentRepository(db).delete(agent_id, ctx["tenant_id"])
    return MessageResponse(message="Agent deleted")

@router.post("/agents/{agent_id}/test", tags=["Agents"])
async def test_agent(agent_id: str, body: dict, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    """Test an agent with a text message — no phone call needed."""
    from app.services.agent_engine import AgentSession, build_agent_config
    agent = await AgentRepository(db).get(agent_id, ctx["tenant_id"])
    if not agent: raise HTTPException(404, "Agent not found")
    tenant = await TenantRepository(db).get(ctx["tenant_id"])

    config = await build_agent_config(call_id=f"test_{uuid.uuid4()}", agent=agent, tenant=tenant)
    session = AgentSession(config)

    user_input = body.get("message", "Hello")
    response = await session.process_text(user_input)
    return {
        "input": user_input,
        "response": response,
        "llm_provider": config.llm_provider,
        "tts_provider": config.tts_provider,
        "language": session.language,
    }


# ════════════════════════════════════════════════════════════
# KNOWLEDGE BASE
# ════════════════════════════════════════════════════════════

async def _run_indexing(source_id: str, tenant_id: str, agent_id: Optional[str], chunks_fn, rag_fn):
    """Background task: index chunks into Qdrant."""
    from app.core.database import AsyncSessionLocal
    from app.services.rag_service import get_rag
    async with AsyncSessionLocal() as db:
        repo = KnowledgeRepository(db)
        await repo.update(source_id, status="processing")
        await db.commit()
        try:
            chunks = await chunks_fn()
            count = await get_rag().index(tenant_id, agent_id, source_id, chunks)
            await repo.update(source_id, status="ready", chunk_count=count)
            await db.commit()
            logger.info(f"Indexed {count} chunks for source {source_id}")
        except Exception as e:
            logger.error(f"Indexing failed: {e}")
            await repo.update(source_id, status="failed", error_msg=str(e))
            await db.commit()


@router.post("/knowledge/website", response_model=KnowledgeSourceOut, status_code=202, tags=["Knowledge"])
async def index_website(body: KnowledgeURLRequest, bg: BackgroundTasks, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    source = await KnowledgeRepository(db).create(
        tenant_id=ctx["tenant_id"], agent_id=body.agent_id,
        name=body.name or body.url, source_type="url", source_url=body.url, status="pending",
    )
    from app.services.crawler_service import CrawlerService
    crawler = CrawlerService()
    async def _crawl():
        pages = await crawler.crawl(body.url)
        return crawler.pages_to_chunks(pages)
    bg.add_task(_run_indexing, source.id, ctx["tenant_id"], body.agent_id, _crawl, None)
    return source


@router.post("/knowledge/document", response_model=KnowledgeSourceOut, status_code=202, tags=["Knowledge"])
async def upload_document(bg: BackgroundTasks, agent_id: Optional[str] = None, file: UploadFile = File(...), ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    import os, aiofiles
    if not file.filename.endswith(('.pdf', '.txt', '.md')):
        raise HTTPException(400, "Only PDF, TXT, MD supported")
    os.makedirs("storage/uploads", exist_ok=True)
    path = f"storage/uploads/{ctx['tenant_id']}_{uuid.uuid4()}_{file.filename}"
    async with aiofiles.open(path, "wb") as f:
        await f.write(await file.read())

    source = await KnowledgeRepository(db).create(
        tenant_id=ctx["tenant_id"], agent_id=agent_id,
        name=file.filename, source_type="pdf" if file.filename.endswith('.pdf') else "text",
        file_path=path, status="pending",
    )
    from app.services.crawler_service import CrawlerService
    crawler = CrawlerService()
    fname = file.filename

    async def _process():
        if fname.endswith('.pdf'): return await crawler.process_pdf(path)
        async with aiofiles.open(path) as f2: text = await f2.read()
        return crawler.process_text(text, name=fname)
    bg.add_task(_run_indexing, source.id, ctx["tenant_id"], agent_id, _process, None)
    return source


@router.post("/knowledge/text", response_model=KnowledgeSourceOut, status_code=202, tags=["Knowledge"])
async def add_text(body: KnowledgeTextRequest, bg: BackgroundTasks, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    source = await KnowledgeRepository(db).create(
        tenant_id=ctx["tenant_id"], agent_id=body.agent_id,
        name=body.name, source_type="text", status="pending",
    )
    content = body.content; name = body.name
    from app.services.crawler_service import CrawlerService
    crawler = CrawlerService()
    async def _process(): return crawler.process_text(content, name=name)
    bg.add_task(_run_indexing, source.id, ctx["tenant_id"], body.agent_id, _process, None)
    return source


@router.get("/knowledge", response_model=list[KnowledgeSourceOut], tags=["Knowledge"])
async def list_knowledge(agent_id: Optional[str] = None, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await KnowledgeRepository(db).list(ctx["tenant_id"], agent_id)


@router.post("/knowledge/query", tags=["Knowledge"])
async def query_knowledge(body: KnowledgeQueryRequest, ctx: dict = Depends(get_current_tenant)):
    import time
    from app.services.rag_service import get_rag
    t = time.time()
    chunks = await get_rag().search(body.query, ctx["tenant_id"], body.agent_id, body.top_k)
    return {"query": body.query, "chunks": chunks, "latency_ms": (time.time()-t)*1000}


@router.delete("/knowledge/{source_id}", response_model=MessageResponse, tags=["Knowledge"])
async def delete_knowledge(source_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    from app.services.rag_service import get_rag
    await get_rag().delete_source(source_id, ctx["tenant_id"])
    await KnowledgeRepository(db).delete(source_id, ctx["tenant_id"])
    return MessageResponse(message="Knowledge source deleted")


# ════════════════════════════════════════════════════════════
# CALLS
# ════════════════════════════════════════════════════════════

@router.post("/calls/outbound", tags=["Calls"])
async def outbound_call(body: OutboundCallRequest, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    from app.core.config import settings
    tenant = await TenantRepository(db).get(ctx["tenant_id"])
    if (tenant.minutes_used or 0) >= (tenant.minutes_included or 0):
        raise HTTPException(402, "Minute quota exhausted. Upgrade plan.")

    agent = await AgentRepository(db).get(body.agent_id, ctx["tenant_id"])
    if not agent: raise HTTPException(404, "Agent not found")

    call_id = str(uuid.uuid4())
    call = await CallRepository(db).create(
        tenant_id=ctx["tenant_id"], id=call_id, agent_id=body.agent_id,
        direction="outbound", called_number=body.to_number,
        caller_number=body.from_number or tenant.provider_settings.get("telephony_phone_number", settings.TWILIO_PHONE_NUMBER),
        status="initiated", room_id=f"call_{call_id}", metadata=body.custom_data,
    )

    # Get telephony provider for this tenant
    ps = tenant.provider_settings or {}
    tel = get_telephony_provider(
        provider_name=ps.get("telephony_provider"),
        account_sid=ps.get("telephony_account_sid"),
        auth_token=ps.get("telephony_auth_token"),
        phone_number=ps.get("telephony_phone_number"),
    )
    webhook = f"{settings.BACKEND_URL}/api/v1/webhooks/telephony/answer/{call_id}"
    result = await tel.make_call(to=body.to_number, from_=body.from_number, webhook_url=webhook)

    await CallRepository(db).update(call_id, status="ringing", provider=tel.provider_name,
                                    provider_call_sid=result.call_sid, started_at=datetime.now(timezone.utc))
    return {"call_id": call_id, "status": "ringing", "provider": tel.provider_name}


@router.get("/calls", tags=["Calls"])
async def list_calls(agent_id: Optional[str] = None, limit: int = Query(50, le=200), offset: int = 0, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    calls, total = await CallRepository(db).list(ctx["tenant_id"], agent_id, limit, offset)
    return {"items": [CallOut.model_validate(c) for c in calls], "total": total, "limit": limit, "offset": offset}


@router.get("/calls/{call_id}", response_model=CallOut, tags=["Calls"])
async def get_call(call_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    c = await CallRepository(db).get(call_id, ctx["tenant_id"])
    if not c: raise HTTPException(404, "Call not found")
    return c


@router.delete("/calls/{call_id}", response_model=MessageResponse, tags=["Calls"])
async def end_call(call_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    call = await CallRepository(db).get(call_id, ctx["tenant_id"])
    if not call: raise HTTPException(404, "Call not found")
    tenant = await TenantRepository(db).get(ctx["tenant_id"])
    ps = tenant.provider_settings or {}
    tel = get_telephony_provider(provider_name=ps.get("telephony_provider"))
    if call.provider_call_sid:
        await tel.end_call(call.provider_call_sid)
    await CallRepository(db).update(call_id, status="completed", ended_at=datetime.now(timezone.utc))
    return MessageResponse(message="Call ended")


# ════════════════════════════════════════════════════════════
# APPOINTMENTS
# ════════════════════════════════════════════════════════════

@router.post("/appointments", response_model=AppointmentOut, status_code=201, tags=["Appointments"])
async def create_appointment(body: AppointmentCreate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await AppointmentRepository(db).create(ctx["tenant_id"], **body.model_dump())

@router.get("/appointments", response_model=list[AppointmentOut], tags=["Appointments"])
async def list_appointments(limit: int = 50, offset: int = 0, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await AppointmentRepository(db).list(ctx["tenant_id"], limit, offset)

@router.get("/appointments/{appt_id}", response_model=AppointmentOut, tags=["Appointments"])
async def get_appointment(appt_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    a = await AppointmentRepository(db).get(appt_id, ctx["tenant_id"])
    if not a: raise HTTPException(404, "Not found")
    return a

@router.patch("/appointments/{appt_id}", response_model=AppointmentOut, tags=["Appointments"])
async def update_appointment(appt_id: str, body: AppointmentUpdate, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    return await AppointmentRepository(db).update(appt_id, ctx["tenant_id"], **data)

@router.post("/appointments/{appt_id}/cancel", response_model=AppointmentOut, tags=["Appointments"])
async def cancel_appointment(appt_id: str, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await AppointmentRepository(db).update(appt_id, ctx["tenant_id"], status="cancelled")


# ════════════════════════════════════════════════════════════
# ANALYTICS
# ════════════════════════════════════════════════════════════

@router.get("/analytics", response_model=AnalyticsOverview, tags=["Analytics"])
async def get_analytics(days: int = Query(30, le=365), ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    data = await CallRepository(db).analytics(ctx["tenant_id"], since)
    tenant = await TenantRepository(db).get(ctx["tenant_id"])
    total = max(data["total"], 1)
    return AnalyticsOverview(
        total_calls=data["total"],
        total_minutes=round(data["secs"] / 60, 2),
        appointments_booked=data["booked"],
        conversion_rate=round(data["booked"] / total * 100, 1),
        avg_duration_sec=round(data["secs"] / total, 1),
        inbound_calls=data["inbound"],
        outbound_calls=data["outbound"],
        positive_sentiment_pct=round(data["positive"] / total * 100, 1),
        minutes_used=round(tenant.minutes_used or 0, 2),
        minutes_included=tenant.minutes_included or 0,
        minutes_remaining=max(0, (tenant.minutes_included or 0) - (tenant.minutes_used or 0)),
    )


# ════════════════════════════════════════════════════════════
# PHONE NUMBERS
# ════════════════════════════════════════════════════════════

@router.get("/numbers/search", tags=["Numbers"])
async def search_numbers(country_code: str = "IN", area_code: Optional[str] = None, ctx: dict = Depends(get_current_tenant)):
    tenant_ps = {}  # would load from DB in real flow
    tel = get_telephony_provider(provider_name=tenant_ps.get("telephony_provider"))
    try:
        numbers = await tel.search_numbers(country_code, area_code)
        return {"numbers": numbers, "provider": tel.provider_name}
    except Exception as e:
        raise HTTPException(503, f"Number search failed: {e}")

@router.post("/numbers/provision", response_model=PhoneNumberOut, tags=["Numbers"])
async def provision_number(body: PhoneNumberProvision, ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    tenant = await TenantRepository(db).get(ctx["tenant_id"])
    if await PhoneNumberRepository(db).count(ctx["tenant_id"]) >= tenant.max_numbers:
        raise HTTPException(402, f"Number limit ({tenant.max_numbers}) reached.")
    ps = tenant.provider_settings or {}
    tel = get_telephony_provider(
        provider_name=body.provider or ps.get("telephony_provider"),
        account_sid=ps.get("telephony_account_sid"),
        auth_token=ps.get("telephony_auth_token"),
    )
    result = await tel.buy_number(body.number)
    return await PhoneNumberRepository(db).create(
        tenant_id=ctx["tenant_id"], number=result.number, provider=result.provider,
        provider_sid=result.provider_sid, agent_id=body.agent_id, monthly_cost=result.monthly_cost,
    )

@router.get("/numbers", response_model=list[PhoneNumberOut], tags=["Numbers"])
async def list_numbers(ctx: dict = Depends(get_current_tenant), db: AsyncSession = Depends(get_db)):
    return await PhoneNumberRepository(db).list(ctx["tenant_id"])


# ════════════════════════════════════════════════════════════
# WEBHOOKS (Telephony providers call these)
# ════════════════════════════════════════════════════════════

@router.post("/webhooks/telephony/answer/{call_id}", tags=["Webhooks"], include_in_schema=False)
async def webhook_answer(call_id: str, db: AsyncSession = Depends(get_db)):
    """Called by Twilio/Exotel/Plivo when a call is answered."""
    from app.core.config import settings
    call = await CallRepository(db).get_by_room(f"call_{call_id}")
    if call:
        await CallRepository(db).update(call.id, status="active", started_at=datetime.now(timezone.utc))

    # Return TwiML/ExoML to connect to LiveKit
    stream_url = f"{settings.LIVEKIT_URL}/twilio/call_{call_id}" if settings.LIVEKIT_URL else ""
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <Stream url="{stream_url}">
            <Parameter name="call_id" value="{call_id}"/>
        </Stream>
    </Connect>
</Response>"""
    return Response(content=xml, media_type="application/xml")


@router.post("/webhooks/telephony/status", tags=["Webhooks"], include_in_schema=False)
async def webhook_status(bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    """Call status updates from telephony provider."""
    return {"received": True}


@router.post("/webhooks/telephony/inbound", tags=["Webhooks"], include_in_schema=False)
async def webhook_inbound(bg: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    """Inbound call from telephony provider — route to correct agent."""
    from app.core.config import settings
    call_id = str(uuid.uuid4())
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say>Please wait while we connect your call.</Say>
    <Connect>
        <Stream url="{settings.BACKEND_URL}/ws/call/{call_id}"/>
    </Connect>
</Response>"""
    return Response(content=xml, media_type="application/xml")
