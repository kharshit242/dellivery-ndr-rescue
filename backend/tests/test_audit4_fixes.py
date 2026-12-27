from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
import respx
from app.config import Settings
from app.db.models import Base, BrandConfig, Conversation, Message, Shipment, TimelineEvent, TmsOutbox
from app.services.llm_client import AgentExtraction, LLMClient, VerbalizedReply
from app.services.ndr_schema import parse_ndr_payload
from app.services.orchestrator import NDROrchestrator
from app.services.orchestrator_templates import (
    already_booked_reply,
    confirm_reattempt_summary,
    format_date_with_weekday,
    pick_date_slot_reply,
)
from app.services.poller import retry_failed_outbox_writes, sync_open_ndrs
from app.services.safety import mask_for_llm, redact_for_logs
from app.services.security import validate_production_security
from app.services.tms_client import TMSClient, hash_api_key
from app.services.validators import detect_language, has_english_only_lead_in, verify_script_match
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def sf():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", hide_parameters=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _ndr(awb: str = "DLV-A4-1", reason: str = "CUSTOMER_NOT_REACHABLE", lang: str = "en"):
    return {
        "ndr_id": f"NDR-{awb}",
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": reason,
        "courier_remark": "Delivery failed",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 399,
        "customer": {"name": "Asha Rao", "phone": "9876543210", "preferred_language": lang},
        "address": {"line1": "12 Old Street", "city": "Mumbai", "pincode": "400001"},
        "items": [{"sku": "S1", "name": "Kurta", "qty": 1}],
    }


class _SeqLLM:
    OVERALL_DEADLINE_SECONDS = 15.0

    def __init__(self, extractions: list[AgentExtraction], verbalizations: list[VerbalizedReply] | None = None):
        self.extractions = iter(extractions)
        self.verbalizations = iter(verbalizations or [])

    async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        return next(self.extractions), {
            "stage": "extract",
            "provider": "mock",
            "model": "mock",
            "input_tokens": 5,
            "output_tokens": 5,
            "cost_inr": 0.0,
        }

    async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        return next(self.verbalizations, VerbalizedReply(reply_text="Please double-check your details below:")), {
            "stage": "verbalize",
            "provider": "mock",
            "model": "mock",
            "input_tokens": 5,
            "output_tokens": 5,
            "cost_inr": 0.0,
        }


# --- P0: Abusive customer receives polite reply and closure persists across a brand-new DB session ---

@pytest.mark.asyncio
async def test_p0_close_politely_persists_reply_status_and_event_in_fresh_session(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-ABUSE"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-ABUSE")]})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM([AgentExtraction(intent="close_politely", language="en")])
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            conv, _ = await orch.start_conversation(db, awb="DLV-ABUSE", tms_api_key="k-abuse")
            conv_id = conv.id
            ship_id = conv.shipment_id

        # Separate session sends the abusive message (mimics real HTTP request session)
        async with sf() as req_db:
            replies = await orch.handle_customer_message(
                req_db, conversation_id=conv_id, text="You people are useless idiots, stop wasting my time"
            )
            assert len(replies) == 1
            assert "support@dellivery.in" in replies[0]

        # Fresh session verifies durability (catches rollback bugs!)
        async with sf() as check_db:
            fresh_conv = (await check_db.execute(select(Conversation).where(Conversation.id == conv_id))).scalar_one()
            fresh_ship = (await check_db.execute(select(Shipment).where(Shipment.id == ship_id))).scalar_one()
            events = (
                await check_db.execute(
                    select(TimelineEvent.event_type).where(TimelineEvent.shipment_id == ship_id)
                )
            ).scalars().all()
            agent_msgs = (
                await check_db.execute(
                    select(Message.text).where(Message.conversation_id == conv_id, Message.sender == "agent")
                )
            ).scalars().all()

            assert fresh_conv.status == "closed_abuse"
            assert fresh_ship.resolution_status == "escalated"
            assert "escalated_abuse" in events
            assert "agent_replied" in events
            assert any("support@dellivery.in" in m for m in agent_msgs)

        # Follow-up message after abuse closure must receive zero reply
        async with sf() as req_db2:
            after = await orch.handle_customer_message(
                req_db2, conversation_id=conv_id, text="Deliver tomorrow morning"
            )
            assert after == []

        await tms.aclose()


