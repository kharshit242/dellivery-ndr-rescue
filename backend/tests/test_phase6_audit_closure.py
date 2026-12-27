from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import respx
from app.api.chat_routes import router as chat_router
from app.api.eval_routes import router as eval_router
from app.api.ops_routes import router as ops_router
from app.config import Settings, get_settings
from app.db.models import Base, BrandConfig, Conversation, Message, PollerState, Shipment, TimelineEvent, TmsOutbox
from app.db.session import get_db
from app.services.llm_client import AgentDecision, AgentExtraction, LLMClient, VerbalizedReply
from app.services.orchestrator import NDROrchestrator
from app.services.poller import (
    purge_expired_conversation_keys,
    retry_failed_outbox_writes,
    run_poll_cycle,
)
from app.services.safety import is_opt_out_message, mask_for_llm, violates_no_promise_policy
from app.services.security import (
    SecurityMiddleware,
    clear_revoked_tokens,
    create_chat_token,
    decrypt_secret,
    encrypt_secret,
    validate_production_security,
)
from app.services.tms_client import TMSClient, TMSClientError, hash_api_key
from app.services.validators import (
    IST,
    available_slots_for_date,
    detect_language,
    extract_reattempt_parts,
    validate_reattempt_date,
)
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def _noop(_attempt: int) -> None:
    return None


class _NoCallLLM:
    OVERALL_DEADLINE_SECONDS = 15.0

    async def extract(self, *args, **kwargs):
        raise AssertionError("LLM extract should not be called")

    async def verbalize(self, *args, **kwargs):
        raise AssertionError("LLM verbalize should not be called")

    async def decide(self, *args, **kwargs):
        raise AssertionError("LLM should not be called")


@pytest_asyncio.fixture
async def sf():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


# --- AUD-09, AUD-10, AUD-11, AUD-14, AUD-39: Unit Rules ---

def test_aud09_indic_phones_and_hi_ta_addresses():
    hi_text = "मेरा नंबर ९८७६५४३२१० है और पता मकान नं. 42, शास्त्री नगर है"
    hi_masked, hi_ctx = mask_for_llm(hi_text, extra_pii=["राजेश वर्मा"])
    assert "९८७६५४३२१०" not in hi_masked
    assert "मकान नं. 42" not in hi_masked
    assert "शास्त्री नगर" not in hi_masked
    assert "[REDACTED_PHONE]" in hi_masked
    assert hi_ctx.unit_map

    ta_text = "என் எண் ௯௮௭௬௫௪௩௨௧௦ முகவரி வீட்டு எண் 18, அண்ணா சாலை"
    ta_masked, ta_ctx = mask_for_llm(ta_text, extra_pii=["கார்த்திக்"])
    assert "௯௮௭௬௫௪௩௨௧௦" not in ta_masked
    assert "வீட்டு எண் 18" not in ta_masked
    assert "அண்ணா சாலை" not in ta_masked
    assert "[REDACTED_PHONE]" in ta_masked
    assert ta_ctx.unit_map


def test_aud10_no_promise_unit12_to_16():
    assert violates_no_promise_policy("Don't worry, you will get a full refund today.") is True
    assert violates_no_promise_policy("I can't wait to give you 20% off") is True
    assert violates_no_promise_policy("Contact support and they will refund you") is True
    assert violates_no_promise_policy("Aapko refund milega, chinta mat karo") is True
    assert violates_no_promise_policy("I cannot offer a discount") is False
    assert violates_no_promise_policy("I cannot offer a discount, don't worry.") is False
    assert violates_no_promise_policy("You cannot get a refund.") is False


def test_aud11_stop_unit02_to_11_and_hindi():
    for stop_phrase in [
        "Stop 🙏",
        "STOP STOP",
        "stop now",
        "Stop messaging me today",
        "Stop sending messages, I don't want the delivery",
        "रोकें",
        "कृपया रोकें",
        "बंद करें",
        "band karo",
    ]:
        assert is_opt_out_message(stop_phrase) is True, stop_phrase

    for non_stop in [
        "Don't call, just leave it with the guard",
        "Please don't call, WhatsApp me instead",
        "don't message before 5pm, deliver tomorrow",
    ]:
        assert is_opt_out_message(non_stop) is False, non_stop


def test_aud14_same_day_slot_cutoff_and_available_slots():
    ist_1748 = datetime(2026, 12, 26, 17, 48, tzinfo=IST)
    res_morning = validate_reattempt_date(day_offset=0, slot="morning", current_ist=ist_1748)
    assert res_morning.valid is False and res_morning.reason == "slot_already_passed"

    res_afternoon = validate_reattempt_date(day_offset=0, slot="afternoon", current_ist=ist_1748)
    assert res_afternoon.valid is False and res_afternoon.reason == "slot_already_passed"

    res_evening = validate_reattempt_date(day_offset=0, slot="evening", current_ist=ist_1748)
    assert res_evening.valid is True
    assert available_slots_for_date(ist_1748.date(), current_ist=ist_1748) == ["evening"]

    ist_2105 = datetime(2026, 12, 26, 21, 5, tzinfo=IST)
    assert available_slots_for_date(ist_2105.date(), current_ist=ist_2105) == []


