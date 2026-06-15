"""
app/models/models.py — All database models
"""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text, Index
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from app.core.database import Base


def now(): return datetime.now(timezone.utc)
def uid(): return str(uuid.uuid4())


class Tenant(Base):
    __tablename__ = "tenants"

    id            = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at    = Column(DateTime(timezone=True), default=now)
    updated_at    = Column(DateTime(timezone=True), default=now, onupdate=now)
    name          = Column(String(255), nullable=False)
    slug          = Column(String(100), unique=True, nullable=False)
    email         = Column(String(255), nullable=False, unique=True)
    password_hash = Column(String(255), nullable=False)
    website       = Column(String(500))
    logo_url      = Column(String(500))
    plan          = Column(String(50), default="starter")
    status        = Column(String(50), default="active")

    # Billing
    stripe_customer_id     = Column(String(255))
    stripe_subscription_id = Column(String(255))
    minutes_included       = Column(Integer, default=500)
    minutes_used           = Column(Float, default=0.0)
    max_agents             = Column(Integer, default=1)
    max_numbers            = Column(Integer, default=1)

    # Provider settings (per-tenant overrides)
    # These let each tenant use their own API keys / providers
    provider_settings = Column(JSONB, default=dict)
    # Example:
    # {
    #   "llm_provider": "openai",
    #   "llm_api_key": "sk-...",
    #   "llm_model": "gpt-4o",
    #   "tts_provider": "elevenlabs",
    #   "tts_api_key": "...",
    #   "telephony_provider": "exotel",
    #   "telephony_account_sid": "...",
    #   "telephony_auth_token": "...",
    #   "crm": "twenty",
    #   "crm_url": "https://...",
    #   "crm_api_key": "..."
    # }

    agents       = relationship("Agent",          back_populates="tenant", cascade="all, delete-orphan")
    calls        = relationship("Call",           back_populates="tenant", cascade="all, delete-orphan")
    appointments = relationship("Appointment",    back_populates="tenant", cascade="all, delete-orphan")
    knowledge    = relationship("KnowledgeSource",back_populates="tenant", cascade="all, delete-orphan")
    api_keys     = relationship("APIKey",         back_populates="tenant", cascade="all, delete-orphan")
    numbers      = relationship("PhoneNumber",    back_populates="tenant", cascade="all, delete-orphan")
    campaigns    = relationship("Campaign",       back_populates="tenant", cascade="all, delete-orphan")


class Agent(Base):
    __tablename__ = "agents"

    id           = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at   = Column(DateTime(timezone=True), default=now)
    updated_at   = Column(DateTime(timezone=True), default=now, onupdate=now)
    tenant_id    = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name         = Column(String(255), nullable=False)
    status       = Column(String(50), default="active")

    # Voice & persona
    first_line    = Column(Text, nullable=False)
    instructions  = Column(Text, nullable=False)
    voice         = Column(String(100), default="Puck")
    language      = Column(String(20), default="en")
    temperature   = Column(Float, default=0.75)
    max_turns     = Column(Integer, default=30)

    # Features
    kb_enabled          = Column(Boolean, default=True)
    transfer_enabled    = Column(Boolean, default=False)
    transfer_number     = Column(String(50))
    appointment_booking = Column(Boolean, default=False)
    collect_name        = Column(Boolean, default=True)
    collect_email       = Column(Boolean, default=False)
    collect_phone       = Column(Boolean, default=False)

    # Per-agent provider overrides (optional, falls back to tenant, then global)
    llm_provider  = Column(String(50))    # openai|claude|gemini|qwen
    llm_model     = Column(String(100))
    tts_provider  = Column(String(50))    # xtts|kokoro|elevenlabs|gemini
    tts_voice     = Column(String(100))

    metadata      = Column(JSONB, default=dict)

    tenant        = relationship("Tenant",       back_populates="agents")
    calls         = relationship("Call",         back_populates="agent")
    numbers       = relationship("PhoneNumber",  back_populates="agent")

    __table_args__ = (Index("idx_agents_tenant", "tenant_id"),)


