"""
app/providers/telephony/providers.py
Telephony abstraction: Twilio, Exotel (India), Plivo, Asterisk.
Switch providers per tenant with zero code change.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
import logging
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class CallResult:
    call_sid: str
    status: str
    provider: str


@dataclass
class NumberResult:
    number: str
    provider: str
    provider_sid: str
    monthly_cost: float
    country: str


class BaseTelephonyProvider(ABC):
    provider_name: str = "base"

    @abstractmethod
    async def make_call(self, to: str, from_: str, webhook_url: str, **kwargs) -> CallResult:
        """Initiate an outbound call."""

    @abstractmethod
    async def end_call(self, call_sid: str) -> bool:
        """Hang up an active call."""

    @abstractmethod
    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        """Transfer a call to another number."""

    @abstractmethod
    def generate_answer_response(self, room_name: str, stream_url: str) -> str:
        """Return the webhook response body to connect caller to AI."""

    @abstractmethod
    async def search_numbers(self, country_code: str, area_code: str = None) -> list[str]:
        """Search available phone numbers."""

    @abstractmethod
    async def buy_number(self, number: str) -> NumberResult:
        """Purchase a phone number."""

    @abstractmethod
    async def release_number(self, provider_sid: str) -> bool:
        """Release/cancel a phone number."""


# ── Twilio ────────────────────────────────────────────────────

class TwilioProvider(BaseTelephonyProvider):
    """
    Global coverage. Best API. Best for international.
    Pricing: ~$1.15/month per number, ~$0.013/min outbound US.
    """
    provider_name = "twilio"

    def __init__(self, account_sid: str = None, auth_token: str = None, phone_number: str = None):
        from app.core.config import settings
        self.account_sid = account_sid or settings.TWILIO_ACCOUNT_SID
        self.auth_token = auth_token or settings.TWILIO_AUTH_TOKEN
        self.phone_number = phone_number or settings.TWILIO_PHONE_NUMBER
        self._client = None

    def _get_client(self):
        if not self._client:
            from twilio.rest import Client
            self._client = Client(self.account_sid, self.auth_token)
        return self._client

    async def make_call(self, to: str, from_: str, webhook_url: str, **kwargs) -> CallResult:
        from app.core.config import settings
        client = self._get_client()
        call = client.calls.create(
            to=to, from_=from_ or self.phone_number,
            url=webhook_url, method="POST",
            status_callback=f"{settings.BACKEND_URL}/api/v1/webhooks/telephony/status",
            status_callback_method="POST",
        )
        return CallResult(call_sid=call.sid, status=call.status, provider=self.provider_name)

    async def end_call(self, call_sid: str) -> bool:
        self._get_client().calls(call_sid).update(status="completed")
        return True

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        from app.core.config import settings
        twiml = f'<Response><Dial>{to_number}</Dial></Response>'
        self._get_client().calls(call_sid).update(
            twiml=twiml, method="POST"
        )
        return True

    def generate_answer_response(self, room_name: str, stream_url: str) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <Stream url="{stream_url}">
            <Parameter name="room_name" value="{room_name}"/>
        </Stream>
    </Connect>
</Response>"""

    async def search_numbers(self, country_code: str = "IN", area_code: str = None) -> list[str]:
        available = self._get_client().available_phone_numbers(country_code).local.list(
            area_code=area_code, voice_enabled=True, limit=20
        )
        return [n.phone_number for n in available]

    async def buy_number(self, number: str) -> NumberResult:
        purchased = self._get_client().incoming_phone_numbers.create(phone_number=number)
        return NumberResult(number=purchased.phone_number, provider=self.provider_name,
                           provider_sid=purchased.sid, monthly_cost=1.15, country="US")

    async def release_number(self, provider_sid: str) -> bool:
        self._get_client().incoming_phone_numbers(provider_sid).delete()
        return True


# ── Exotel ────────────────────────────────────────────────────