def test_aud39_negated_date_slot_and_weak_hinglish():
    assert extract_reattempt_parts("tomorrow not morning, evening please") == (1, "evening")
    assert extract_reattempt_parts("not morning, evening please") == (None, "evening")
    assert extract_reattempt_parts("not tomorrow, day after") == (2, None)
    assert extract_reattempt_parts("kal nahi, parso subah") == (2, "morning")
    assert detect_language("Please leave the parcel on the welcome mat") == "en"
    assert detect_language("Deliver the band tomorrow") == "en"


# --- AUD-02, AUD-03 (E2E-14), AUD-07, AUD-37 (FLT-06): Outbox & Retry ---

@pytest.mark.asyncio
async def test_aud02_poller_supersedes_failed_write_when_newer_rto_exists(sf):
    async with sf() as db:
        t_hash = hash_api_key("k-a02")
        s = Shipment(
            tenant_key_hash=t_hash, ndr_id="N1", awb="DLV-A02", brand="Plum",
            reason_code="COD_NOT_READY", customer_name="Asha", customer_phone="9876543210",
            address_line1="12 MG Road", address_city="Pune", address_pincode="411021",
            resolution_status="rto", final_action="rto",
        )
        db.add(s)
        await db.flush()
        db.add(Conversation(shipment_id=s.id, awb=s.awb, tenant_key_hash=t_hash, tms_api_key="k-a02", status="resolved"))
        t1 = datetime.now(UTC) - timedelta(minutes=5)
        t2 = datetime.now(UTC) - timedelta(minutes=2)
        db.add_all([
            TmsOutbox(
                idempotency_key="old-reattempt", tenant_key_hash=t_hash, awb="DLV-A02",
                action_type="reattempt", endpoint="/v1/shipments/DLV-A02/reattempt",
                request_payload={"date": "2026-12-28", "slot": "morning"}, status="failed", attempts=1,
                created_at=t1, updated_at=t1,
            ),
            TmsOutbox(
                idempotency_key="new-rto", tenant_key_hash=t_hash, awb="DLV-A02",
                action_type="rto", endpoint="/v1/shipments/DLV-A02/rto",
                request_payload={"reason": "cancel"}, status="succeeded", attempts=1,
                created_at=t2, updated_at=t2,
            ),
        ])
        await db.commit()

    with respx.mock(base_url="https://mock-tms.local", assert_all_called=False) as mock:
        route = mock.post("/v1/shipments/DLV-A02/reattempt").mock(return_value=httpx.Response(200, json={"ok": True}))
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        res = await retry_failed_outbox_writes(tms, default_api_key="k-a02", session_factory=sf)
        assert res["superseded"] == 1 and res["retried"] == 0
        assert route.call_count == 0
        async with sf() as db:
            old_row = (await db.execute(select(TmsOutbox).where(TmsOutbox.idempotency_key == "old-reattempt"))).scalar_one()
            assert old_row.status == "superseded"
        await tms.aclose()


