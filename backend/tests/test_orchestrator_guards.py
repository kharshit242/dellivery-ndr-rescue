import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from app.api.eval_routes import router as eval_router
from app.db.models import Base, BrandConfig, TimelineEvent
from app.db.session import get_db
from app.main import DEFAULT_BRAND_CONFIGS
from app.services.llm_client import AgentExtraction, VerbalizedReply
from app.services.orchestrator import NDROrchestrator
from app.services.tms_client import TMSClientError
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class _StubTMS:
    def __init__(self, ndr: dict):
        self.ndr = ndr
        self.writes: list[str] = []

    async def get_ndr_by_awb(self, api_key: str, awb: str):
        return self.ndr

    async def get_shipment(self, api_key: str, awb: str):
        return self.ndr


class _SpyLLM:
    OVERALL_DEADLINE_SECONDS = 15.0

    def __init__(self, extraction: AgentExtraction, reply_text: str = ""):
        self.extraction = extraction
        self.reply_text = reply_text
        self.user_prompts: list[str] = []
        self.verbalize_prompts: list[str] = []

    async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self.user_prompts.append(user_prompt)
        return self.extraction, {"stage": "extract", "provider": "spy", "model": "spy", "cost_inr": 0.0}

    async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self.verbalize_prompts.append(user_prompt)
        return VerbalizedReply(reply_text=self.reply_text), {
            "stage": "verbalize",
            "provider": "spy",
            "model": "spy",
            "cost_inr": 0.0,
        }


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def _sample_ndr(brand: str = "Wakefit", remark: str = "Customer asked to call 9876543210 at Flat 302"):
    return {
        "ndr_id": "NDR-TEST-1",
        "awb": "DLVTEST1",
        "brand": brand,
        "reason_code": "ADDRESS_ISSUE",
        "courier_remark": remark,
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 599,
        "customer": {"name": "Kavya Sharma", "phone": "9876543210", "preferred_language": "hi"},
        "address": {"line1": "108 Civil Lines", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Pillow", "qty": 1}],
    }


def test_default_brand_configs_cover_pilot_brands():
    data_path = Path(__file__).resolve().parents[2] / "data" / "ndr_events.jsonl"
    dataset_brands = {json.loads(line)["brand"] for line in data_path.read_text(encoding="utf-8").splitlines() if line.strip()}
    seeded_brands = {cfg["brand_name"] for cfg in DEFAULT_BRAND_CONFIGS}
    assert "Dellivery" in seeded_brands
    assert dataset_brands.issubset(seeded_brands)


@pytest.mark.asyncio
async def test_courier_remark_redacted_before_llm(db_session):
    tms = _StubTMS(_sample_ndr(remark="Kavya Sharma unreachable on 9876543210 near Flat 302"))
    llm = _SpyLLM(
        AgentExtraction(intent="clarify", language="en"),
        reply_text="Please share your updated address.",
    )
    orch = NDROrchestrator(tms_client=tms, llm_client=llm)

    conv, _ = await orch.start_conversation(db_session, awb="DLVTEST1", tms_api_key="k1")
    await orch.handle_customer_message(db_session, conversation_id=conv.id, text="Hello")

    assert len(llm.user_prompts) == 1
    prompt = llm.user_prompts[0]
    assert "9876543210" not in prompt
    assert "Kavya Sharma" not in prompt
    assert "Flat 302" not in prompt
    assert "[REDACTED_PHONE]" in prompt


@pytest.mark.asyncio
async def test_brand_policy_enforces_allowed_actions_and_languages(db_session):
    db_session.add(
        BrandConfig(
            brand_name="Wakefit",
            tone="concise_direct",
            allowed_actions=["reattempt"],
            supported_languages=["en"],
            support_contact="support@wakefit.co",
        )
    )
    await db_session.commit()

    tms = _StubTMS(_sample_ndr(brand="Wakefit"))
    llm = _SpyLLM(
        AgentExtraction(intent="rto", language="en"),
        reply_text="Shall I cancel?",
    )
    orch = NDROrchestrator(tms_client=tms, llm_client=llm)

    conv, _ = await orch.start_conversation(db_session, awb="DLVTEST1", tms_api_key="k1")
    assert conv.detected_language == "en"  # Hindi preferred_language falls back to brand's supported 'en'

    replies = await orch.handle_customer_message(
        db_session, conversation_id=conv.id, text="हाँ रद्द कर दीजिए"
    )
    assert conv.detected_language == "en"
    assert "Automated return confirmation isn't enabled" in replies[0]
    assert conv.pending_action_json is None


@pytest.mark.asyncio
async def test_send_one_reminder_skips_already_escalated(db_session):
    tms = _StubTMS(_sample_ndr())
    llm = _SpyLLM(AgentExtraction(intent="clarify", language="en"), reply_text="Ok")
    orch = NDROrchestrator(tms_client=tms, llm_client=llm)

    conv, _ = await orch.start_conversation(db_session, awb="DLVTEST1", tms_api_key="k1")
    r1 = await orch.send_one_reminder(db_session, conversation_id=conv.id)
    r2 = await orch.send_one_reminder(db_session, conversation_id=conv.id)
    r3 = await orch.send_one_reminder(db_session, conversation_id=conv.id)

    assert len(r1) == 1
    assert r2 == []
    assert r3 == []

    esc_events = (
        await db_session.execute(
            select(TimelineEvent).where(TimelineEvent.event_type == "escalated_no_reply")
        )
    ).scalars().all()
    assert len(esc_events) == 1


@pytest.mark.asyncio
async def test_eval_route_maps_tms_errors(db_session, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    get_settings.cache_clear()
    app = FastAPI()
    app.include_router(eval_router)

    fake_orch = AsyncMock()
    fake_orch.start_conversation.side_effect = TMSClientError("Unauthorized", status_code=401)
    fake_orch.handle_customer_message.side_effect = TMSClientError("TMS 503", status_code=503)
    app.state.orchestrator = fake_orch

    async def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp_start = await client.post(
            "/api/eval/conversations", json={"awb": "DLV1", "tms_api_key": "bad-key"}
        )
        assert resp_start.status_code == 401
        assert "Unauthorized" in resp_start.json()["detail"]

        resp_msg = await client.post(
            "/api/eval/conversations/conv-1/messages", json={"text": "Yes"}
        )
        assert resp_msg.status_code == 502
        assert "TMS 503" in resp_msg.json()["detail"]
    get_settings.cache_clear()