class ExotelProvider(BaseTelephonyProvider):
    """
    India-focused telephony. Best rates for Indian numbers.
    Better local compliance than Twilio for India.
    Pricing: ~₹0.50/min, numbers from ₹500/month.
    """
    provider_name = "exotel"

    def __init__(self, api_key: str = None, api_token: str = None, account_sid: str = None):
        from app.core.config import settings
        self.api_key = api_key or settings.EXOTEL_API_KEY
        self.api_token = api_token or settings.EXOTEL_API_TOKEN
        self.account_sid = account_sid or settings.EXOTEL_ACCOUNT_SID
        self.subdomain = settings.EXOTEL_SUBDOMAIN

    @property
    def _base_url(self):
        return f"https://{self.api_key}:{self.api_token}@{self.subdomain}/v1/Accounts/{self.account_sid}"

    async def make_call(self, to: str, from_: str, webhook_url: str, **kwargs) -> CallResult:
        import httpx
        async with httpx.AsyncClient() as client:
            resp = await client.post(f"{self._base_url}/Calls/connect.json", data={
                "From": to,           # In Exotel, From = customer number
                "To": from_,          # To = exophone (your number)
                "CallerId": from_,
                "Url": webhook_url,
                "StatusCallback": webhook_url.replace("/answer", "/status"),
            })
            data = resp.json()
            call = data.get("Call", {})
        return CallResult(call_sid=call.get("Sid", ""), status=call.get("Status", ""), provider=self.provider_name)

    async def end_call(self, call_sid: str) -> bool:
        import httpx
        async with httpx.AsyncClient() as client:
            await client.post(f"{self._base_url}/Calls/{call_sid}.json",
                            data={"Status": "completed"})
        return True

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        import httpx
        async with httpx.AsyncClient() as client:
            await client.post(f"{self._base_url}/Calls/{call_sid}.json",
                            data={"Url": f"http://my.exotel.com/exoml/start/transfer/{to_number}"})
        return True

    def generate_answer_response(self, room_name: str, stream_url: str) -> str:
        # Exotel uses their own XML dialect (ExoML)
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <Stream url="{stream_url}" bidirectional="true"/>
    </Connect>
</Response>"""

    async def search_numbers(self, country_code: str = "IN", area_code: str = None) -> list[str]:
        # Exotel numbers are provisioned via support/portal — no search API
        return []

    async def buy_number(self, number: str) -> NumberResult:
        # Manual provisioning via Exotel portal
        return NumberResult(number=number, provider=self.provider_name,
                           provider_sid=number, monthly_cost=0, country="IN")

    async def release_number(self, provider_sid: str) -> bool:
        return True  # Done via Exotel portal


# ── Plivo ─────────────────────────────────────────────────────

class PlivoProvider(BaseTelephonyProvider):
    """
    Global, cheaper than Twilio in many regions.
    Good India + SEA coverage.
    """
    provider_name = "plivo"

    def __init__(self, auth_id: str = None, auth_token: str = None, phone_number: str = None):
        from app.core.config import settings
        self.auth_id = auth_id or settings.PLIVO_AUTH_ID
        self.auth_token = auth_token or settings.PLIVO_AUTH_TOKEN
        self.phone_number = phone_number or settings.PLIVO_PHONE_NUMBER
        self._client = None

    def _get_client(self):
        if not self._client:
            import plivo
            self._client = plivo.RestClient(self.auth_id, self.auth_token)
        return self._client

    async def make_call(self, to: str, from_: str, webhook_url: str, **kwargs) -> CallResult:
        from app.core.config import settings
        client = self._get_client()
        resp = client.calls.create(
            from_=from_ or self.phone_number,
            to_=to,
            answer_url=webhook_url,
            answer_method="POST",
            hangup_url=f"{settings.BACKEND_URL}/api/v1/webhooks/telephony/status",
        )
        return CallResult(call_sid=resp["request_uuid"], status="queued", provider=self.provider_name)

    async def end_call(self, call_sid: str) -> bool:
        self._get_client().calls.delete(call_uuid=call_sid)
        return True

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        self._get_client().calls.transfer(
            call_uuid=call_sid,
            legs="aleg",
            aleg_url=f"https://s3.amazonaws.com/static.plivo.com/answer.xml",
        )
        return True

    def generate_answer_response(self, room_name: str, stream_url: str) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Stream keepCallAlive="true" bidirectional="true">{stream_url}</Stream>
</Response>"""

    async def search_numbers(self, country_code: str = "IN", area_code: str = None) -> list[str]:
        client = self._get_client()
        resp = client.numbers.search(country_iso=country_code, type="local", limit=20)
        return [n["number"] for n in resp.get("objects", [])]

    async def buy_number(self, number: str) -> NumberResult:
        client = self._get_client()
        resp = client.numbers.buy(number=number)
        return NumberResult(number=number, provider=self.provider_name,
                           provider_sid=number, monthly_cost=0.80, country="IN")

    async def release_number(self, provider_sid: str) -> bool:
        self._get_client().numbers.unrent(number=provider_sid)
        return True