class PhoneNumber(Base):
    __tablename__ = "phone_numbers"

    id           = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at   = Column(DateTime(timezone=True), default=now)
    tenant_id    = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    agent_id     = Column(UUID(as_uuid=False), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    number       = Column(String(30), unique=True, nullable=False)
    provider     = Column(String(50), default="twilio")
    provider_sid = Column(String(255))
    country_code = Column(String(5), default="IN")
    status       = Column(String(50), default="active")
    monthly_cost = Column(Float, default=0)

    tenant = relationship("Tenant", back_populates="numbers")
    agent  = relationship("Agent",  back_populates="numbers")


class Call(Base):
    __tablename__ = "calls"

    id               = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at       = Column(DateTime(timezone=True), default=now)
    tenant_id        = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    agent_id         = Column(UUID(as_uuid=False), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    direction        = Column(String(20), default="inbound")
    caller_number    = Column(String(50))
    called_number    = Column(String(50))
    caller_name      = Column(String(255))
    room_id          = Column(String(255), unique=True)
    started_at       = Column(DateTime(timezone=True))
    ended_at         = Column(DateTime(timezone=True))
    duration_sec     = Column(Integer, default=0)
    status           = Column(String(50), default="initiated")
    transcript       = Column(JSONB, default=list)
    summary          = Column(Text)
    sentiment        = Column(String(20))
    intent           = Column(String(100))
    outcome          = Column(String(100))
    minutes_billed   = Column(Float, default=0)
    cost_usd         = Column(Float, default=0)
    recording_url    = Column(String(500))
    provider         = Column(String(50))
    provider_call_sid = Column(String(255))
    llm_provider_used = Column(String(50))
    tts_provider_used = Column(String(50))
    metadata         = Column(JSONB, default=dict)

    tenant = relationship("Tenant", back_populates="calls")
    agent  = relationship("Agent",  back_populates="calls")

    __table_args__ = (
        Index("idx_calls_tenant",  "tenant_id"),
        Index("idx_calls_agent",   "agent_id"),
        Index("idx_calls_created", "created_at"),
        Index("idx_calls_room",    "room_id"),
    )


class Appointment(Base):
    __tablename__ = "appointments"

    id             = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at     = Column(DateTime(timezone=True), default=now)
    tenant_id      = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    agent_id       = Column(UUID(as_uuid=False), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    call_id        = Column(UUID(as_uuid=False), ForeignKey("calls.id",   ondelete="SET NULL"), nullable=True)
    customer_name  = Column(String(255))
    phone          = Column(String(50))
    email          = Column(String(255))
    scheduled_at   = Column(DateTime(timezone=True), nullable=False)
    duration_min   = Column(Integer, default=30)
    timezone       = Column(String(100), default="Asia/Kolkata")
    notes          = Column(Text)
    status         = Column(String(50), default="scheduled")
    google_event_id = Column(String(255))

    tenant = relationship("Tenant", back_populates="appointments")

    __table_args__ = (Index("idx_appts_tenant", "tenant_id"),)


class KnowledgeSource(Base):
    __tablename__ = "knowledge_sources"

    id          = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at  = Column(DateTime(timezone=True), default=now)
    tenant_id   = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    agent_id    = Column(UUID(as_uuid=False), ForeignKey("agents.id",  ondelete="CASCADE"), nullable=True)
    name        = Column(String(255), nullable=False)
    source_type = Column(String(50), nullable=False)
    source_url  = Column(String(1000))
    file_path   = Column(String(500))
    status      = Column(String(50), default="pending")
    chunk_count = Column(Integer, default=0)
    error_msg   = Column(Text)
    metadata    = Column(JSONB, default=dict)

    tenant = relationship("Tenant", back_populates="knowledge")

    __table_args__ = (Index("idx_kb_tenant", "tenant_id"),)


class APIKey(Base):
    __tablename__ = "api_keys"

    id           = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at   = Column(DateTime(timezone=True), default=now)
    tenant_id    = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name         = Column(String(255), nullable=False)
    key_hash     = Column(String(64), unique=True, nullable=False)
    key_prefix   = Column(String(20), nullable=False)
    last_used_at = Column(DateTime(timezone=True))
    expires_at   = Column(DateTime(timezone=True))
    status       = Column(String(20), default="active")

    tenant = relationship("Tenant", back_populates="api_keys")


class Campaign(Base):
    __tablename__ = "campaigns"

    id             = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at     = Column(DateTime(timezone=True), default=now)
    updated_at     = Column(DateTime(timezone=True), default=now, onupdate=now)
    tenant_id      = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    agent_id       = Column(UUID(as_uuid=False), ForeignKey("agents.id",  ondelete="SET NULL"), nullable=True)
    name           = Column(String(255), nullable=False)
    status         = Column(String(50), default="draft")
    scheduled_at   = Column(DateTime(timezone=True))
    max_concurrent = Column(Integer, default=1)
    retry_attempts = Column(Integer, default=2)
    total_contacts = Column(Integer, default=0)
    calls_made     = Column(Integer, default=0)
    calls_answered = Column(Integer, default=0)

    tenant   = relationship("Tenant", back_populates="campaigns")
    contacts = relationship("CampaignContact", back_populates="campaign", cascade="all, delete-orphan")


class CampaignContact(Base):
    __tablename__ = "campaign_contacts"

    id          = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    campaign_id = Column(UUID(as_uuid=False), ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False)
    tenant_id   = Column(UUID(as_uuid=False), ForeignKey("tenants.id",   ondelete="CASCADE"), nullable=False)
    phone       = Column(String(50), nullable=False)
    name        = Column(String(255))
    custom_data = Column(JSONB, default=dict)
    status      = Column(String(50), default="pending")
    attempts    = Column(Integer, default=0)
    call_id     = Column(UUID(as_uuid=False), ForeignKey("calls.id"), nullable=True)

    campaign = relationship("Campaign", back_populates="contacts")


class UsageRecord(Base):
    __tablename__ = "usage_records"

    id           = Column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at   = Column(DateTime(timezone=True), default=now)
    tenant_id    = Column(UUID(as_uuid=False), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    call_id      = Column(UUID(as_uuid=False), ForeignKey("calls.id"), nullable=True)
    minutes_used = Column(Float, nullable=False)
    cost_usd     = Column(Float, nullable=False)
    billed       = Column(Boolean, default=False)
    period_date  = Column(String(10))
