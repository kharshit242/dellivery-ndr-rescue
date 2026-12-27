from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
import respx
from app.api.ops_routes import router as ops_router
from app.config import get_settings
from app.db.models import Base, Conversation, Message, Shipment, TimelineEvent, TmsOutbox
from app.db.session import _prepare_db_config, get_db
from app.services.llm_client import AgentExtraction, VerbalizedReply
from app.services.orchestrator import NDROrchestrator
from app.services.orchestrator_templates import (
    build_opening_message,
    committed_action_reply,
    format_date_with_weekday,
)
from app.services.poller import retry_failed_outbox_writes, sync_open_ndrs
from app.services.safety import (
    is_opt_out_message,
    mask_for_llm,
    redact_for_logs,
    violates_no_promise_policy,
)
from app.services.tms_client import TMSClient, hash_api_key
from app.services.validators import (
    extract_address_parts,
    extract_city_from_text,
    extract_reattempt_parts,
    extract_weekday_date,
    pincode_region_changed,
)
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def _noop(_attempt: int) -> None:
    return None


@pytest_asyncio.fixture
async def sf():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", hide_parameters=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _ndr(awb: str = "DLV-AUD-1", reason: str = "CUSTOMER_NOT_REACHABLE", city: str = "Mumbai", pin: str = "400001"):
    return {
        "ndr_id": f"NDR-{awb}",
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": reason,
        "courier_remark": "Phone switched off, no answer at door",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 399,
        "customer": {"name": "Asha Rao", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "12 Old Street", "city": city, "pincode": pin},
        "items": [{"sku": "S1", "name": "Kurta", "qty": 1}],
    }