# ── Asterisk ──────────────────────────────────────────────────

class AsteriskProvider(BaseTelephonyProvider):
    """
    Self-hosted Asterisk PBX. Zero per-call cost.
    Best for large scale or on-premise deployments.
    Requires: Asterisk 18+ with ARI (Asterisk REST Interface) enabled.

    asterisk.conf: [ari]
    enabled = yes
    pretty = yes
    """
    provider_name = "asterisk"

    def __init__(self, ari_url: str = None, ari_user: str = None, ari_pass: str = None):
        from app.core.config import settings
        self.ari_url = ari_url or settings.ASTERISK_ARI_URL or "http://localhost:8088"
        self.ari_user = ari_user or settings.ASTERISK_ARI_USER or "asterisk"
        self.ari_pass = ari_pass or settings.ASTERISK_ARI_PASS or "asterisk"

    async def _ari(self, method: str, path: str, **kwargs) -> dict:
        import httpx
        async with httpx.AsyncClient() as client:
            resp = await client.request(
                method, f"{self.ari_url}/ari{path}",
                auth=(self.ari_user, self.ari_pass), **kwargs
            )
            return resp.json() if resp.content else {}

    async def make_call(self, to: str, from_: str, webhook_url: str, **kwargs) -> CallResult:
        data = await self._ari("POST", "/channels", json={
            "endpoint": f"SIP/{to}",
            "callerId": from_,
            "app": "voiceplatform",
            "variables": {"WEBHOOK_URL": webhook_url},
        })
        return CallResult(call_sid=data.get("id", ""), status="dialing", provider=self.provider_name)

    async def end_call(self, call_sid: str) -> bool:
        await self._ari("DELETE", f"/channels/{call_sid}")
        return True

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        await self._ari("POST", f"/channels/{call_sid}/redirect",
                        json={"endpoint": f"SIP/{to_number}"})
        return True

    def generate_answer_response(self, room_name: str, stream_url: str) -> str:
        # Asterisk uses Stasis app — no XML TwiML
        return f'{{"action": "connect", "room": "{room_name}", "stream": "{stream_url}"}}'

    async def search_numbers(self, country_code: str = "IN", area_code: str = None) -> list[str]:
        # Asterisk numbers come from your SIP trunk — no search API
        return []

    async def buy_number(self, number: str) -> NumberResult:
        return NumberResult(number=number, provider=self.provider_name,
                           provider_sid=number, monthly_cost=0, country=country_code if 'country_code' in dir() else "IN")

    async def release_number(self, provider_sid: str) -> bool:
        return True


# ── Factory ───────────────────────────────────────────────────

_tel_instances: dict[str, BaseTelephonyProvider] = {}

def get_telephony_provider(
    provider_name: str = None,
    account_sid: str = None,
    auth_token: str = None,
    phone_number: str = None,
) -> BaseTelephonyProvider:
    from app.core.config import settings
    name = (provider_name or settings.DEFAULT_TELEPHONY_PROVIDER).lower()
    key = f"{name}:{account_sid or ''}"

    if key not in _tel_instances:
        if name == "twilio":
            _tel_instances[key] = TwilioProvider(account_sid, auth_token, phone_number)
        elif name == "exotel":
            _tel_instances[key] = ExotelProvider()
        elif name == "plivo":
            _tel_instances[key] = PlivoProvider()
        elif name == "asterisk":
            _tel_instances[key] = AsteriskProvider()
        else:
            raise ValueError(f"Unknown telephony provider: '{name}'. Valid: twilio | exotel | plivo | asterisk")

    return _tel_instances[key]

TELEPHONY_OPTIONS = {
    "twilio":   {"name": "Twilio",   "coverage": "global",       "india": True,  "api": True,  "cost": "paid"},
    "exotel":   {"name": "Exotel",   "coverage": "India/SEA",    "india": True,  "api": True,  "cost": "paid"},
    "plivo":    {"name": "Plivo",    "coverage": "global",       "india": True,  "api": True,  "cost": "paid"},
    "asterisk": {"name": "Asterisk", "coverage": "self-hosted",  "india": True,  "api": False, "cost": "free"},
}