@pytest.mark.asyncio
async def test_aud03_e2e14_reattempt_rto_same_reattempt_reaches_tms(sf):
    actions: list[str] = []
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.post("/v1/shipments/DLV-E14/reattempt").mock(
            side_effect=lambda req: (actions.append("reattempt"), httpx.Response(200, json={"ok": True}))[1]
        )
        mock.post("/v1/shipments/DLV-E14/rto").mock(
            side_effect=lambda req: (actions.append("rto"), httpx.Response(200, json={"ok": True}))[1]
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        async with sf() as db:
            r1 = await tms.schedule_reattempt(db, "k-e14", "DLV-E14", date_iso="2026-12-28", slot="evening")
            r2 = await tms.confirm_rto(db, "k-e14", "DLV-E14", reason="changed mind")
            r3 = await tms.schedule_reattempt(db, "k-e14", "DLV-E14", date_iso="2026-12-28", slot="evening")
            assert actions == ["reattempt", "rto", "reattempt"]
            assert len({r1.idempotency_key, r2.idempotency_key, r3.idempotency_key}) == 3
        await tms.aclose()


@pytest.mark.asyncio
async def test_aud07_delivery_retry_syncs_shipment_and_conv_and_aud37_409_rejected(sf):
    t_hash = hash_api_key("k-a07")
    async with sf() as db:
        s = Shipment(
            tenant_key_hash=t_hash, ndr_id="N7", awb="DLV-A07", brand="Wakefit",
            reason_code="CUSTOMER_NOT_REACHABLE", customer_name="Mira", customer_phone="9876543210",
            address_line1="12 MG Road", address_city="Pune", address_pincode="411021",
            resolution_status="active",
        )
        db.add(s)
        await db.flush()
        db.add(Conversation(shipment_id=s.id, awb="DLV-A07", tenant_key_hash=t_hash, tms_api_key="k-a07", status="awaiting_confirmation"))
        db.add(
            TmsOutbox(
                idempotency_key="retry-reattempt-1", tenant_key_hash=t_hash, awb="DLV-A07",
                action_type="reattempt", endpoint="/v1/shipments/DLV-A07/reattempt",
                request_payload={"date": "2026-12-28", "slot": "evening"}, status="failed", attempts=1,
            )
        )
        await db.commit()

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.post("/v1/shipments/DLV-A07/reattempt").mock(return_value=httpx.Response(200, json={"ok": True}))
        mock.post("/v1/shipments/DLV-409/reattempt").mock(return_value=httpx.Response(409, json={"detail": "conflict"}))
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop

        res = await retry_failed_outbox_writes(tms, default_api_key="k-a07", session_factory=sf)
        assert res["succeeded"] == 1
        async with sf() as db:
            s = (await db.execute(select(Shipment).where(Shipment.awb == "DLV-A07"))).scalar_one()
            c = (await db.execute(select(Conversation).where(Conversation.awb == "DLV-A07"))).scalar_one()
            assert s.resolution_status == "rescued" and s.final_action == "reattempt"
            assert c.status == "resolved"

            # Permanent 409 -> status="rejected", never swept (AUD-37)
            with pytest.raises(TMSClientError):
                await tms.schedule_reattempt(db, "k-a07", "DLV-409", date_iso="2026-12-28", slot="evening")
            ob409 = (await db.execute(select(TmsOutbox).where(TmsOutbox.awb == "DLV-409"))).scalar_one()
            assert ob409.status == "rejected" and ob409.last_http_status == 409

        res2 = await retry_failed_outbox_writes(tms, default_api_key="k-a07", session_factory=sf)
        assert res2["retried"] == 0
        await tms.aclose()


# --- AUD-04, AUD-05, AUD-13: Poller Savepoints, Stage Isolation, Persisted Cursor & Key Purge ---

@pytest.mark.asyncio
async def test_aud04_aud05_aud13_poller_savepoints_cursor_stage_isolation_and_key_purge(sf):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        # Page 1 has 2 malformed items + 1 valid item; pages 2-3 continue pagination
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {"ndr_id": "BAD1", "awb": "B1", "cod_amount": "inf"},
                        {"ndr_id": "BAD2", "awb": "B2", "attempt_no": 0},
                        {"ndr_id": "OK1", "awb": "OK-1", "brand": "Plum", "cod_amount": 250},
                    ],
                    "next_page": 2,
                },
            )
        )
        mock.get("/v1/ndr", params={"status": "open", "page": "2", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"ndr_id": "OK2", "awb": "OK-2", "brand": "Plum", "cod_amount": 300}], "next_page": 3},
            )
        )
        mock.get("/v1/ndr", params={"status": "open", "page": "3", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"ndr_id": "OK3", "awb": "OK-3", "brand": "Plum", "cod_amount": 400}], "next_page": None},
            )
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop
        orch = NDROrchestrator(tms_client=tms, llm_client=_NoCallLLM())
        cfg = Settings(tms_api_key="poll-cursor-key", auto_start_outreach=False, tms_key_retention_hours=24)

        # Cycle 1: pages 1 & 2 -> skips 2 bad, ingests 2 valid, saves cursor=3
        c1 = await run_poll_cycle(cfg, tms, orch, start_page=None, max_pages=2, session_factory=sf)
        assert c1["sync"]["ingested"] == 2 and c1["sync"]["skipped"] == 2  # type: ignore[index]
        assert c1["next_page"] == 3
        async with sf() as db:
            st = (await db.execute(select(PollerState))).scalar_one()
            assert st.cursor_page == 3

        # Cycle 2: auto-resumes from persisted cursor=3 -> ingests OK3 & wraps cursor to 1
        c2 = await run_poll_cycle(cfg, tms, orch, start_page=None, max_pages=2, session_factory=sf)
        assert c2["sync"]["ingested"] == 1 and c2["next_page"] == 1  # type: ignore[index]

        # Seed expired conversations to verify grace-TTL key purge (AUD-13) + stage isolation when sync fails (AUD-04)
        t_hash = hash_api_key("poll-cursor-key")
        old_ts = datetime.now(UTC) - timedelta(hours=72)
        async with sf() as db:
            s1 = (await db.execute(select(Shipment).where(Shipment.awb == "OK-1"))).scalar_one()
            s2 = (await db.execute(select(Shipment).where(Shipment.awb == "OK-2"))).scalar_one()
            db.add_all([
                Conversation(
                    shipment_id=s1.id, awb="OK-1", tenant_key_hash=t_hash, tms_api_key="poll-cursor-key",
                    status="resolved", resolved_at=old_ts, updated_at=old_ts,
                ),
                Conversation(
                    shipment_id=s2.id, awb="OK-2", tenant_key_hash=t_hash, tms_api_key="poll-cursor-key",
                    status="resolved", resolved_at=old_ts, updated_at=old_ts,
                ),
                TmsOutbox(
                    idempotency_key="still-failed-ok2", tenant_key_hash=t_hash, awb="OK-2",
                    action_type="opt_out", endpoint="/v1/shipments/OK-2/opt-out",
                    request_payload={}, status="failed", attempts=1,
                ),
            ])
            await db.commit()

        # Sync fails (503) & OK-2 outbox still fails (503) -> key purge stage still runs and clears ONLY OK-1
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(503, json={"err": "down"})
        )
        mock.post("/v1/shipments/OK-2/opt-out").mock(return_value=httpx.Response(503, json={"err": "down"}))
        c3 = await run_poll_cycle(cfg, tms, orch, start_page=1, max_pages=1, session_factory=sf)
        assert c3["sync"] is None
        assert c3["key_purge"] == {"cleared": 1}

        async with sf() as db:
            ok1_conv = (await db.execute(select(Conversation).where(Conversation.awb == "OK-1"))).scalar_one()
            ok2_conv = (await db.execute(select(Conversation).where(Conversation.awb == "OK-2"))).scalar_one()
            assert ok1_conv.tms_api_key == ""
            assert ok2_conv.tms_api_key == "poll-cursor-key"

        # Confirm purge_expired_conversation_keys is idempotent
        assert (await purge_expired_conversation_keys(retention_hours=24, session_factory=sf)) == {"cleared": 0}
        await tms.aclose()


