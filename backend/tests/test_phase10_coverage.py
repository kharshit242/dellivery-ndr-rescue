from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
import respx
from app.api.chat_routes import router as chat_router
from app.api.ops_routes import router as ops_router
from app.config import Settings, get_settings
from app.db.models import Base, BrandConfig, Conversation, Message, Shipment
from app.db.session import get_db
from app.services.llm_client import AgentDecision, AgentExtraction, LLMClient, VerbalizedReply, _extract_json_payload
from app.services.orchestrator import NDROrchestrator
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.poller import process_no_reply_reminders, run_poll_cycle, sync_open_ndrs
from app.services.security import OpsUser, create_ops_token
from app.services.tms_client import TMSClient, TMSClientError
from app.services.validators import (
    IST,
    available_slots_for_date,
    extract_address_parts,
    normalize_slot,
    validate_reattempt_date,
    verify_pincode_serviceability,
)
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def _noop(_attempt: int) -> None:
    return None


@pytest_asyncio.fixture
async def sf():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def test_extract_json_payload_and_validators_edge_cases():
    assert _extract_json_payload('```json\n{"intent":"reattempt"}\n```') == '{"intent":"reattempt"}'
    assert _extract_json_payload('prefix {"intent":"rto"} suffix') == '{"intent":"rto"}'
    assert _extract_json_payload("plain") == "plain"

    # Validators edge cases (slots, address parsing, dates)
    assert normalize_slot("subah") == "morning"
    assert normalize_slot("dopahar") == "afternoon"
    assert normalize_slot("shaam") == "evening"
    assert normalize_slot("midnight") is None

    now_13 = datetime(2026, 12, 26, 13, 0, tzinfo=IST)
    assert available_slots_for_date(date(2026, 12, 26), now_13) == ["afternoon", "evening"]
    assert available_slots_for_date(date(2026, 12, 27), now_13) == ["morning", "afternoon", "evening"]
    assert available_slots_for_date(date(2026, 12, 25), now_13) == []

    assert validate_reattempt_date(explicit_date="bad-date").reason == "invalid_date_format"
    assert validate_reattempt_date().reason == "missing_date"
    assert validate_reattempt_date(day_offset=5, ref_date=date(2026, 12, 26)).reason == "out_of_window"
    # Sunday at +3 cannot shift to +4
    assert validate_reattempt_date(day_offset=3, ref_date=date(2026, 12, 24)).valid is False

    line1, lm, pin = extract_address_parts("Flat 204, Lotus Tower, near Metro Gate, 560038")
    assert line1 and "Flat 204" in line1 and lm == "Metro Gate" and pin == "560038"

    line1_post, lm_post, pin_post = extract_address_parts("New address: Sector 14, City Mall ke paas, 411021")
    assert line1_post and lm_post == "City Mall" and pin_post == "411021"


def test_outbox_effects_all_actions():
    def _pair():
        s = Shipment(
            tenant_key_hash="th",
            ndr_id="N1",
            awb="A1",
            brand="Wakefit",
            reason_code="ADDRESS_ISSUE",
            customer_name="Asha",
            customer_phone="9876543210",
            address_line1="Old Line",
            address_city="Pune",
            address_pincode="411001",
            resolution_status="active",
        )
        c = Conversation(
            shipment_id="sid",
            awb="A1",
            tenant_key_hash="th",
            tms_api_key="k",
            status="awaiting_confirmation",
            pending_action_json={"action": "x"},
        )
        return s, c

    s, c = _pair()
    apply_tms_write_outcome(shipment=s, conv=c, action_type="reattempt", payload={"date": "2026-12-26", "slot": "evening"})
    assert s.resolution_status == "rescued" and s.final_action == "reattempt" and c.status == "resolved"

    s, c = _pair()
    apply_tms_write_outcome(
        shipment=s,
        conv=c,
        action_type="address_update",
        payload={"line1": "Flat 9, Park", "city": "Mumbai", "pincode": "400013"},
    )
    assert s.address_line1 == "Flat 9, Park" and s.address_city == "Mumbai" and s.address_pincode == "400013"
    assert s.resolution_status == "active" and s.final_action == "address_update" and c.status == "active"

    s, c = _pair()
    apply_tms_write_outcome(shipment=s, conv=c, action_type="prepaid", payload={})
    assert s.payment_mode == "PREPAID" and s.resolution_status == "active" and s.final_action == "prepaid" and c.status == "active"

    # Once already rescued (re-attempt booked), subsequent address/prepaid update preserves rescued status
    s, c = _pair()
    s.resolution_status = "rescued"
    s.final_action = "reattempt"
    apply_tms_write_outcome(shipment=s, conv=c, action_type="prepaid", payload={})
    assert s.payment_mode == "PREPAID" and s.resolution_status == "rescued" and s.final_action == "reattempt"

    s, c = _pair()
    apply_tms_write_outcome(shipment=s, conv=c, action_type="rto", payload={"reason": "cancel"})
    assert s.resolution_status == "rto" and s.final_action == "rto"

    s, c = _pair()
    apply_tms_write_outcome(shipment=s, conv=c, action_type="opt_out", payload={})
    assert s.resolution_status == "opted_out" and c.opted_out is True and c.status == "opted_out"


