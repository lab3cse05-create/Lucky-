"""
workers/celery_app.py — Celery async workers
Tasks: post-call analysis, campaign dialing, Stripe billing
"""
import asyncio, logging, os
from celery import Celery
from celery.schedules import crontab

logger = logging.getLogger(__name__)

celery_app = Celery(
    "voiceplatform",
    broker=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    backend=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    include=["workers.celery_app"],
)
celery_app.conf.update(
    task_serializer="json", result_serializer="json", accept_content=["json"],
    timezone="UTC", enable_utc=True, task_acks_late=True,
    task_routes={
        "workers.celery_app.analyze_call":              {"queue": "calls"},
        "workers.celery_app.run_campaign":              {"queue": "campaigns"},
        "workers.celery_app.send_usage_to_stripe":      {"queue": "billing"},
        "workers.celery_app.process_scheduled_campaigns": {"queue": "default"},
    },
    beat_schedule={
        "nightly-billing":   {"task": "workers.celery_app.send_usage_to_stripe",          "schedule": crontab(hour=0,  minute=0)},
        "campaign-scheduler":{"task": "workers.celery_app.process_scheduled_campaigns",   "schedule": crontab(minute="*/30")},
    },
)


def run_async(coro):
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed(): raise RuntimeError
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


# ── Post-call analysis ────────────────────────────────────────
@celery_app.task(name="workers.celery_app.analyze_call", bind=True, max_retries=3)
def analyze_call(self, call_id: str, tenant_id: str, agent_id: str):
    async def _run():
        from app.core.database import AsyncSessionLocal
        from app.repositories.repos import CallRepository, AppointmentRepository, UsageRepository
        from app.repositories.tenant_repo import TenantRepository
        from app.providers.llm.factory import get_llm_provider
        from app.providers.llm.base import LLMMessage
        from app.core.config import settings
        import json

        async with AsyncSessionLocal() as db:
            call = await CallRepository(db).get(call_id, tenant_id)
            if not call or not call.transcript: return

            tenant = await TenantRepository(db).get(tenant_id)
            ps = tenant.provider_settings or {}
            llm = get_llm_provider(provider_name=ps.get("llm_provider"), api_key=ps.get("llm_api_key"), model=ps.get("llm_model"))

            transcript_text = "\n".join(f"{t['role'].upper()}: {t['content']}" for t in (call.transcript or []))
            prompt = f"""Analyze this call transcript. Return ONLY valid JSON:
{{"summary":"2-3 sentences","sentiment":"positive|neutral|negative","intent":"caller intent","outcome":"appointment_booked|issue_resolved|lead_qualified|no_interest|callback_requested|transferred|completed","follow_up_needed":true,"key_entities":{{"name":"","email":"","phone":""}}}}
TRANSCRIPT:\n{transcript_text[:3000]}"""

            result = await llm.chat([LLMMessage(role="user", content=prompt)], temperature=0.1, max_tokens=400)
            try:
                analysis = json.loads(result.text.strip().strip("```json").strip("```"))
            except Exception:
                analysis = {"summary": "Call completed", "sentiment": "neutral", "intent": "unknown", "outcome": "completed"}

            duration = call.duration_sec or 0
            minutes = max(1, duration / 60)
            cost = minutes * settings.COST_PER_MINUTE

            await CallRepository(db).update(call_id,
                summary=analysis.get("summary",""),
                sentiment=analysis.get("sentiment","neutral"),
                intent=analysis.get("intent",""),
                outcome=analysis.get("outcome","completed"),
                minutes_billed=round(minutes, 4),
                cost_usd=round(cost, 6),
            )
            await TenantRepository(db).add_minutes(tenant_id, minutes)
            await UsageRepository(db).record(tenant_id, call_id, minutes, cost)

            # Save appointment if booked
            if analysis.get("outcome") == "appointment_booked":
                ent = analysis.get("key_entities", {})
                from datetime import datetime, timezone, timedelta
                await AppointmentRepository(db).create(
                    tenant_id=tenant_id, agent_id=agent_id, call_id=call_id,
                    customer_name=ent.get("name",""), phone=ent.get("phone",""), email=ent.get("email",""),
                    scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
                    status="pending_confirmation",
                    notes=f"Booked via AI call: {analysis.get('summary','')}",
                )
            await db.commit()
            logger.info(f"Call {call_id} analyzed: {analysis.get('outcome')} | {analysis.get('sentiment')}")

    try:
        run_async(_run())
    except Exception as exc:
        raise self.retry(exc=exc, countdown=60)