# --- P1: LLM per-provider timeout leaves backup fair share of 15s budget ---

def test_p1_llm_per_provider_timeout_shares_deadline():
    assert LLMClient.OVERALL_DEADLINE_SECONDS == 15.0
    assert LLMClient.PER_PROVIDER_TIMEOUT_SECONDS <= 7.5


# --- P1: Address/prepaid update offers re-attempt and does NOT mark rescued until re-attempt is booked ---

@pytest.mark.asyncio
async def test_p1_address_and_prepaid_offer_reattempt_before_rescued(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-PRE"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-PRE", reason="COD_NOT_READY")]})
        )
        mock.post("/v1/shipments/DLV-PRE/payment-mode").mock(
            return_value=httpx.Response(200, json={"payment_link": "https://pay.example/pre"})
        )
        mock.post("/v1/shipments/DLV-PRE/reattempt").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM([
            AgentExtraction(intent="prepaid", language="en"),
            AgentExtraction(intent="reattempt", language="en", day_offset=1, slot="evening"),
        ])
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            conv, _ = await orch.start_conversation(db, awb="DLV-PRE", tms_api_key="k-pre")
            conv_id, ship_id = conv.id, conv.shipment_id

        async with sf() as db:
            await orch.handle_customer_message(db, conversation_id=conv_id, text="Send payment link")
        async with sf() as db:
            r_pre = await orch.handle_customer_message(db, conversation_id=conv_id, text="Yes")
            assert "https://pay.example/pre" in r_pre[0]
            assert "delivery date" in r_pre[0].lower()

        async with sf() as check_db:
            ship = (await check_db.execute(select(Shipment).where(Shipment.id == ship_id))).scalar_one()
            c = (await check_db.execute(select(Conversation).where(Conversation.id == conv_id))).scalar_one()
            assert ship.payment_mode == "PREPAID"
            assert ship.resolution_status == "active"
            assert c.status == "active"
            assert c.pending_action_json["status"] == "collecting_reattempt"

        # Now book the re-attempt -> status transitions to rescued
        async with sf() as db:
            r_prop = await orch.handle_customer_message(db, conversation_id=conv_id, text="tomorrow evening")
            assert "evening" in r_prop[0].lower()
        async with sf() as db:
            r_done = await orch.handle_customer_message(db, conversation_id=conv_id, text="Yes")
            assert "rescheduled" in r_done[0].lower()

        async with sf() as check_db:
            ship = (await check_db.execute(select(Shipment).where(Shipment.id == ship_id))).scalar_one()
            assert ship.resolution_status == "rescued"
            assert ship.final_action == "reattempt"
            events = (
                await check_db.execute(
                    select(TimelineEvent.event_type).where(TimelineEvent.shipment_id == ship_id)
                )
            ).scalars().all()
            assert "action_proposed" in events
            assert "agent_replied" in events

        await tms.aclose()


# --- P1: Third-party names, floor, comma-society, and South Indian street masking ---

def test_p1_pii_masking_third_party_names_floor_and_salai():
    probes = [
        ("Give it to my wife Sunita tomorrow", ["Sunita"]),
        ("C/o Ramesh Gupta, 12 Main", ["Ramesh", "Gupta"]),
        ("Mr Iyer, 3rd floor, Lake View", ["Iyer", "3rd floor", "Lake View"]),
        ("14/2 Rajaji Salai, Chennai", ["14/2 Rajaji Salai", "Rajaji Salai"]),
        ("5 Gandhi Veedhi, Madurai", ["5 Gandhi Veedhi", "Gandhi Veedhi"]),
    ]
    for raw, forbidden in probes:
        masked, ctx = mask_for_llm(raw)
        redacted = redact_for_logs(raw)
        for token in forbidden:
            assert token not in masked, f"LLM leak of {token!r} in {masked!r} (from {raw!r})"
            assert token not in redacted, f"Log leak of {token!r} in {redacted!r} (from {raw!r})"
        if "3rd floor" in raw:
            restored = ctx.restore(masked)
            assert restored is not None and "3rd floor" in restored and "Lake View" in restored

    # Public landmark with honorific should NOT be masked
    lm_masked, _ = mask_for_llm("near Dr. Ambedkar statue, Pune")
    assert "Dr. Ambedkar" in lm_masked