@pytest.mark.asyncio
async def test_llm_client_fallback_and_usage_logging(sf):
    settings = Settings(
        llm_primary_provider="gemini",
        gemini_use_vertexai=False,
        gemini_api_key="fake-gem",
        nvidia_nim_api_key="fake-nim",
    )
    client = LLMClient(settings)
    expected = AgentDecision(intent="reattempt", language="en", day_offset=1, slot="evening", reply_text="Sure")

    client._call_gemini = AsyncMock(side_effect=RuntimeError("Gemini 503"))  # type: ignore[method-assign]
    client._call_nvidia_nim = AsyncMock(return_value=(expected, settings.nvidia_nim_model, 120, 40))  # type: ignore[method-assign]

    async with sf() as db:
        decision, meta = await client.decide(db, conversation_id=None, system_prompt="sys", user_prompt="usr")
        await db.commit()

    assert decision.intent == "reattempt"
    assert meta["provider"] == "nvidia_nim"
    assert meta["input_tokens"] == 120 and meta["output_tokens"] == 40


@pytest.mark.asyncio
async def test_llm_client_all_providers_fail():
    settings = Settings(
        llm_primary_provider="gemini",
        gemini_use_vertexai=False,
        gemini_api_key="fake-gem",
        nvidia_nim_api_key="fake-nim",
    )
    client = LLMClient(settings)
    client._call_gemini = AsyncMock(side_effect=RuntimeError("503"))  # type: ignore[method-assign]
    client._call_nvidia_nim = AsyncMock(side_effect=RuntimeError("503"))  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="All LLM providers failed"):
        await client.decide(None, conversation_id=None, system_prompt="sys", user_prompt="usr")