# ── Campaign runner ───────────────────────────────────────────
@celery_app.task(name="workers.celery_app.run_campaign", bind=True)
def run_campaign(self, campaign_id: str, tenant_id: str):
    async def _run():
        from app.core.database import AsyncSessionLocal
        from sqlalchemy import select, update
        from app.models.models import Campaign, CampaignContact
        from app.repositories.repos import CallRepository
        from app.repositories.tenant_repo import TenantRepository
        from app.providers.telephony.providers import get_telephony_provider
        from app.core.config import settings
        from datetime import datetime, timezone
        import uuid as _uuid

        async with AsyncSessionLocal() as db:
            r = await db.execute(select(Campaign).where(Campaign.id == campaign_id))
            campaign = r.scalar_one_or_none()
            if not campaign or campaign.status != "running": return

            contacts_r = await db.execute(select(CampaignContact).where(
                CampaignContact.campaign_id == campaign_id, CampaignContact.status == "pending"
            ))
            contacts = contacts_r.scalars().all()
            if not contacts:
                await db.execute(update(Campaign).where(Campaign.id == campaign_id).values(status="completed"))
                await db.commit(); return

            tenant = await TenantRepository(db).get(tenant_id)
            ps = tenant.provider_settings or {}
            tel = get_telephony_provider(
                provider_name=ps.get("telephony_provider"),
                account_sid=ps.get("telephony_account_sid"),
                auth_token=ps.get("telephony_auth_token"),
                phone_number=ps.get("telephony_phone_number"),
            )
            from_number = ps.get("telephony_phone_number") or settings.TWILIO_PHONE_NUMBER

            for contact in contacts:
                if (tenant.minutes_used or 0) >= (tenant.minutes_included or 0):
                    logger.warning(f"Campaign {campaign_id}: quota exhausted")
                    break

                call_id = str(_uuid.uuid4())
                webhook = f"{settings.BACKEND_URL}/api/v1/webhooks/telephony/answer/{call_id}"
                try:
                    tel_result = await tel.make_call(to=contact.phone, from_=from_number, webhook_url=webhook)
                    call = await CallRepository(db).create(
                        tenant_id=tenant_id, id=call_id,
                        agent_id=str(campaign.agent_id), direction="outbound",
                        called_number=contact.phone, caller_number=from_number,
                        status="ringing", room_id=f"call_{call_id}",
                        provider=tel.provider_name, provider_call_sid=tel_result.call_sid,
                        metadata={"campaign_id": campaign_id},
                        started_at=datetime.now(timezone.utc),
                    )
                    await db.execute(update(CampaignContact).where(CampaignContact.id == contact.id).values(status="answered", call_id=call.id))
                    await db.execute(update(Campaign).where(Campaign.id == campaign_id).values(calls_made=Campaign.calls_made + 1))
                except Exception as e:
                    logger.error(f"Call to {contact.phone} failed: {e}")
                    await db.execute(update(CampaignContact).where(CampaignContact.id == contact.id).values(status="failed"))
                await db.commit()
                await asyncio.sleep(60 / max(campaign.max_concurrent, 1))

    run_async(_run())


# ── Scheduled campaigns ───────────────────────────────────────
@celery_app.task(name="workers.celery_app.process_scheduled_campaigns")
def process_scheduled_campaigns():
    async def _run():
        from app.core.database import AsyncSessionLocal
        from sqlalchemy import select, update
        from app.models.models import Campaign
        from datetime import datetime, timezone

        async with AsyncSessionLocal() as db:
            r = await db.execute(select(Campaign).where(Campaign.status == "scheduled", Campaign.scheduled_at <= datetime.now(timezone.utc)))
            for campaign in r.scalars().all():
                await db.execute(update(Campaign).where(Campaign.id == campaign.id).values(status="running"))
                await db.commit()
                run_campaign.delay(str(campaign.id), str(campaign.tenant_id))
                logger.info(f"Launched campaign {campaign.id}")

    run_async(_run())


# ── Stripe billing ────────────────────────────────────────────
@celery_app.task(name="workers.celery_app.send_usage_to_stripe")
def send_usage_to_stripe():
    async def _run():
        from app.core.database import AsyncSessionLocal
        from sqlalchemy import select, update
        from app.models.models import UsageRecord, Tenant
        from app.core.config import settings
        from datetime import datetime, timezone, timedelta

        if not settings.STRIPE_SECRET_KEY: return
        import stripe
        stripe.api_key = settings.STRIPE_SECRET_KEY
        since = datetime.now(timezone.utc) - timedelta(hours=24)

        async with AsyncSessionLocal() as db:
            r = await db.execute(select(UsageRecord).where(UsageRecord.billed == False, UsageRecord.created_at >= since))
            records = r.scalars().all()
            by_tenant: dict[str, float] = {}
            ids_by_tenant: dict[str, list] = {}
            for rec in records:
                by_tenant[rec.tenant_id] = by_tenant.get(rec.tenant_id, 0) + rec.minutes_used
                ids_by_tenant.setdefault(rec.tenant_id, []).append(rec.id)

            for tid, minutes in by_tenant.items():
                tr = await db.execute(select(Tenant).where(Tenant.id == tid))
                tenant = tr.scalar_one_or_none()
                if not tenant or not tenant.stripe_subscription_id: continue
                try:
                    stripe.SubscriptionItem.create_usage_record(
                        tenant.stripe_subscription_id,
                        quantity=int(minutes),
                        timestamp=int(datetime.now(timezone.utc).timestamp()),
                        action="increment",
                    )
                    for rid in ids_by_tenant.get(tid, []):
                        await db.execute(update(UsageRecord).where(UsageRecord.id == rid).values(billed=True))
                    logger.info(f"Billed {minutes:.2f} min → tenant {tid}")
                except Exception as e:
                    logger.error(f"Stripe error for {tid}: {e}")
            await db.commit()

    run_async(_run())