# --- P2: Malformed NDR logging never prints raw customer data ---

@pytest.mark.asyncio
async def test_p2_malformed_ndr_logs_hide_customer_data(sf, caplog):
    bad_ndr = {
        "ndr_id": "NDR-BAD",
        "awb": "DLV-BAD",
        "attempt_no": "Asha Rao 9876543210",
        "customer": {"name": "Asha Rao", "phone": "9876543210"},
    }
    with pytest.raises(ValidationError) as exc_info:
        parse_ndr_payload(bad_ndr)
    assert "Asha Rao" not in str(exc_info.value)
    assert "9876543210" not in str(exc_info.value)

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={"items": ["Asha Rao 9876543210 raw text", bad_ndr], "next_page": None},
            )
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        orch = NDROrchestrator(tms_client=tms, llm_client=_SeqLLM([]))
        with caplog.at_level(logging.WARNING):
            res = await sync_open_ndrs(tms, orch, api_key="k-log", start_page=1, max_pages=1, session_factory=sf)
        assert res["ingested"] == 0
        assert res["skipped"] == 1
        assert "Asha Rao" not in caplog.text
        assert "9876543210" not in caplog.text
        await tms.aclose()


# --- P2: Short Latin replies & STOP preserve prior language; Hinglish English-lead-in rejected ---