@pytest.mark.asyncio
async def test_orchestrator_full_action_flows_and_pincode_checks(sf):
    ndr = {
        "ndr_id": "N-FLOW",
        "awb": "DLV-FLOW1",
        "brand": "Wakefit",
        "reason_code": "ADDRESS_ISSUE",
        "attempt_no": 1,
        "cod_amount": 799,
        "customer": {"name": "Meera", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "10, Old Road", "city": "Pune", "pincode": "411001"},
        "items": [{"name": "Pillow"}],
    }

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-FLOW1"}).mock(return_value=httpx.Response(200, json={"items": [ndr]}))
        mock.get("/v1/pincodes/411021").mock(return_value=httpx.Response(200, json={"valid": True, "serviceable": True}))
        mock.get("/v1/pincodes/999999").mock(return_value=httpx.Response(404, json={"error": "not found"}))
        mock.post("/v1/shipments/DLV-FLOW1/address").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        mock.post("/v1/shipments/DLV-FLOW1/reattempt").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        mock.post("/v1/shipments/DLV-FLOW1/rto").mock(return_value=httpx.Response(200, json={"status": "ok"}))

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop

        # Pincode serviceability checks
        assert (await verify_pincode_serviceability(tms, "k", "41102")).valid is False
        assert (await verify_pincode_serviceability(tms, "k", "999999")).serviceable is False
        assert (await verify_pincode_serviceability(tms, "k", "411021")).serviceable is True

        extractions = iter([
            AgentExtraction(intent="no_promise", language="en"),
            AgentExtraction(intent="redirect", language="en"),
            AgentExtraction(
                intent="address_update",
                language="en",
                address_line1="Flat 302, Shanti Apts",
                address_landmark="SBI ATM",
                address_pincode="41102",
            ),
            AgentExtraction(
                intent="address_update",
                language="en",
                address_pincode="411021",
            ),
            AgentExtraction(intent="reattempt", language="en", day_offset=1, slot="evening"),
            AgentExtraction(intent="reject_pending", language="en"),
            AgentExtraction(intent="reattempt", language="en", day_offset=1, slot="evening"),
            AgentExtraction(intent="rto", language="en", rto_reason="Do not want"),
            AgentExtraction(intent="confirm_pending", language="en"),
        ])

        async def _extract(*args, **kwargs):
            return next(extractions), {"stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 10, "output_tokens": 5, "cost_inr": 0.001}

        async def _verbalize(*args, **kwargs):
            return VerbalizedReply(reply_text=""), {"stage": "verbalize", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 3, "cost_inr": 0.0005}

        orch = NDROrchestrator(
            tms_client=tms,
            llm_client=SimpleNamespace(OVERALL_DEADLINE_SECONDS=15.0, extract=_extract, verbalize=_verbalize),
        )

        async with sf() as db:
            conv, opening = await orch.start_conversation(db, awb="DLV-FLOW1", tms_api_key="k-flow")
            assert len(opening) == 1

            # 1. no_promise & redirect
            r_np = await orch.handle_customer_message(db, conversation_id=conv.id, text="Give me discount")
            assert "discount" in r_np[0].lower()
            r_rd = await orch.handle_customer_message(db, conversation_id=conv.id, text="Who won the match?")
            assert len(r_rd) == 1

            # 2. Address update: invalid pincode -> valid pincode -> reject_pending
            r_bad_pin = await orch.handle_customer_message(db, conversation_id=conv.id, text="Flat 302, Shanti Apts, near SBI ATM, 41102")
            assert "41102" in r_bad_pin[0]
            r_good_pin = await orch.handle_customer_message(db, conversation_id=conv.id, text="Sorry 411021")
            assert "411021" in r_good_pin[0]
            r_addr_ok = await orch.handle_customer_message(db, conversation_id=conv.id, text="Yes")
            assert "411021" in r_addr_ok[0]

            # 3. Reattempt propose -> reject_pending -> propose again -> fast-path Yes confirmation
            r_re0 = await orch.handle_customer_message(db, conversation_id=conv.id, text="Deliver tomorrow evening")
            assert "confirm" in r_re0[0].lower()
            r_rej = await orch.handle_customer_message(db, conversation_id=conv.id, text="Actually wait, no")
            assert "cancelled" in r_rej[0].lower()
            r_re = await orch.handle_customer_message(db, conversation_id=conv.id, text="Okay deliver tomorrow evening")
            assert "confirm" in r_re[0].lower()
            r_re_ok = await orch.handle_customer_message(db, conversation_id=conv.id, text="Yes")
            assert "rescheduled" in r_re_ok[0].lower()

            # 4. RTO propose + LLM confirm_pending
            r_rto = await orch.handle_customer_message(db, conversation_id=conv.id, text="Cancel my order")
            assert "return" in r_rto[0].lower()
            r_rto_ok = await orch.handle_customer_message(db, conversation_id=conv.id, text="Go ahead and return it")
            assert "return" in r_rto_ok[0].lower()

        await tms.aclose()


@pytest.mark.asyncio
async def test_poller_reminders_and_full_cycle(sf):
    ndr = {
        "ndr_id": "N-REM",
        "awb": "DLV-REM1",
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1,
        "cod_amount": 499,
        "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "12, MG Road", "city": "Mumbai", "pincode": "400013"},
        "items": [{"name": "Pillow"}],
    }
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(200, json={"items": [ndr], "next_page": None})
        )
        mock.get("/v1/ndr", params={"awb": "DLV-REM1"}).mock(
            return_value=httpx.Response(200, json={"items": [ndr]})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        orch = NDROrchestrator(tms_client=tms, llm_client=SimpleNamespace())
        cfg = Settings(tms_api_key="poll-k", auto_start_outreach=False, reminder_delay_minutes=15)

        sync = await sync_open_ndrs(tms, orch, api_key="poll-k", auto_start_conversations=True, session_factory=sf)
        assert sync["ingested"] == 1 and sync["started"] == 1

        async with sf() as db:
            msg = (await db.execute(select(Message))).scalar_one()
            msg.created_at = datetime.now(UTC) - timedelta(minutes=30)
            await db.commit()

        rem1 = await process_no_reply_reminders(orch, delay_minutes=15, session_factory=sf)
        assert rem1["reminded"] == 1

        async with sf() as db:
            msgs = (await db.execute(select(Message))).scalars().all()
            for m in msgs:
                m.created_at = datetime.now(UTC) - timedelta(minutes=30)
            await db.commit()

        rem2 = await process_no_reply_reminders(orch, delay_minutes=15, session_factory=sf)
        assert rem2["escalated"] == 1

        cycle = await run_poll_cycle(cfg, tms, orch, start_page=1, max_pages=1, session_factory=sf)
        assert cycle["next_page"] == 1
        await tms.aclose()


@pytest.mark.asyncio
async def test_ops_and_chat_routes_end_to_end(sf, monkeypatch):
    monkeypatch.setenv("TMS_API_KEY", "e2e-ops-key")
    monkeypatch.setenv("ENABLE_SANDBOX_SIMULATOR", "true")
    get_settings.cache_clear()

    ndr = {
        "ndr_id": "N-E2E",
        "awb": "DLV-E2E1",
        "brand": "Wakefit",
        "reason_code": "COD_NOT_READY",
        "attempt_no": 1,
        "cod_amount": 599,
        "customer": {"name": "Rohan", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "Flat 4, Green Park", "city": "Pune", "pincode": "411021"},
        "items": [{"name": "Mattress"}],
    }

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.post("/v1/sandbox/ndr").mock(return_value=httpx.Response(200, json={"awb": "DLV-E2E1"}))
        mock.get("/v1/ndr", params={"awb": "DLV-E2E1"}).mock(return_value=httpx.Response(200, json={"items": [ndr]}))
        mock.get("/v1/pincodes/411021").mock(return_value=httpx.Response(200, json={"valid": True, "serviceable": True}))
        mock.post("/v1/shipments/DLV-E2E1/payment-mode").mock(
            return_value=httpx.Response(200, json={"status": "ok", "payment_link": "https://pay.dellivery.in/1"})
        )
        mock.post("/v1/shipments/DLV-E2E1/reattempt").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        mock.post("/v1/shipments/DLV-E2E1/address").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        mock.post("/v1/shipments/DLV-E2E1/rto").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        mock.post("/v1/shipments/DLV-E2E1/opt-out").mock(return_value=httpx.Response(200, json={"opted_out": True}))

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop
        llm_mock = SimpleNamespace(
            OVERALL_DEADLINE_SECONDS=15.0,
            extract=AsyncMock(
                return_value=(
                    AgentExtraction(intent="prepaid", language="en"),
                    {"stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 10, "output_tokens": 5, "cost_inr": 0.001},
                )
            ),
            verbalize=AsyncMock(
                return_value=(
                    VerbalizedReply(reply_text="Please review the payment switch below:"),
                    {"stage": "verbalize", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 5, "cost_inr": 0.0005},
                )
            ),
        )
        orch = NDROrchestrator(tms_client=tms, llm_client=llm_mock)

        app = FastAPI()
        app.include_router(ops_router)
        app.include_router(chat_router)
        app.state.tms_client = tms
        app.state.orchestrator = orch

        async def _override_db():
            async with sf() as db:
                yield db

        app.dependency_overrides[get_db] = _override_db

        async with sf() as db:
            db.add(BrandConfig(brand_name="Wakefit", tone="warm_professional"))
            await db.commit()

        token, _ = create_ops_token(OpsUser(email="test@dellivery.com", name="NDR Desk Ops"), get_settings())
        ops_hdr = {"Authorization": f"Bearer {token}"}

        async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Mint sandbox NDR & get scoped chat token
            created = await client.post("/api/chat/sandbox-ndr", json={"reason_code": "COD_NOT_READY", "language": "en", "customer_name": "Rohan"})
            assert created.status_code == 200
            cid = created.json()["conversation_id"]
            ctok = created.json()["chat_token"]
            chat_hdr = {"X-Chat-Token": ctok}

            # Start/resume chat for AWB via Ops auth
            resumed = await client.post("/api/chat/start/DLV-E2E1", headers=ops_hdr)
            assert resumed.status_code == 200 and resumed.json()["resumed"] is True

            # 2. Customer asks for prepaid -> confirms -> TMS written
            m1 = await client.post(f"/api/chat/{cid}/messages", headers=chat_hdr, json={"text": "Send payment link please"})
            assert m1.status_code == 200
            m2 = await client.post(f"/api/chat/{cid}/messages", headers=chat_hdr, json={"text": "Yes"})
            assert m2.status_code == 200 and "pay.dellivery.in" in m2.json()["messages"][0]["text"]

            # 3. Ops filters, detail, metrics, eval-report, takeover, reply, voice preview, brands, manual actions
            assert (await client.get("/api/ops/auth/me", headers=ops_hdr)).status_code == 200
            assert (await client.get("/api/ops/eval-report", headers=ops_hdr)).status_code == 200
            # Prepaid-only update keeps NDR active (not overstated as rescued until re-attempt is booked)
            assert (await client.get("/api/ops/metrics", headers=ops_hdr)).json()["rescued"] == 0
            assert (await client.get("/api/ops/shipments?status=active&reason_code=COD_NOT_READY&brand=Wakefit&language=en&contact_state=contacted", headers=ops_hdr)).json()["total_matching"] == 1
            assert (await client.get("/api/ops/shipments/DLV-E2E1", headers=ops_hdr)).status_code == 200
            assert (await client.post(f"/api/ops/conversations/{cid}/takeover", headers=ops_hdr, json={"mode": "human"})).status_code == 200
            assert (await client.post(f"/api/ops/conversations/{cid}/reply", headers=ops_hdr, json={"text": "Link sent!"})).status_code == 200
            vp = await client.post(f"/api/ops/conversations/{cid}/voice-call", headers=ops_hdr)
            assert vp.status_code == 200 and vp.json()["simulated"] is True
            assert (await client.get("/api/ops/brands", headers=ops_hdr)).status_code == 200
            assert (await client.patch("/api/ops/brands/Wakefit", headers=ops_hdr, json={"tone": "concise_direct", "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"], "supported_languages": ["en", "hinglish"], "support_contact": "care@wakefit.co"})).status_code == 200

            # Manual actions: reattempt, address_update, prepaid, rto
            tomorrow = (datetime.now(IST).date() + timedelta(days=1))
            if tomorrow.weekday() == 6:
                tomorrow += timedelta(days=1)
            assert (await client.post("/api/ops/shipments/DLV-E2E1/manual-action", headers=ops_hdr, json={"action": "reattempt", "date": tomorrow.isoformat(), "slot": "evening"})).status_code == 200
            assert (await client.get("/api/ops/metrics", headers=ops_hdr)).json()["rescued"] == 1
            assert (await client.post("/api/ops/shipments/DLV-E2E1/manual-action", headers=ops_hdr, json={"action": "address_update", "line1": "Flat 9, Park", "landmark": "SBI ATM", "pincode": "411021"})).status_code == 200
            assert (await client.post("/api/ops/shipments/DLV-E2E1/manual-action", headers=ops_hdr, json={"action": "prepaid"})).status_code == 200
            assert (await client.post("/api/ops/shipments/DLV-E2E1/manual-action", headers=ops_hdr, json={"action": "rto", "reason": "Manual test"})).status_code == 200

            # 4. Customer sends STOP -> voice & manual reattempt blocked -> Ops audited undo-opt-out restores access
            assert (await client.post(f"/api/chat/{cid}/messages", headers=chat_hdr, json={"text": "STOP"})).status_code == 200
            assert (await client.post(f"/api/ops/conversations/{cid}/voice-call", headers=ops_hdr)).status_code == 409
            assert (await client.post("/api/ops/shipments/DLV-E2E1/manual-action", headers=ops_hdr, json={"action": "prepaid"})).status_code == 409
            undo = await client.post(f"/api/ops/conversations/{cid}/undo-opt-out", headers=ops_hdr, json={"reason": "Customer called support and consented"})
            assert undo.status_code == 200 and undo.json()["opted_out"] is False

        await tms.aclose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_tms_client_rate_limit_429_and_4xx_errors(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        calls = {"n": 0}

        def _handler(_req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"error": "rate limit"})
            return httpx.Response(200, json={"awb": "DLV-429", "status": "NDR"})

        mock.get("/v1/shipments/DLV-429").mock(side_effect=_handler)
        mock.get("/v1/shipments/DLV-404").mock(return_value=httpx.Response(404, json={"error": "missing"}))

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600, max_retries=3)
        tms._sleep_backoff = _noop
        res = await tms.get_shipment("k", "DLV-429")
        assert res["awb"] == "DLV-429" and calls["n"] == 2

        with pytest.raises(TMSClientError) as exc:
            await tms.get_shipment("k", "DLV-404")
        assert exc.value.status_code == 404
        await tms.aclose()