class _SeqLLM:
    OVERALL_DEADLINE_SECONDS = 15.0

    def __init__(self, extractions: list[AgentExtraction], verbalizations: list[VerbalizedReply] | None = None):
        self.extractions = iter(extractions)
        self.verbalizations = iter(verbalizations or [])
        self.extract_prompts: list[dict] = []
        self.verbalize_calls = 0

    async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self.extract_prompts.append(json.loads(user_prompt))
        return next(self.extractions), {"stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 10, "output_tokens": 5, "cost_inr": 0.0}

    async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self.verbalize_calls += 1
        return next(self.verbalizations, VerbalizedReply(reply_text="Please review the details below:")), {
            "stage": "verbalize",
            "provider": "mock",
            "model": "mock",
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_inr": 0.0,
        }


# --- Blocker 1: Weekday parsing, override & summary/receipt formatting ---

def test_weekday_parsing_and_localized_receipts():
    sun = date(2026, 12, 27)  # Sunday
    assert extract_weekday_date("ok deliver tuesday morning", ref_date=sun) == "2026-12-29"
    assert extract_weekday_date("monday afternoon", ref_date=sun) == "2026-12-28"
    assert extract_weekday_date("mangalwar subah", ref_date=sun) == "2026-12-29"
    assert extract_weekday_date("मंगलवार सुबह", ref_date=sun) == "2026-12-29"
    assert extract_weekday_date("செவ்வாய் காலை", ref_date=sun) == "2026-12-29"
    assert extract_weekday_date("not monday, tuesday evening", ref_date=sun) == "2026-12-29"
    assert extract_reattempt_parts("ok deliver tuesday morning", ref_date=sun) == (2, "morning")
    assert format_date_with_weekday("2026-12-29") == "Tue, 29 Dec"

    # Issue #8 bullet 1 + Audit 4 P2: HI and TA receipts localize slots, weekday, and month
    hi_receipt = committed_action_reply("reattempt", {"date": "2026-12-28", "slot": "morning"}, "Wakefit", "", "hi")
    ta_receipt = committed_action_reply("reattempt", {"date": "2026-12-28", "slot": "evening"}, "Wakefit", "", "ta")
    assert "morning" not in hi_receipt and "सुबह" in hi_receipt and "सोम, 28 दिसंबर" in hi_receipt and "Mon" not in hi_receipt
    assert "evening" not in ta_receipt and "மாலை" in ta_receipt and "திங்கள், 28 டிசம்பர்" in ta_receipt and "Dec" not in ta_receipt


# --- Blocker 4: DB engine hide_parameters=True ---

def test_db_engine_hides_parameters_for_sqlite_and_postgres():
    _, sqlite_kw = _prepare_db_config("sqlite+aiosqlite:///./dev.db")
    _, pg_kw = _prepare_db_config("postgresql+asyncpg://u:p@127.0.0.1:5432/db")
    assert sqlite_kw["hide_parameters"] is True
    assert pg_kw["hide_parameters"] is True


# --- Issue #8: Openers, promise guard, STOP, wing/society & introduced names ---

def test_openers_promise_guard_stop_and_pii_extensions():
    s_ref = Shipment(
        tenant_key_hash="t", ndr_id="n", awb="a", brand="Wakefit", reason_code="CUSTOMER_REFUSED",
        courier_remark="Phone switched off, no answer at door", payment_mode="COD", cod_amount=399,
        customer_name="Asha", customer_phone="9876543210", preferred_language="en",
        address_line1="12 MG Road", address_city="Mumbai", address_pincode="400001",
        items_json=[{"name": "Kurta"}],
    )
    en_open, _ = build_opening_message(s_ref)
    assert "Phone switched off" not in en_open and "was refused." in en_open

    s_addr_hi = Shipment(
        tenant_key_hash="t", ndr_id="n2", awb="a2", brand="Wakefit", reason_code="ADDRESS_ISSUE",
        courier_remark="Incomplete English remark", payment_mode="COD", cod_amount=399,
        customer_name="Asha", customer_phone="9876543210", preferred_language="hi",
        address_line1="12 MG Road", address_city="Mumbai", address_pincode="400001",
        items_json=[{"name": "Kurta"}],
    )
    hi_open, _ = build_opening_message(s_addr_hi)
    assert "Incomplete English remark" not in hi_open and "पता अधूरा है" in hi_open

    # Promise guard catches new phrasings
    for bad in [
        "You will get ₹200 back",
        "We will get Rs 200 back to you",
        "Your money returned tomorrow",
        "We will reverse the amount",
        "We will pay you back",
        "आपको 200 रुपये वापस मिलेंगे",
        "உங்களுக்கு 200 ரூபாய் திருப்பித் தரப்படும்",
    ]:
        assert violates_no_promise_policy(bad) is True, bad

    # STOP deterministic phrase
    assert is_opt_out_message("stop kar do") is True

    # Wing + society & typed names differing from stored name
    masked_wing, ctx_w = mask_for_llm("B wing 1203 Lodha Palava, Mumbai 400612")
    assert "1203" not in masked_wing and "Lodha Palava" not in masked_wing
    assert "Lodha Palava" not in redact_for_logs("B wing 1203 Lodha Palava, Mumbai 400612")
    assert ctx_w.unit_map

    masked_name, _ = mask_for_llm("My name is Rohit Kulkarni, I am at home tomorrow")
    assert "Rohit" not in masked_name and "Kulkarni" not in masked_name
    assert "at home" in masked_name
    masked_hi_name, _ = mask_for_llm("मेरा नाम अमित शर्मा है")
    assert "अमित" not in masked_hi_name and "शर्मा" not in masked_hi_name


# --- Blockers #1, #2, #6 & clarify skip ---

@pytest.mark.asyncio
async def test_weekday_override_cross_city_slot_carryover_and_clarify_skip(sf):
    assert extract_city_from_text("I have moved to Pune, 411021") == "Pune"
    assert pincode_region_changed("400001", "411021") is True
    assert pincode_region_changed("400001", "400021") is False

    # Fallback address parser strips mid-sentence pincode and trailing slot sentences
    assert extract_address_parts(
        "New address: Flat 9, Lake View Apartments, Park Street, near HDFC Bank, 400013. Deliver tomorrow evening.",
        allow_freeform=True,
    ) == ("Flat 9, Lake View Apartments, Park Street", "HDFC Bank", "400013")
    assert extract_address_parts(
        "New address: Flat 9, Lake View Apartments, Park Street, 400013. Near HDFC Bank.",
        allow_freeform=True,
    ) == ("Flat 9, Lake View Apartments, Park Street", "HDFC Bank", "400013")
    assert extract_address_parts(
        "Flat 9, Lake View Apartments, Park Street, near HDFC Bank. Deliver tomorrow evening, 400013",
        allow_freeform=True,
    ) == ("Flat 9, Lake View Apartments, Park Street", "HDFC Bank", "400013")

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-WK"}).mock(return_value=httpx.Response(200, json={"items": [_ndr("DLV-WK")]}))
        mock.get("/v1/ndr", params={"awb": "DLV-CITY"}).mock(return_value=httpx.Response(200, json={"items": [_ndr("DLV-CITY", reason="ADDRESS_ISSUE")]}))
        mock.get("/v1/ndr", params={"awb": "DLV-FU"}).mock(return_value=httpx.Response(200, json={"items": [_ndr("DLV-FU", reason="ADDRESS_ISSUE")]}))
        mock.get("/v1/pincodes/411021").mock(return_value=httpx.Response(200, json={"valid": True, "serviceable": True}))
        mock.get("/v1/pincodes/400013").mock(return_value=httpx.Response(200, json={"valid": True, "serviceable": True}))
        addr_route = mock.post("/v1/shipments/DLV-CITY/address").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        mock.post("/v1/shipments/DLV-FU/address").mock(return_value=httpx.Response(200, json={"status": "ok"}))
        fu_re = mock.post("/v1/shipments/DLV-FU/reattempt").mock(return_value=httpx.Response(200, json={"status": "ok"}))

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop

        # 1. Weekday override + clarify with faq_topic=none skips Stage 2
        llm1 = _SeqLLM([
            AgentExtraction(intent="reattempt", language="en", explicit_date="2099-01-01", slot="morning"),
            AgentExtraction(intent="clarify", language="en", faq_topic="none"),
            AgentExtraction(intent="clarify", language="en", faq_topic="none"),
        ])
        orch1 = NDROrchestrator(tms_client=tms, llm_client=llm1)
        async with sf() as db:
            c1, _ = await orch1.start_conversation(db, awb="DLV-WK", tms_api_key="k1")
            r_wk = await orch1.handle_customer_message(db, conversation_id=c1.id, text="ok deliver tuesday morning")
            expected_tue = format_date_with_weekday(extract_weekday_date("tuesday") or "")
            assert expected_tue in r_wk[0]
            assert any("(" in d for d in llm1.extract_prompts[0]["valid_reattempt_dates_ist"])

            verb_before = llm1.verbalize_calls
            r_clar = await orch1.handle_customer_message(db, conversation_id=c1.id, text="hmm")
            assert llm1.verbalize_calls == verb_before  # skipped Stage 2!
            assert "reschedule" in r_clar[0].lower()

            # Mid-flow partial state clarify with faq_topic=none also skips Stage 2
            c1.pending_action_json = {
                "action": "address_update",
                "status": "needs_pincode",
                "line1": "Flat 9, Lake View Apartments",
                "landmark": "HDFC Bank",
                "pincode": None,
                "missing_fields": ["pincode"],
                "ready_to_write": False,
            }
            c1.status = "active"
            await db.commit()
            verb_before_mid = llm1.verbalize_calls
            r_mid = await orch1.handle_customer_message(db, conversation_id=c1.id, text="ok wait")
            assert llm1.verbalize_calls == verb_before_mid
            assert "pincode" in r_mid[0].lower()

        # 2. Cross-city address: asks for city when pincode region changes & no city given, then saves Pune
        llm2 = _SeqLLM([
            AgentExtraction(
                intent="address_update", language="en",
                address_line1="House 14, Green Park Society, Baner Road",
                address_landmark="Orchid Hotel",
                address_pincode="411021",
            ),
            AgentExtraction(intent="provide_slot", language="en", address_city="Pune"),
        ])
        orch2 = NDROrchestrator(tms_client=tms, llm_client=llm2)
        async with sf() as db:
            c2, _ = await orch2.start_conversation(db, awb="DLV-CITY", tms_api_key="k2")
            r_ask_city = await orch2.handle_customer_message(
                db, conversation_id=c2.id, text="House 14, Green Park Society, Baner Road, near Orchid Hotel, 411021"
            )
            assert "city" in r_ask_city[0].lower()
            r_pune = await orch2.handle_customer_message(db, conversation_id=c2.id, text="Pune")
            assert "Pune - 411021" in r_pune[0]
            await orch2.handle_customer_message(db, conversation_id=c2.id, text="Yes")
            assert json.loads(addr_route.calls[0].request.content)["city"] == "Pune"

        # 3. Address + slot carryover in one message (single write per confirm!)
        llm3 = _SeqLLM([
            AgentExtraction(
                intent="address_update", language="en",
                address_line1="Flat 9, Lake View Apartments, Park Street",
                address_landmark="HDFC Bank",
                address_pincode="400013",
                day_offset=1,
                slot="evening",
            ),
        ])
        orch3 = NDROrchestrator(tms_client=tms, llm_client=llm3)
        async with sf() as db:
            c3, _ = await orch3.start_conversation(db, awb="DLV-FU", tms_api_key="k3")
            r_prop = await orch3.handle_customer_message(
                db,
                conversation_id=c3.id,
                text="New address: Flat 9, Lake View Apartments, Park Street, near HDFC Bank, 400013. Deliver tomorrow evening.",
            )
            assert "400013" in r_prop[0]
            assert fu_re.call_count == 0
            r_addr_ok = await orch3.handle_customer_message(db, conversation_id=c3.id, text="Yes")
            assert "schedule delivery" in r_addr_ok[0].lower() and fu_re.call_count == 0
            r_re_ok = await orch3.handle_customer_message(db, conversation_id=c3.id, text="Yes")
            assert "rescheduled" in r_re_ok[0].lower() and fu_re.call_count == 1

        await tms.aclose()


# --- Blocker #3 + stale pending sweep + malformed-only page ---

@pytest.mark.asyncio
async def test_tms_outage_friendly_pending_message_failure_event_and_sweep_receipt(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-OUTAGE"}).mock(return_value=httpx.Response(200, json={"items": [_ndr("DLV-OUTAGE")]}))
        re_route = mock.post("/v1/shipments/DLV-OUTAGE/reattempt").mock(return_value=httpx.Response(500, json={"err": "boom"}))
        # Malformed-only page 1 followed by valid page 2
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(200, json={"items": ["bad"], "next_page": 2})
        )
        mock.get("/v1/ndr", params={"status": "open", "page": "2", "per_page": "50"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-P2")], "next_page": None})
        )

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600, max_retries=2)
        tms._sleep_backoff = _noop
        llm = _SeqLLM([AgentExtraction(intent="reattempt", language="en", day_offset=1, slot="evening")])
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        # Malformed-only page continues to page 2
        sync_res = await sync_open_ndrs(tms, orch, api_key="k-pg", start_page=1, max_pages=3, session_factory=sf)
        assert sync_res["ingested"] == 1

        async with sf() as db:
            c, _ = await orch.start_conversation(db, awb="DLV-OUTAGE", tms_api_key="k-out")
            await orch.handle_customer_message(db, conversation_id=c.id, text="tomorrow evening")
            # Confirm during TMS 500 outage -> friendly pending reply (NO 502/503 crash!)
            r_pend = await orch.handle_customer_message(db, conversation_id=c.id, text="Yes")
            assert "confirming it with the courier" in r_pend[0].lower()
            fail_ev = (await db.execute(select(TimelineEvent).where(TimelineEvent.event_type == "tms_write_failed"))).scalar_one()
            assert fail_ev is not None

            # Simulate crash leaving row stuck in 'pending' beyond stale threshold
            ob = (await db.execute(select(TmsOutbox).where(TmsOutbox.awb == "DLV-OUTAGE"))).scalar_one()
            ob.status = "pending"
            ob.updated_at = datetime.now(UTC) - timedelta(minutes=5)
            await db.commit()

        # TMS recovers -> sweep retries stale pending row AND sends confirmation receipt message!
        re_route.mock(return_value=httpx.Response(200, json={"status": "ok"}))
        sweep = await retry_failed_outbox_writes(tms, session_factory=sf)
        assert sweep["succeeded"] == 1
        async with sf() as db:
            msgs = (await db.execute(select(Message).where(Message.sender == "agent").order_by(Message.created_at.asc()))).scalars().all()
            assert any(m.metadata_json.get("stage_used") == "outbox_retry_receipt" and "rescheduled" in m.text.lower() for m in msgs)

        # Recovered address_update preserves queued followup_reattempt instead of clearing pending state
        mock.get("/v1/ndr", params={"awb": "DLV-OUT-FU"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-OUT-FU", reason="ADDRESS_ISSUE")]})
        )
        mock.get("/v1/pincodes/400013").mock(
            return_value=httpx.Response(200, json={"valid": True, "serviceable": True})
        )
        addr_out_route = mock.post("/v1/shipments/DLV-OUT-FU/address").mock(
            return_value=httpx.Response(500, json={"err": "temp"})
        )
        llm_fu = _SeqLLM([
            AgentExtraction(
                intent="address_update",
                language="en",
                address_line1="Flat 9, Lake View Apartments, Park Street",
                address_landmark="HDFC Bank",
                address_pincode="400013",
                day_offset=1,
                slot="evening",
            )
        ])
        orch_fu = NDROrchestrator(tms_client=tms, llm_client=llm_fu)
        async with sf() as db:
            c_fu, _ = await orch_fu.start_conversation(db, awb="DLV-OUT-FU", tms_api_key="k-out-fu")
            c_fu_id = c_fu.id
            await orch_fu.handle_customer_message(
                db,
                conversation_id=c_fu_id,
                text="Flat 9, Lake View Apartments, Park Street, near HDFC Bank, 400013. Deliver tomorrow evening.",
            )
            r_fu_pend = await orch_fu.handle_customer_message(db, conversation_id=c_fu_id, text="Yes")
            assert "confirming it with the courier" in r_fu_pend[0].lower()

        addr_out_route.mock(return_value=httpx.Response(200, json={"status": "ok"}))
        sweep_fu = await retry_failed_outbox_writes(tms, session_factory=sf)
        assert sweep_fu["succeeded"] == 1
        async with sf() as db:
            c_after = (await db.execute(select(Conversation).where(Conversation.id == c_fu_id))).scalar_one()
            assert c_after.status == "awaiting_confirmation"
            assert c_after.pending_action_json["action"] == "reattempt"
            assert c_after.pending_action_json["ready_to_write"] is True
            fu_msgs = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == c_fu_id, Message.sender == "agent")
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            assert any(
                m.metadata_json.get("stage_used") == "outbox_retry_receipt"
                and "schedule delivery" in m.text.lower()
                for m in fu_msgs
            )

        await tms.aclose()


# --- Issue #5: Per-conversation lock + STOP/takeover during in-flight LLM ---

@pytest.mark.asyncio
async def test_concurrent_yes_and_stop_during_llm_never_race(sf):
    entered = asyncio.Event()
    release = asyncio.Event()

    class _BlockingLLM:
        OVERALL_DEADLINE_SECONDS = 15.0

        async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
            entered.set()
            await release.wait()
            return AgentExtraction(intent="reattempt", language="en", day_offset=1, slot="evening"), {
                "stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 5, "cost_inr": 0.0
            }

        async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
            return VerbalizedReply(reply_text="Please review below:"), {
                "stage": "verbalize", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 5, "cost_inr": 0.0
            }

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-RACE1"}).mock(return_value=httpx.Response(200, json={"items": [_ndr("DLV-RACE1")]}))
        mock.get("/v1/ndr", params={"awb": "DLV-RACE2"}).mock(return_value=httpx.Response(200, json={"items": [_ndr("DLV-RACE2")]}))
        mock.post("/v1/shipments/DLV-RACE1/opt-out").mock(return_value=httpx.Response(200, json={"opted_out": True}))
        re_route = mock.post("/v1/shipments/DLV-RACE2/reattempt").mock(return_value=httpx.Response(200, json={"status": "ok"}))

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        orch = NDROrchestrator(tms_client=tms, llm_client=_BlockingLLM())

        # 1. STOP sent while LLM is in flight opts out immediately AND drops in-flight proposal
        async with sf() as db:
            c1, _ = await orch.start_conversation(db, awb="DLV-RACE1", tms_api_key="k-r1")
            c1_id = c1.id

        async def _slow_msg():
            async with sf() as db:
                return await orch.handle_customer_message(db, conversation_id=c1_id, text="tomorrow evening")

        async def _send_stop():
            await entered.wait()
            async with sf() as db:
                res = await orch.handle_customer_message(db, conversation_id=c1_id, text="STOP")
            release.set()
            return res

        slow_res, stop_res = await asyncio.gather(_slow_msg(), _send_stop())
        assert slow_res == []  # dropped!
        assert len(stop_res) == 1
        async with sf() as db:
            c1_after = (await db.execute(select(Conversation).where(Conversation.id == c1_id))).scalar_one()
            assert c1_after.opted_out is True and c1_after.status == "opted_out"

        # 2. Two simultaneous "yes" messages produce 1 booking and zero errors
        async with sf() as db:
            c2, _ = await orch.start_conversation(db, awb="DLV-RACE2", tms_api_key="k-r2")
            c2.pending_action_json = {"action": "reattempt", "status": "ready", "date": "2026-12-28", "slot": "evening", "ready_to_write": True}
            c2.status = "awaiting_confirmation"
            await db.commit()
            c2_id = c2.id

        async def _yes():
            async with sf() as db:
                return await orch.handle_customer_message(db, conversation_id=c2_id, text="yes")

        y1, y2 = await asyncio.gather(_yes(), _yes())
        assert re_route.call_count == 1
        assert len(y1) == 1 or len(y2) == 1
        await tms.aclose()


# --- Issue #7: Admin-only include_eval tenant filter ---

@pytest.mark.asyncio
async def test_admin_only_include_eval_filter(sf, monkeypatch):
    monkeypatch.setenv("TMS_API_KEY", "main-key")
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    monkeypatch.setenv("OPS_ADMIN_PASSWORD", "TestAdminPassword!2026")
    monkeypatch.setenv("OPS_USERS_JSON", json.dumps([
        {"email": "agent@dellivery.in", "password": "AgentPassword!2026", "name": "Agent", "role": "ops_agent"}
    ]))
    get_settings.cache_clear()

    async with sf() as db:
        db.add_all([
            Shipment(
                tenant_key_hash=hash_api_key("main-key"), ndr_id="N1", awb="MAIN-1", brand="Wakefit",
                reason_code="ADDRESS_ISSUE", customer_name="Main Cust", customer_phone="9876543210",
                address_line1="1 Main", address_city="Mumbai", address_pincode="400001", resolution_status="active",
            ),
            Shipment(
                tenant_key_hash=hash_api_key("eval-key"), ndr_id="N2", awb="EVAL-1", brand="Wakefit",
                reason_code="ADDRESS_ISSUE", customer_name="Eval Cust", customer_phone="9876543211",
                address_line1="2 Eval", address_city="Pune", address_pincode="411021", resolution_status="active",
            ),
        ])
        await db.commit()

    app = FastAPI()
    app.include_router(ops_router)

    async def _override_db():
        async with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login_body = (
            await client.post(
                "/api/ops/auth/login",
                json={"email": "test@dellivery.com", "password": "TestAdminPassword!2026"},
            )
        ).json()
        assert login_body["user"]["eval_hooks_enabled"] is True
        admin_tok = login_body["access_token"]
        agent_tok = (await client.post("/api/ops/auth/login", json={"email": "agent@dellivery.in", "password": "AgentPassword!2026"})).json()["access_token"]
        admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
        agent_hdr = {"Authorization": f"Bearer {agent_tok}"}

        assert (await client.get("/api/ops/auth/me", headers=admin_hdr)).json()["eval_hooks_enabled"] is True
        # Default stays tenant-isolated
        r_def = await client.get("/api/ops/shipments", headers=admin_hdr)
        assert r_def.json()["total_matching"] == 1 and r_def.json()["items"][0]["awb"] == "MAIN-1"
        # Agent blocked from include_eval
        assert (await client.get("/api/ops/shipments?include_eval=true", headers=agent_hdr)).status_code == 403
        # Admin sees both when enabled
        r_all = await client.get("/api/ops/shipments?include_eval=true", headers=admin_hdr)
        assert r_all.json()["total_matching"] == 2
        assert (await client.get("/api/ops/shipments/EVAL-1?include_eval=true", headers=admin_hdr)).status_code == 200

    get_settings.cache_clear()