@pytest.mark.asyncio
async def test_p2_language_persistence_stop_hinglish_lead_in_and_localized_dates(sf):
    assert detect_language("Bengaluru", fallback="hinglish") == "hinglish"
    assert detect_language("Pune", fallback="hi") == "hi"
    assert detect_language("STOP", fallback="hi") == "hi"
    assert detect_language("STOP", fallback="ta") == "ta"
    assert detect_language("please stop", fallback="hi") == "hi"
    assert detect_language("message band karo", fallback="en") == "hinglish"
    assert detect_language("Yes", fallback="ta") == "ta"

    assert has_english_only_lead_in("Sincere apologies for the inconvenience. Yeh pincode galat hai.") is True
    assert has_english_only_lead_in("Maafi chahte hain, yeh pincode galat hai.") is False

    assert format_date_with_weekday("2026-12-28", "hi") == "सोम, 28 दिसंबर"
    assert format_date_with_weekday("2026-12-28", "ta") == "திங்கள், 28 டிசம்பர்"
    assert "सोम, 28 दिसंबर" in confirm_reattempt_summary("2026-12-28", "evening", False, "hi")[0]
    assert "திங்கள், 28 டிசம்பர்" in pick_date_slot_reply([date(2026, 12, 28)], "ta")
    assert "सोम, 28 दिसंबर" in already_booked_reply("reattempt", "Wakefit", "hi", date_iso="2026-12-28", slot="morning")

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-STOP-TA"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-STOP-TA", lang="ta")]})
        )
        mock.post("/v1/shipments/DLV-STOP-TA/opt-out").mock(
            return_value=httpx.Response(200, json={"opted_out": True})
        )
        mock.get("/v1/ndr", params={"awb": "DLV-HL"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-HL", lang="hinglish")]})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM(
            [AgentExtraction(intent="redirect", language="hinglish")],
            [VerbalizedReply(reply_text="Sincere apologies for the inconvenience. Kripya delivery slot batayein.")],
        )
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            c_ta, _ = await orch.start_conversation(db, awb="DLV-STOP-TA", tms_api_key="k-ta")
            r_stop = await orch.handle_customer_message(db, conversation_id=c_ta.id, text="STOP")
            assert "நீக்கப்பட்டுவிட்டீர்கள்" in r_stop[0]

            c_hl, _ = await orch.start_conversation(db, awb="DLV-HL", tms_api_key="k-hl")
            r_hl = await orch.handle_customer_message(db, conversation_id=c_hl.id, text="kal match kaun jeeta")
            assert "Sincere apologies" not in r_hl[0]
            assert "Aap delivery ke saath" in r_hl[0]

        await tms.aclose()


# --- P2: Second "Yes" after booking returns already-booked message instead of generic menu ---

@pytest.mark.asyncio
async def test_p2_second_yes_returns_already_booked_reply(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-YES2"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-YES2")]})
        )
        re_route = mock.post("/v1/shipments/DLV-YES2/reattempt").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM([AgentExtraction(intent="reattempt", language="en", explicit_date="2026-12-28", slot="morning")])
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            conv, _ = await orch.start_conversation(db, awb="DLV-YES2", tms_api_key="k-y2")
            conv_id = conv.id
            conv.pending_action_json = {
                "action": "reattempt",
                "status": "ready",
                "date": "2026-12-28",
                "slot": "morning",
                "ready_to_write": True,
            }
            conv.status = "awaiting_confirmation"
            await db.commit()

        async with sf() as db:
            r1 = await orch.handle_customer_message(db, conversation_id=conv_id, text="Yes")
            assert "rescheduled" in r1[0].lower()
        async with sf() as db:
            r2 = await orch.handle_customer_message(db, conversation_id=conv_id, text="Yes")
            assert "already booked for Mon, 28 Dec (morning)" in r2[0]
            assert "How would you like to proceed" not in r2[0]
        assert re_route.call_count == 1
        async with sf() as check_db:
            ob_count = len((await check_db.execute(select(TmsOutbox).where(TmsOutbox.awb == "DLV-YES2"))).scalars().all())
            assert ob_count == 1
        await tms.aclose()


# --- P2: Old rotated default password remains rejected in production ---

def test_p2_reviewer_default_present_and_old_default_rejected():
    cfg_default = Settings(_env_file=None)
    assert cfg_default.ops_admin_email == "test@dellivery.com"
    assert cfg_default.ops_admin_password == "Oc6dsF89z7MxI_56yr4bfc47"

    with pytest.raises(RuntimeError, match="OPS_ADMIN_PASSWORD"):
        validate_production_security(
            Settings(
                _env_file=None,
                environment="production",
                app_secret_key="x" * 40,
                ops_admin_password="DelliveryOps@2026",
                tms_webhook_secret="w" * 24,
            )
        )


# --- Gap 1: Hinglish English-only lead-in guard also runs on confirmation turns ---

@pytest.mark.asyncio
async def test_gap1_hinglish_confirmation_turn_rejects_english_lead_in(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-HL-CONF"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-HL-CONF", lang="hinglish")]})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM(
            [AgentExtraction(intent="reattempt", language="hinglish", day_offset=1, slot="evening")],
            [VerbalizedReply(reply_text="We are very sorry for the trouble you experienced with your delivery.")],
        )
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            conv, _ = await orch.start_conversation(db, awb="DLV-HL-CONF", tms_api_key="k-hl-conf")
            conv_id = conv.id
        async with sf() as db:
            replies = await orch.handle_customer_message(
                db, conversation_id=conv_id, text="kal shaam ko bhej do"
            )
        assert "We are very sorry" not in replies[0]
        assert "Kripya apna naya delivery slot neeche check karein" in replies[0]
        async with sf() as check_db:
            msg = (
                await check_db.execute(
                    select(Message)
                    .where(Message.conversation_id == conv_id, Message.sender == "agent")
                    .order_by(Message.created_at.desc())
                    .limit(1)
                )
            ).scalar_one()
            assert msg.metadata_json["verbalizer_fallback_reason"] == "english_lead_in"
        await tms.aclose()