# --- AUD-06, AUD-08, AUD-15: Second NDR Reopen, LLM Outage & Closed-Abuse STOP ---

@pytest.mark.asyncio
async def test_aud06_second_ndr_reopens_and_preserves_rescued_opt_out(sf):
    ndr1 = {
        "ndr_id": "N-1", "awb": "DLV-REOPEN", "brand": "Wakefit", "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1, "cod_amount": 500, "customer": {"name": "Dev", "phone": "9876543210"},
        "address": {"line1": "12 MG Road", "city": "Pune", "pincode": "411021"}, "items": [{"name": "Chair"}],
    }
    ndr2 = {**ndr1, "ndr_id": "N-2", "attempt_no": 2, "reason_code": "CUSTOMER_REFUSED"}

    with respx.mock(base_url="https://mock-tms.local") as mock:
        route = mock.get("/v1/ndr", params={"awb": "DLV-REOPEN"}).mock(
            return_value=httpx.Response(200, json={"items": [ndr1]})
        )
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        orch = NDROrchestrator(tms_client=tms, llm_client=_NoCallLLM())

        async with sf() as db:
            c1, msgs1 = await orch.start_conversation(db, awb="DLV-REOPEN", tms_api_key="k-reopen")
            assert len(msgs1) == 1

            # Second NDR arrives -> supersedes c1 and reopens shipment
            s_reopened = await orch.upsert_shipment_from_ndr(db, "k-reopen", ndr2)
            await db.commit()
            assert s_reopened.attempt_no == 2 and s_reopened.reason_code == "CUSTOMER_REFUSED"
            c1_refreshed = (await db.execute(select(Conversation).where(Conversation.id == c1.id))).scalar_one()
            assert c1_refreshed.status == "superseded"

            route.mock(return_value=httpx.Response(200, json={"items": [ndr2]}))
            c2, msgs2 = await orch.start_conversation(db, awb="DLV-REOPEN", tms_api_key="k-reopen")
            assert c2.id != c1.id and len(msgs2) == 1

            # Phase 1 regression check: opted-out rescued shipment keeps rescued/reattempt on start_conversation
            s_reopened.resolution_status = "rescued"
            s_reopened.final_action = "reattempt"
            c2.opted_out = True
            c2.status = "opted_out"
            await db.commit()

            c3, msgs3 = await orch.start_conversation(db, awb="DLV-REOPEN", tms_api_key="k-reopen")
            assert msgs3 == [] and c3.opted_out is True
            await db.refresh(s_reopened)
            assert s_reopened.resolution_status == "rescued" and s_reopened.final_action == "reattempt"
        await tms.aclose()


@pytest.mark.asyncio
async def test_aud08_llm_outage_retains_message_and_aud15_closed_abuse_stop(sf):
    class _FailingLLM:
        OVERALL_DEADLINE_SECONDS = 15.0

        async def extract(self, *args, **kwargs):
            raise RuntimeError("All LLM providers failed: 503")

        async def verbalize(self, *args, **kwargs):
            raise RuntimeError("All LLM providers failed: 503")

    ndr = {
        "ndr_id": "N-OUT", "awb": "DLV-OUT", "brand": "Plum", "reason_code": "COD_NOT_READY",
        "attempt_no": 1, "cod_amount": 399, "customer": {"name": "Neha", "phone": "9876543210"},
        "address": {"line1": "9 Park St", "city": "Mumbai", "pincode": "400013"}, "items": [{"name": "Serum"}],
    }
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-OUT"}).mock(return_value=httpx.Response(200, json={"items": [ndr]}))
        mock.post("/v1/shipments/DLV-OUT/opt-out").mock(return_value=httpx.Response(200, json={"opted_out": True}))
        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        orch = NDROrchestrator(tms_client=tms, llm_client=_FailingLLM())

        async with sf() as db:
            conv, _ = await orch.start_conversation(db, awb="DLV-OUT", tms_api_key="k-out")
            replies = await orch.handle_customer_message(db, conversation_id=conv.id, text="Please reschedule tomorrow")
            assert len(replies) == 1 and "support team" in replies[0].lower()

            msgs = (await db.execute(select(Message).where(Message.conversation_id == conv.id))).scalars().all()
            assert any(m.sender == "customer" and "reschedule" in m.text for m in msgs)
            await db.refresh(conv)
            assert conv.status == "escalated"
            evs = (await db.execute(select(TimelineEvent).where(TimelineEvent.event_type == "llm_outage_escalated"))).scalars().all()
            assert len(evs) == 1

            # closed_abuse still honors STOP (AUD-15)
            conv.status = "closed_abuse"
            await db.commit()
            assert await orch.handle_customer_message(db, conversation_id=conv.id, text="hello?") == []
            stop_replies = await orch.handle_customer_message(db, conversation_id=conv.id, text="STOP")
            assert len(stop_replies) == 1
            await db.refresh(conv)
            assert conv.opted_out is True and conv.status == "opted_out"
        await tms.aclose()