# --- Gap 2: Poller outbox retry respects brand allowed_actions for re-attempt follow-ups ---

@pytest.mark.asyncio
async def test_gap2_outbox_retry_skips_reattempt_followup_when_brand_disables_reattempt(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.post("/v1/shipments/DLV-NO-RE1/address").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        mock.post("/v1/shipments/DLV-NO-RE2/payment-mode").mock(
            return_value=httpx.Response(200, json={"payment_link": "https://pay.example/no-re"})
        )
        t_hash = hash_api_key("k-nore")
        stale_ts = datetime.now(UTC) - timedelta(minutes=5)
        async with sf() as db:
            db.add(
                BrandConfig(
                    brand_name="NoReattemptBrand",
                    tone="warm_professional",
                    allowed_actions=["address_update", "prepaid"],
                    supported_languages=["en"],
                    support_contact="support@nore.in",
                )
            )
            s1 = Shipment(
                tenant_key_hash=t_hash, ndr_id="N-NR1", awb="DLV-NO-RE1", brand="NoReattemptBrand",
                reason_code="ADDRESS_ISSUE", customer_name="Asha", customer_phone="9876543210",
                address_line1="12 Old", address_city="Mumbai", address_pincode="400001", resolution_status="active",
            )
            s2 = Shipment(
                tenant_key_hash=t_hash, ndr_id="N-NR2", awb="DLV-NO-RE2", brand="NoReattemptBrand",
                reason_code="COD_NOT_READY", customer_name="Asha", customer_phone="9876543210",
                address_line1="12 Old", address_city="Mumbai", address_pincode="400001", resolution_status="active",
            )
            db.add_all([s1, s2])
            await db.flush()
            c1 = Conversation(
                shipment_id=s1.id, awb=s1.awb, tenant_key_hash=t_hash, tms_api_key="k-nore",
                status="awaiting_confirmation", detected_language="en",
                pending_action_json={
                    "action": "address_update",
                    "followup_reattempt": {"date": "2026-12-29", "slot": "evening", "sunday_shifted": False},
                },
            )
            c2 = Conversation(
                shipment_id=s2.id, awb=s2.awb, tenant_key_hash=t_hash, tms_api_key="k-nore",
                status="awaiting_confirmation", detected_language="en",
                pending_action_json={"action": "prepaid"},
            )
            db.add_all([c1, c2])
            db.add_all([
                TmsOutbox(
                    idempotency_key="k-nr-1", tenant_key_hash=t_hash, awb=s1.awb,
                    action_type="address_update", endpoint="/v1/shipments/DLV-NO-RE1/address",
                    request_payload={"line1": "Flat 9", "landmark": "SBI", "city": "Mumbai", "pincode": "400013"},
                    status="failed", attempts=1, updated_at=stale_ts,
                ),
                TmsOutbox(
                    idempotency_key="k-nr-2", tenant_key_hash=t_hash, awb=s2.awb,
                    action_type="prepaid", endpoint="/v1/shipments/DLV-NO-RE2/payment-mode",
                    request_payload={"mode": "prepaid"},
                    status="failed", attempts=1, updated_at=stale_ts,
                ),
            ])
            await db.commit()
            c1_id, c2_id = c1.id, c2.id

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        res = await retry_failed_outbox_writes(tms, session_factory=sf)
        assert res["succeeded"] == 2

        async with sf() as check_db:
            for cid in (c1_id, c2_id):
                c_after = (await check_db.execute(select(Conversation).where(Conversation.id == cid))).scalar_one()
                assert c_after.pending_action_json is None
                assert c_after.status == "active"
                msg = (
                    await check_db.execute(select(Message).where(Message.conversation_id == cid, Message.sender == "agent"))
                ).scalar_one()
                assert "schedule delivery" not in msg.text.lower()
                assert "which delivery date" not in msg.text.lower()
        await tms.aclose()


# --- Audit 5 P1: Angry refusals with explicit refusal/return/cancel route to RTO ---

@pytest.mark.asyncio
async def test_audit5_p1_angry_refusals_route_to_rto_not_close_politely(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        for awb in ("DLV-AR1", "DLV-AR2", "DLV-PURE"):
            mock.get("/v1/ndr", params={"awb": awb}).mock(
                return_value=httpx.Response(200, json={"items": [_ndr(awb, reason="CUSTOMER_REFUSED")]})
            )
        rto1 = mock.post("/v1/shipments/DLV-AR1/rto").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM([
            AgentExtraction(intent="close_politely", language="en"),
            AgentExtraction(intent="close_politely", language="en"),
            AgentExtraction(intent="close_politely", language="en"),
        ])
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            c1, _ = await orch.start_conversation(db, awb="DLV-AR1", tms_api_key="k-ar")
            c2, _ = await orch.start_conversation(db, awb="DLV-AR2", tms_api_key="k-ar")
            c3, _ = await orch.start_conversation(db, awb="DLV-PURE", tms_api_key="k-ar")
            c1_id, c2_id, c3_id = c1.id, c2.id, c3.id

        async with sf() as db:
            r1 = await orch.handle_customer_message(
                db, conversation_id=c1_id, text="Fuck off, I refuse this order, send it back"
            )
            assert "cancel delivery and return shipment" in r1[0].lower()
        async with sf() as db:
            r1_confirm = await orch.handle_customer_message(db, conversation_id=c1_id, text="Yes")
            assert "marked for return" in r1_confirm[0].lower()
        assert rto1.call_count == 1

        async with sf() as db:
            r2 = await orch.handle_customer_message(
                db, conversation_id=c2_id, text="I don't want your damn parcel, take it back!"
            )
            assert "cancel delivery and return shipment" in r2[0].lower()

        async with sf() as db:
            r3 = await orch.handle_customer_message(
                db, conversation_id=c3_id, text="You people are useless idiots, stop wasting my time"
            )
            assert "support@dellivery.in" in r3[0]
        async with sf() as check_db:
            c3_after = (await check_db.execute(select(Conversation).where(Conversation.id == c3_id))).scalar_one()
            assert c3_after.status == "closed_abuse"
        await tms.aclose()


# --- Audit 5 P1: Stray foreign letters rejected in Tamil/Hindi/EN/Hinglish ---

@pytest.mark.asyncio
async def test_audit5_p1_strict_script_match_rejects_stray_foreign_letters(sf):
    assert verify_script_match("கீழにある விவரங்களைச் சரிபார்க்கவும்.", "ta") is False
    assert verify_script_match("இந்தச் சிரமத்திற்கு മലയാ", "ta") is False
    assert verify_script_match("இந்தச் சிரமத்திற்கு မြန်မာ", "ta") is False
    assert verify_script_match("உங்கள் Wakefit ஆர்டர் (Kurta, COD ₹399) — திங்கள், 28 டிசம்பர்", "ta") is True
    assert verify_script_match("कृपया Wakefit ऑर्डर की जांच करेंにある", "hi") is False
    assert verify_script_match("कृपया Wakefit ऑर्डर (COD ₹399) जांचें।", "hi") is True
    assert verify_script_match("Hello Wakefit இருக்க", "en") is False

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-TA-SCRIPT"}).mock(
            return_value=httpx.Response(200, json={"items": [_ndr("DLV-TA-SCRIPT", lang="ta")]})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM(
            [AgentExtraction(intent="reattempt", language="ta", day_offset=1, slot="evening")],
            [VerbalizedReply(reply_text="இந்தச் சிரமத்திற்கு வருந்துகிறோம். கீழにある:")],
        )
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)
        async with sf() as db:
            c, _ = await orch.start_conversation(db, awb="DLV-TA-SCRIPT", tms_api_key="k-ta")
            replies = await orch.handle_customer_message(db, conversation_id=c.id, text="நாளை மாலை டெலிவரி செய்யவும்")
        assert "にある" not in replies[0]
        assert "கீழே உள்ள டெலிவரி நேரத்தைச் சரிபார்க்கவும்" in replies[0]
        await tms.aclose()


# --- Audit 5 P2: Restarting a closed_abuse or booked chat does NOT send a fresh opener ---

@pytest.mark.asyncio
async def test_audit5_p2_restart_finished_chat_does_not_send_opener(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        for awb in ("DLV-RST-ABUSE", "DLV-RST-BOOK"):
            mock.get("/v1/ndr", params={"awb": awb}).mock(
                return_value=httpx.Response(200, json={"items": [_ndr(awb)]})
            )
        mock.post("/v1/shipments/DLV-RST-BOOK/reattempt").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        llm = _SeqLLM([AgentExtraction(intent="close_politely", language="en")])
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)

        async with sf() as db:
            c_ab, _ = await orch.start_conversation(db, awb="DLV-RST-ABUSE", tms_api_key="k-rst")
            ab_id = c_ab.id
        async with sf() as db:
            await orch.handle_customer_message(db, conversation_id=ab_id, text="You are useless idiots")
        async with sf() as db:
            re_ab, ab_replies = await orch.start_conversation(db, awb="DLV-RST-ABUSE", tms_api_key="k-rst")
            assert re_ab.id == ab_id
            assert ab_replies == []

        async with sf() as db:
            c_bk, _ = await orch.start_conversation(db, awb="DLV-RST-BOOK", tms_api_key="k-rst")
            bk_id = c_bk.id
            c_bk.pending_action_json = {
                "action": "reattempt", "status": "ready", "date": "2026-12-28", "slot": "evening", "ready_to_write": True
            }
            c_bk.status = "awaiting_confirmation"
            await db.commit()
        async with sf() as db:
            await orch.handle_customer_message(db, conversation_id=bk_id, text="Yes")
        async with sf() as db:
            re_bk, bk_replies = await orch.start_conversation(db, awb="DLV-RST-BOOK", tms_api_key="k-rst")
            assert re_bk.id == bk_id
            assert len(bk_replies) == 1
            assert "already booked for Mon, 28 Dec (evening)" in bk_replies[0]
            assert "couldn't reach you" not in bk_replies[0]
        await tms.aclose()


# --- Audit 5 P2: Word-spelled phone numbers and bare Sector/Phase masking ---

def test_audit5_p2_spelled_phone_numbers_and_sector_masking():
    phone_probes = [
        ("Call nau aath saat 6543210 tomorrow", "6543210"),
        ("nine eight seven six five four three two one zero", "nine eight"),
        ("double nine eight seven six 54321", "54321"),
        ("नौ आठ सात 6543210 पर कॉल करें", "6543210"),
        ("ஒன்பது எட்டு ஏழு 6543210", "6543210"),
    ]
    for raw, needle in phone_probes:
        masked, _ = mask_for_llm(raw)
        redacted = redact_for_logs(raw)
        assert needle not in masked and "[REDACTED_PHONE]" in masked, f"LLM leak in {masked!r}"
        assert needle not in redacted and "[REDACTED_PHONE]" in redacted, f"Log leak in {redacted!r}"

    # Normal Hinglish sentence with 'do' must NOT be treated as a phone number
    normal_masked, _ = mask_for_llm("kal subah bhej do")
    assert normal_masked == "kal subah bhej do"

    # Bare Sector/Phase is masked reversibly while landmark stays unmasked
    sec_masked, sec_ctx = mask_for_llm("Shanti Apartments, Sector 21, near Sector 21 metro")
    assert "Shanti Apartments" not in sec_masked
    assert ", [UNIT_" in sec_masked
    assert "near Sector 21 metro" in sec_masked
    restored = sec_ctx.restore(sec_masked)
    assert restored is not None and "Sector 21" in restored
    assert "Sector 21" not in redact_for_logs("Shanti Apartments, Sector 21")