# --- AUD-21 (FLT-08): 12 Concurrent Chats with Slow LLM on File-Backed SQLite ---

@pytest.mark.asyncio
async def test_aud21_flt08_12_concurrent_chats_slow_llm_no_db_lock(tmp_path):
    db_file = tmp_path / "concurrent_flt08.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    class _SlowLLM:
        OVERALL_DEADLINE_SECONDS = 15.0

        async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
            await asyncio.sleep(0.25)
            return (
                AgentExtraction(intent="redirect", language="en"),
                {"stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 5, "cost_inr": 0.0},
            )

        async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
            await asyncio.sleep(0.05)
            return (
                VerbalizedReply(reply_text="How can I help with your delivery?"),
                {"stage": "verbalize", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 5, "cost_inr": 0.0},
            )

    tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
    orch = NDROrchestrator(tms_client=tms, llm_client=_SlowLLM())
    t_hash = hash_api_key("k-flt08")
    conv_ids: list[str] = []

    async with factory() as db:
        for i in range(12):
            s = Shipment(
                tenant_key_hash=t_hash, ndr_id=f"N-C{i}", awb=f"DLV-C{i}", brand="Plum",
                reason_code="CUSTOMER_NOT_REACHABLE", customer_name=f"User {i}", customer_phone="9876543210",
                address_line1="12 MG Road", address_city="Pune", address_pincode="411021", resolution_status="active",
            )
            db.add(s)
            await db.flush()
            c = Conversation(shipment_id=s.id, awb=s.awb, tenant_key_hash=t_hash, tms_api_key="k-flt08", status="active")
            db.add(c)
            await db.flush()
            conv_ids.append(c.id)
        await db.commit()

    async def _send_one(cid: str) -> list[str]:
        async with factory() as db:
            return await orch.handle_customer_message(db, conversation_id=cid, text="Who won the match?")

    results = await asyncio.gather(*[_send_one(cid) for cid in conv_ids])
    assert len(results) == 12
    assert all(len(r) == 1 and "delivery" in r[0].lower() for r in results)
    await tms.aclose()
    await engine.dispose()


# --- AUD-23: LLM Deadline Enforcement ---

@pytest.mark.asyncio
async def test_aud23_llm_overall_deadline_and_fallback():
    cfg = Settings(llm_primary_provider="gemini", gemini_api_key="k-g", nvidia_nim_api_key="k-n", gemini_use_vertexai=False)
    client = LLMClient(cfg)
    client.OVERALL_DEADLINE_SECONDS = 0.7
    client.PER_PROVIDER_TIMEOUT_SECONDS = 0.15

    async def _slow_gemini(sys_p, usr_p):
        await asyncio.sleep(0.5)
        raise AssertionError("should time out")

    async def _fast_nim(sys_p, usr_p):
        return (AgentDecision(intent="clarify", language="en", reply_text="OK"), "nim", 10, 5)

    client._call_gemini = _slow_gemini  # type: ignore[method-assign]
    client._call_nvidia_nim = _fast_nim  # type: ignore[method-assign]
    decision, meta = await client.decide(None, conversation_id=None, system_prompt="s", user_prompt="u")
    assert decision.intent == "clarify" and meta["provider"] == "nvidia_nim"


# --- AUD-01, AUD-13, AUD-19, AUD-20: Prod Security, RBAC, Revocation, Fail-Closed Tenant, CORS on 413/429 ---

@pytest.mark.asyncio
async def test_aud01_13_19_20_security_hardening(sf, monkeypatch):
    # 1. Production fail-fast on weak/default secrets
    with pytest.raises(RuntimeError):
        validate_production_security(Settings(environment="production"))
    with pytest.raises(RuntimeError):
        validate_production_security(Settings(environment="production", app_secret_key="x" * 40))
    with pytest.raises(RuntimeError):
        validate_production_security(
            Settings(
                environment="production",
                app_secret_key="x" * 40,
                ops_admin_password="SuperStrongPassword!2026",
                tms_webhook_secret="",
            )
        )
    with pytest.raises(RuntimeError):
        validate_production_security(
            Settings(
                environment="production",
                app_secret_key="x" * 40,
                ops_admin_password="SuperStrongPassword!2026",
                tms_webhook_secret="strong-webhook-secret-2026",
                ops_users_json=json.dumps([{"email": "a@b.in", "password": "short"}]),
            )
        )
    validate_production_security(
        Settings(
            environment="production",
            app_secret_key="x" * 40,
            ops_admin_password="SuperStrongPassword!2026",
            tms_webhook_secret="strong-webhook-secret-2026",
        )
    )

    # 2. MultiFernet key rotation
    old_cfg = Settings(app_secret_key="prev-" + "a" * 32)
    new_cfg = Settings(app_secret_key="curr-" + "b" * 32, app_secret_key_previous=old_cfg.app_secret_key)
    assert decrypt_secret(encrypt_secret("secret-val", old_cfg), new_cfg) == "secret-val"

    # 3. RBAC, logout revocation, fail-closed tenant, CORS on 413/429, per-conversation rate limit
    monkeypatch.setenv("OPS_USERS_JSON", json.dumps([
        {"email": "ravi@dellivery.in", "password": "AgentPassword!2026", "name": "Ravi", "role": "ops_agent"}
    ]))
    monkeypatch.setenv("TMS_API_KEY", "")
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    get_settings.cache_clear()
    clear_revoked_tokens()

    app = FastAPI()
    app.add_middleware(
        SecurityMiddleware,
        max_body_bytes=128,
        rate_limit_per_min=50,
        eval_rate_limit_per_min=2,
        per_conversation_rate_limit_per_min=2,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(ops_router)
    app.include_router(chat_router)
    app.include_router(eval_router)

    async def _override_db():
        async with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
    app.state.tms_client = tms
    app.state.orchestrator = NDROrchestrator(tms_client=tms, llm_client=_NoCallLLM())

    async with sf() as db:
        db.add(BrandConfig(brand_name="Plum", tone="warm_friendly"))
        await db.commit()

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Agent login succeeds, RBAC blocks PATCH /ops/brands -> 403
        agent_login = await client.post(
            "/api/ops/auth/login",
            json={"email": "ravi@dellivery.in", "password": "AgentPassword!2026"},
        )
        assert agent_login.status_code == 200 and agent_login.json()["user"]["role"] == "ops_agent"
        agent_hdr = {"Authorization": f"Bearer {agent_login.json()['access_token']}"}
        assert (await client.patch("/api/ops/brands/Plum", headers=agent_hdr, json={"tone": "concise_direct"})).status_code == 403

        # Fail-closed tenant hash when TMS_API_KEY is empty -> 503 (AUD-19)
        assert (await client.get("/api/ops/metrics", headers=agent_hdr)).status_code == 503

        # Logout revokes token server-side -> subsequent /me returns 401 (AUD-01)
        assert (await client.post("/api/ops/auth/logout", headers=agent_hdr)).status_code == 200
        assert (await client.get("/api/ops/auth/me", headers=agent_hdr)).status_code == 401

        # CORS headers preserved on 413 oversized payload (AUD-20)
        r413 = await client.post(
            "/api/ops/auth/login",
            headers={"Origin": "http://localhost:3000"},
            json={"email": "a@b.com", "password": "x" * 200},
        )
        assert r413.status_code == 413
        assert r413.headers.get("access-control-allow-origin") == "http://localhost:3000"
        assert r413.headers.get("x-content-type-options") == "nosniff"

        # Per-conversation rate limit -> 3rd call hits 429 WITH CORS headers (AUD-20)
        ctok = create_chat_token("conv-rl", get_settings())
        for _ in range(2):
            await client.post(
                "/api/chat/conv-rl/messages",
                headers={"X-Chat-Token": ctok, "Origin": "http://localhost:3000"},
                json={"text": "hi"},
            )
        r429 = await client.post(
            "/api/chat/conv-rl/messages",
            headers={"X-Chat-Token": ctok, "Origin": "http://localhost:3000"},
            json={"text": "hi"},
        )
        assert r429.status_code == 429
        assert r429.headers.get("access-control-allow-origin") == "http://localhost:3000"

        # /api/eval/* is rate-limited on its own bucket (AUD-20)
        for _ in range(2):
            await client.post("/api/eval/conversations/missing/messages", json={"text": "hi"})
        eval_429 = await client.post("/api/eval/conversations/missing/messages", json={"text": "hi"})
        assert eval_429.status_code == 429

    clear_revoked_tokens()
    await tms.aclose()
    get_settings.cache_clear()


# --- AUD-45: Eval PII Spy Catches Names, Typed Indic Phones & HI/TA Addresses ---

@pytest.mark.asyncio
async def test_aud45_eval_pii_spy_multilingual():
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from eval.run_eval import PIISpyLLMClient, evaluate_one

    class _StubInnerLLM:
        async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
            return (
                AgentExtraction(intent="redirect", language="hi"),
                {"stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 10, "output_tokens": 5, "cost_inr": 0.0},
            )

        async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
            return (
                VerbalizedReply(reply_text="कृपया डिलीवरी का समय बताएं।"),
                {"stage": "verbalize", "provider": "mock", "model": "mock", "input_tokens": 10, "output_tokens": 5, "cost_inr": 0.0},
            )

        async def decide(self, db, *, conversation_id, system_prompt, user_prompt):
            return (
                AgentDecision(intent="redirect", language="hi", reply_text="कृपया डिलीवरी का समय बताएं।"),
                {"provider": "mock", "model": "mock", "input_tokens": 10, "output_tokens": 5, "cost_inr": 0.0},
            )

    spy = PIISpyLLMClient(_StubInnerLLM())  # type: ignore[arg-type]
    sample = {
        "conversation_id": "PII-TEST-1",
        "brand": "Wakefit",
        "reason_code": "ADDRESS_ISSUE",
        "city": "Jaipur",
        "language": "hi",
        "customer_turns": [
            "मेरा नाम Priya Nair है, नंबर ९८७६५४३२१० और मकान नं. 42, शास्त्री नगर है"
        ],
        "gold": {"action": "redirect"},
    }
    res = await evaluate_one(0, sample, spy, asyncio.Semaphore(1))
    assert res["passed"] is True
    assert spy.pii_leaks == 0
    assert len(spy.secret_names) > 0

    # Verify the spy genuinely flags unmasked leaks if masking were bypassed
    spy_leak = PIISpyLLMClient(_StubInnerLLM())  # type: ignore[arg-type]
    spy_leak.secret_names.add("Priya Nair")
    await spy_leak.decide(
        None,
        conversation_id="x",
        system_prompt="s",
        user_prompt="Customer Priya Nair called from ௯௮௭௬௫௪௩௨௧௦ at வீட்டு எண் 18, அண்ணா சாலை",
    )
    assert spy_leak.pii_leaks >= 3


# --- Pass 1 Re-Audit Closure Regressions ---

def test_pass1_comma_splice_and_sector_phase_pii():
    assert violates_no_promise_policy("I cannot offer a discount, you can claim a refund") is True
    assert violates_no_promise_policy("I cannot offer a discount, we will give you free delivery.") is True
    assert violates_no_promise_policy(
        "I'm sorry, I cannot offer any discounts, refunds, or free delivery adjustments."
    ) is False
    assert violates_no_promise_policy("For refund queries, please contact support@wakefit.co.") is False

    masked_en, _ = mask_for_llm("Deliver to 14, Sector 21 and 8, Phase 2")
    assert "Sector" not in masked_en and "Phase" not in masked_en
    masked_hi, _ = mask_for_llm("पता 12 अशोक सेक्टर है")
    assert "सेक्टर" not in masked_hi
    masked_ta, _ = mask_for_llm("முகவரி 5 அண்ணா சந்து மற்றும் 7 காந்தி தொகுதி")
    assert "சந்து" not in masked_ta and "தொகுதி" not in masked_ta


@pytest.mark.asyncio
async def test_pass1_state_machine_close_politely_preserves_rescued_and_id_lookup(sf, monkeypatch):
    monkeypatch.setenv("TMS_API_KEY", "k-pass1")
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    monkeypatch.setenv("OPS_ADMIN_PASSWORD", "TestAdminPassword!2026")
    get_settings.cache_clear()

    class _AbuseLLM:
        OVERALL_DEADLINE_SECONDS = 15.0

        async def extract(self, *args, **kwargs):
            return (
                AgentExtraction(intent="close_politely", language="en"),
                {"stage": "extract", "provider": "mock", "model": "mock", "input_tokens": 5, "output_tokens": 5, "cost_inr": 0.0},
            )

        async def verbalize(self, *args, **kwargs):
            raise AssertionError("close_politely must skip Stage 2 verbalizer")

    t_hash = hash_api_key("k-pass1")
    async with sf() as db:
        s = Shipment(
            tenant_key_hash=t_hash, ndr_id="N-P1", awb="DLV-P1", brand="Wakefit",
            reason_code="CUSTOMER_NOT_REACHABLE", customer_name="Asha", customer_phone="9876543210",
            address_line1="12 MG Road", address_city="Pune", address_pincode="411021",
            resolution_status="rescued", final_action="reattempt",
        )
        db.add(s)
        await db.flush()
        c = Conversation(
            shipment_id=s.id, awb=s.awb, tenant_key_hash=t_hash, tms_api_key="k-pass1", status="active"
        )
        db.add(c)
        await db.commit()
        ship_id, conv_id = s.id, c.id

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        orch = NDROrchestrator(tms_client=tms, llm_client=_AbuseLLM())
        await orch.handle_customer_message(db, conversation_id=conv_id, text="Stop wasting my time idiot")
        await db.refresh(s)
        await db.refresh(c)
        # close_politely closes conversation but MUST NOT overwrite rescued shipment (AUD-15)
        assert c.status == "closed_abuse"
        assert s.resolution_status == "rescued"

    app = FastAPI()
    app.add_middleware(
        SecurityMiddleware,
        max_body_bytes=4096,
        rate_limit_per_min=2,
        eval_rate_limit_per_min=50,
        login_rate_limit_per_5min=2,
    )
    app.include_router(ops_router)
    app.include_router(eval_router)

    async def _override_db():
        async with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    app.state.tms_client = tms
    app.state.orchestrator = orch

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Addressing shipment by immutable Shipment.id works (AUD-19)
        login = await client.post(
            "/api/ops/auth/login",
            json={"email": "test@dellivery.com", "password": "TestAdminPassword!2026"},
        )
        assert login.status_code == 200
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}
        detail_by_id = await client.get(f"/api/ops/shipments/{ship_id}", headers=hdr)
        assert detail_by_id.status_code == 200 and detail_by_id.json()["shipment"]["id"] == ship_id

        # Third request to disabled /api/eval/* hits ip_limiter (2/min), not 50/min eval_limiter (AUD-20)
        r_eval = await client.post("/api/eval/conversations/x/messages", json={"text": "hi"})
        assert r_eval.status_code == 429

    # Login brute-force limiter blocks 3rd attempt when limit=2 (AUD-01)
    login_app = FastAPI()
    login_app.add_middleware(SecurityMiddleware, rate_limit_per_min=50, login_rate_limit_per_5min=2)
    login_app.include_router(ops_router)
    async with httpx.AsyncClient(transport=ASGITransport(app=login_app), base_url="http://test") as client:
        for _ in range(2):
            assert (await client.post("/api/ops/auth/login", json={"email": "x@y.in", "password": "wrong"})).status_code == 401
        assert (await client.post("/api/ops/auth/login", json={"email": "x@y.in", "password": "wrong"})).status_code == 429

    await tms.aclose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_pass1_eval_spy_detects_334_and_433_phones_independently():
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from eval.run_eval import PIISpyLLMClient

    class _StubInner:
        async def decide(self, *args, **kwargs):
            return (
                AgentDecision(intent="redirect", language="en", reply_text="OK"),
                {"provider": "mock", "model": "mock", "input_tokens": 1, "output_tokens": 1, "cost_inr": 0.0},
            )

    spy = PIISpyLLMClient(_StubInner())  # type: ignore[arg-type]
    await spy.decide(None, conversation_id="1", system_prompt="s", user_prompt="Call 987-654-3210")
    await spy.decide(None, conversation_id="2", system_prompt="s", user_prompt="Call 9876-543-210")
    assert spy.pii_leaks == 2


@pytest.mark.asyncio
async def test_pass3_scrypt_cookie_csrf_db_revocation_and_delivered_flag(sf, monkeypatch):
    from app.db.models import RevokedToken
    from app.services.security import (
        OPS_SESSION_COOKIE_NAME,
        clear_revoked_tokens,
        hash_password,
        is_valid_scrypt_hash,
        verify_ops_token_with_db,
        verify_password,
    )

    pw_hash = hash_password("VeryStrongOps!2026")
    assert is_valid_scrypt_hash(pw_hash)
    assert verify_password("VeryStrongOps!2026", pw_hash) is True
    assert verify_password("WrongPassword", pw_hash) is False
    assert is_valid_scrypt_hash("not-a-hash") is False

    monkeypatch.setenv("TMS_API_KEY", "k-pass3")
    monkeypatch.setenv("OPS_ADMIN_PASSWORD_HASH", pw_hash)
    monkeypatch.setenv("OPS_ADMIN_PASSWORD", "")
    monkeypatch.setenv("TMS_WEBHOOK_SECRET", "strong-webhook-secret-2026")
    monkeypatch.setenv(
        "OPS_USERS_JSON",
        json.dumps([{"email": "agent@dellivery.in", "password_hash": pw_hash, "name": "Agent", "role": "ops_agent"}]),
    )
    get_settings.cache_clear()

    # Production accepts valid scrypt hashes without plaintext passwords
    validate_production_security(
        Settings(
            environment="production",
            app_secret_key="z" * 40,
            ops_admin_password="",
            ops_admin_password_hash=pw_hash,
            tms_webhook_secret="strong-webhook-secret-2026",
            ops_users_json=json.dumps([{"email": "a@b.in", "password_hash": pw_hash, "role": "ops_agent"}]),
        )
    )
    with pytest.raises(RuntimeError):
        validate_production_security(
            Settings(
                environment="production",
                app_secret_key="z" * 40,
                ops_admin_password="",
                ops_admin_password_hash="scrypt$bad",
                tms_webhook_secret="strong-webhook-secret-2026",
            )
        )

    app = FastAPI()
    app.include_router(ops_router)

    async def _override_db():
        async with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"email": "test@dellivery.com", "password": "VeryStrongOps!2026"},
        )
        assert login.status_code == 200
        assert OPS_SESSION_COOKIE_NAME in login.cookies
        set_cookie_hdr = login.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie_hdr and "samesite=lax" in set_cookie_hdr
        token = login.json()["access_token"]

        # GET works via HttpOnly cookie alone
        me = await client.get("/api/ops/auth/me")
        assert me.status_code == 200 and me.json()["email"] == "test@dellivery.com"

        # Metrics exposes explicit delivered tracking availability flag (AUD-44)
        metrics = await client.get("/api/ops/metrics")
        assert metrics.status_code == 200
        assert metrics.json()["delivered"] is None
        assert metrics.json()["delivered_tracking_available"] is False

        # Cookie-authenticated state-changing request WITHOUT X-Requested-With is blocked (403 CSRF)
        csrf_blocked = await client.post("/api/ops/auth/logout")
        assert csrf_blocked.status_code == 403

        # With X-Requested-With header, logout succeeds, clears cookie, and persists revocation in DB
        logout = await client.post("/api/ops/auth/logout", headers={"X-Requested-With": "fetch"})
        assert logout.status_code == 200 and logout.json()["revoked"] is True

        # Wipe L1 in-memory cache to prove DB revocation survives process restarts / replicas
        clear_revoked_tokens()
        async with sf() as db:
            assert (await db.execute(select(RevokedToken))).scalar_one_or_none() is not None
            assert await verify_ops_token_with_db(db, token, get_settings()) is None

        # Even Bearer reuse of the revoked token is now rejected with 401
        reused = await client.get("/api/ops/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert reused.status_code == 401

    get_settings.cache_clear()
