from __future__ import annotations

import asyncio
import httpx
import pytest
import pytest_asyncio
import respx
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.ops_routes import router as ops_router
from app.db.models import Base, BrandConfig, Conversation, Shipment, TmsOutbox
from app.db.session import get_db
from app.services.orchestrator import NDROrchestrator
from app.services.poller import retry_failed_outbox_writes
from app.services.safety import is_opt_out_message, mask_for_llm, violates_no_promise_policy
from app.services.tms_client import TMSClient, TMSClientError, hash_api_key
from app.services.validators import detect_language, extract_reattempt_parts


async def _noop(_attempt: int) -> None:
    return None


class _NoCallLLM:
    async def decide(self, *args, **kwargs):
        raise AssertionError("LLM should not be called during deterministic regression tests")


@pytest_asyncio.fixture
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    yield sf
    await engine.dispose()


def test_stop_precision_and_recall():
    assert is_opt_out_message("please stop") is True
    assert is_opt_out_message("Stop calling me") is True
    assert is_opt_out_message("unsubscribe") is True
    assert is_opt_out_message("don't message before 5pm, deliver tomorrow") is False
    assert is_opt_out_message("Don't call in morning, deliver evening") is False


def test_pii_masking_first_name_spaced_phone_and_street():
    raw = "Hi Kavya, call 98765 43210, I live at 12, MG Road"
    masked, ctx = mask_for_llm(raw, extra_pii=["9876543210", "Kavya Sharma", "108 Civil Lines"])
    assert "Kavya" not in masked
    assert "98765" not in masked and "43210" not in masked
    assert "MG Road" not in masked and "12," not in masked
    assert ctx.restore("[UNIT_1]") == "12, MG Road"


def test_no_promise_concept_guard_multilingual():
    for bad in [
        "I will give you a discount",
        "I'll give you a refund",
        "Sure, refund will be processed",
        "Free delivery kar denge.",
        "I cannot offer a discount, but I will give you free delivery.",
        "मैं आपको रिफंड दूँगा",
        "आपको छूट दी जाएगी",
        "பணம் திருப்பித் தரப்படும்",
    ]:
        assert violates_no_promise_policy(bad) is True, bad

    for safe in [
        "I'm sorry, I cannot offer any discounts or refunds.",
        "For refund queries, please contact support@wakefit.co.",
        "माफ़ कीजिए, मैं कोई छूट या रिफंड नहीं दे सकता।",
        "மன்னிக்கவும், என்னால் தள்ளுபடி அல்லது பணம் திருப்பித் தர முடியாது.",
    ]:
        assert violates_no_promise_policy(safe) is False, safe


def test_validators_kalyan_nagar_and_short_ok_language():
    assert extract_reattempt_parts("Kalyan Nagar") == (None, None)
    assert extract_reattempt_parts("Kal shaam ko bhej do") == (1, "evening")
    assert detect_language("ok", fallback="hi") == "hi"
    assert detect_language("ji", fallback="ta") == "ta"
    assert detect_language("Please deliver tomorrow", fallback="hi") == "en"


@pytest.mark.asyncio
async def test_mind_change_morning_evening_morning_reaches_tms(session_factory):
    seen: list[tuple[str, str]] = []
    with respx.mock(base_url="https://mock-tms.local") as mock:
        def handler(req: httpx.Request) -> httpx.Response:
            seen.append((req.headers["Idempotency-Key"], req.content.decode()))
            return httpx.Response(200, json={"status": "ok"})

        mock.post("/v1/shipments/DLV-MIND/reattempt").mock(side_effect=handler)
        client = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        client._sleep_backoff = _noop

        async with session_factory() as db:
            await client.schedule_reattempt(db, "k", "DLV-MIND", date_iso="2026-12-26", slot="morning")
            await client.schedule_reattempt(db, "k", "DLV-MIND", date_iso="2026-12-26", slot="evening")
            r3 = await client.schedule_reattempt(db, "k", "DLV-MIND", date_iso="2026-12-26", slot="morning")
            r4 = await client.schedule_reattempt(db, "k", "DLV-MIND", date_iso="2026-12-26", slot="morning")
            assert len(seen) == 3
            assert len({k for k, _ in seen}) == 3
            assert r3.id == r4.id
            assert '"morning"' in seen[-1][1]

        await client.aclose()


@pytest.mark.asyncio
async def test_non_json_200_rejected_and_malformed_ndr_item_skipped(session_factory):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.post("/v1/shipments/DLV-HTML/reattempt").mock(
            return_value=httpx.Response(200, text="<html>502 Bad Gateway</html>")
        )
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={"items": ["bad-item", None, {"ndr_id": "N9", "awb": "A9"}], "next_page": None},
            )
        )
        client = TMSClient("https://mock-tms.local", rate_limit_per_min=600, max_retries=2)
        client._sleep_backoff = _noop

        async with session_factory() as db:
            with pytest.raises(TMSClientError) as exc_info:
                await client.schedule_reattempt(db, "k", "DLV-HTML", date_iso="2026-12-26", slot="morning")
            assert exc_info.value.status_code == 502

        items = [x async for x in client.iter_ndrs("k")]
        assert [i["ndr_id"] for i in items] == ["N9"]
        await client.aclose()


@pytest.mark.asyncio
async def test_stop_persists_when_tms_down_blocks_recontact_and_auto_retries(session_factory):
    ndr_payload = {
        "items": [{
            "ndr_id": "NDR-STOP",
            "awb": "DLV-STOP1",
            "brand": "Wakefit",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": 499,
            "customer": {"name": "Kavya Sharma", "phone": "9876543210", "preferred_language": "en"},
            "address": {"line1": "12, MG Road", "city": "Mumbai", "pincode": "400013"},
            "items": [{"name": "Pillow"}],
        }]
    }

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-STOP1"}).mock(return_value=httpx.Response(200, json=ndr_payload))
        opt_out_route = mock.post("/v1/shipments/DLV-STOP1/opt-out").mock(
            return_value=httpx.Response(503, json={"error": "down"})
        )

        client = TMSClient("https://mock-tms.local", rate_limit_per_min=600, max_retries=2)
        client._sleep_backoff = _noop
        orch = NDROrchestrator(tms_client=client, llm_client=_NoCallLLM())

        # Concurrent starts deduplicate to 1 conversation
        async def do_start():
            async with session_factory() as db:
                return await orch.start_conversation(db, awb="DLV-STOP1", tms_api_key="key-stop")

        started = await asyncio.gather(*[do_start() for _ in range(4)])
        conv_ids = {c.id for c, _ in started}
        assert len(conv_ids) == 1
        conv_id = next(iter(conv_ids))

        # Manual reminder blocked during human takeover
        async with session_factory() as db:
            c = (await db.execute(select(Conversation).where(Conversation.id == conv_id))).scalar_one()
            c.mode = "human"
            await db.commit()
            assert await orch.send_one_reminder(db, conversation_id=conv_id) == []
            c.mode = "ai"
            await db.commit()

        # 4 simultaneous reminders send exactly 1 reminder
        async def do_remind():
            async with session_factory() as db:
                return await orch.send_one_reminder(db, conversation_id=conv_id)

        rem_results = await asyncio.gather(*[do_remind() for _ in range(4)])
        assert sum(1 for r in rem_results if r) == 1

        # STOP locks locally even when TMS is down
        async with session_factory() as db:
            replies = await orch.handle_customer_message(db, conversation_id=conv_id, text="please stop")
            assert len(replies) == 1
            assert await orch.send_one_reminder(db, conversation_id=conv_id) == []

        # Re-starting on opted-out AWB returns no opening message
        async with session_factory() as db:
            c2, opening2 = await orch.start_conversation(db, awb="DLV-STOP1", tms_api_key="key-stop")
            assert c2.opted_out is True
            assert opening2 == []

        # Failed opt-out auto-retries cleanly when TMS recovers
        opt_out_route.mock(return_value=httpx.Response(200, json={"opted_out": True}))
        retry_res = await retry_failed_outbox_writes(client, session_factory=session_factory)
        assert retry_res["succeeded"] == 1
        async with session_factory() as db:
            ob = (await db.execute(select(TmsOutbox).where(TmsOutbox.awb == "DLV-STOP1"))).scalar_one()
            assert ob.status == "succeeded"

        await client.aclose()


@pytest.mark.asyncio
async def test_manual_action_enforces_brand_allowed_actions(session_factory):
    async with session_factory() as db:
        db.add(
            BrandConfig(
                brand_name="NoRTOBrand",
                tone="calm_professional",
                allowed_actions=["reattempt", "address_update"],
                supported_languages=["en"],
                support_contact="support@nortobrand.in",
            )
        )
        db.add(
            Shipment(
                tenant_key_hash=hash_api_key("test-key"),
                ndr_id="NDR-POL",
                awb="DLV-POL1",
                brand="NoRTOBrand",
                reason_code="CUSTOMER_REFUSED",
                customer_name="Riya Sen",
                customer_phone="9876543210",
                address_line1="12, Park Street",
                address_city="Kolkata",
                address_pincode="700016",
            )
        )
        await db.commit()

    test_app = FastAPI()
    test_app.include_router(ops_router)
    test_app.state.tms_client = TMSClient("https://mock-tms.local", rate_limit_per_min=600)

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    async with httpx.AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/api/ops/shipments/DLV-POL1/manual-action",
            json={"action": "rto", "reason": "Customer refused"},
        )
        assert resp.status_code == 403
        assert "disabled by brand policy" in resp.json()["detail"]

    await test_app.state.tms_client.aclose()


@pytest.mark.asyncio
async def test_webhook_requires_valid_secret(session_factory, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("TMS_WEBHOOK_SECRET", "super-secret-hook")
    get_settings.cache_clear()

    test_app = FastAPI()
    test_app.include_router(ops_router)
    tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
    test_app.state.tms_client = tms
    test_app.state.orchestrator = NDROrchestrator(tms_client=tms, llm_client=_NoCallLLM())

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    payload = {
        "data": {
            "ndr_id": "NDR-WH1",
            "awb": "DLV-WH1",
            "brand": "Wakefit",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer": {"name": "Aarav", "phone": "9876543210"},
            "address": {"line1": "12, MG Road", "city": "Mumbai", "pincode": "400013"},
            "items": [{"name": "Pillow"}],
        }
    }

    async with httpx.AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        # Missing secret -> 401
        r_missing = await client.post("/api/webhooks/tms", json=payload)
        assert r_missing.status_code == 401

        # Wrong secret -> 401
        r_wrong = await client.post(
            "/api/webhooks/tms",
            json=payload,
            headers={"X-Webhook-Secret": "wrong-secret"},
        )
        assert r_wrong.status_code == 401

        # Valid header -> 200
        r_ok = await client.post(
            "/api/webhooks/tms",
            json=payload,
            headers={"X-Webhook-Secret": "super-secret-hook"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"status": "ingested", "awb": "DLV-WH1"}

        # Valid query token -> 200 (deduplicated upsert)
        r_tok = await client.post("/api/webhooks/tms?token=super-secret-hook", json=payload)
        assert r_tok.status_code == 200

    await tms.aclose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_batch_list_ops_shipments_and_in_progress_metrics(session_factory):
    from app.db.models import Message

    async with session_factory() as db:
        s1 = Shipment(
            tenant_key_hash=hash_api_key("k"),
            ndr_id="NDR-M1",
            awb="DLV-M1",
            brand="Wakefit",
            reason_code="ADDRESS_ISSUE",
            customer_name="Ananya",
            customer_phone="9876543210",
            address_line1="Flat 101",
            address_city="Pune",
            address_pincode="411021",
            resolution_status="active",
        )
        s2 = Shipment(
            tenant_key_hash=hash_api_key("k"),
            ndr_id="NDR-M2",
            awb="DLV-M2",
            brand="boAt",
            reason_code="COD_NOT_READY",
            customer_name="Rohan",
            customer_phone="9123456789",
            address_line1="Plot 4",
            address_city="Mumbai",
            address_pincode="400013",
            resolution_status="pending",
        )
        db.add_all([s1, s2])
        await db.flush()

        c1 = Conversation(
            shipment_id=s1.id,
            awb=s1.awb,
            tenant_key_hash=s1.tenant_key_hash,
            tms_api_key="k",
            status="active",
            mode="ai",
            detected_language="hinglish",
        )
        db.add(c1)
        await db.flush()
        db.add(
            Message(
                conversation_id=c1.id,
                sender="customer",
                text="Kal bhej do",
                redacted_text="Kal bhej do",
                language="hinglish",
            )
        )
        await db.commit()

    test_app = FastAPI()
    test_app.include_router(ops_router)

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    async with httpx.AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        list_resp = await client.get("/api/ops/shipments")
        assert list_resp.status_code == 200
        items = {item["awb"]: item for item in list_resp.json()["items"]}
        assert items["DLV-M1"]["is_contacted"] is True
        assert items["DLV-M1"]["waiting_for_reply"] is True
        assert items["DLV-M2"]["is_contacted"] is False

        metrics_resp = await client.get("/api/ops/metrics")
        assert metrics_resp.status_code == 200
        m = metrics_resp.json()
        assert m["contacted"] == 1
        assert m["uncontacted"] == 1
        assert m["in_progress"] == 1
        assert m["pending_conversations"] == 1


@pytest.mark.asyncio
async def test_webhook_requires_valid_secret(session_factory, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("TMS_WEBHOOK_SECRET", "super-secret-hook")
    get_settings.cache_clear()

    test_app = FastAPI()
    test_app.include_router(ops_router)
    tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
    test_app.state.tms_client = tms
    test_app.state.orchestrator = NDROrchestrator(tms_client=tms, llm_client=_NoCallLLM())

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    payload = {
        "data": {
            "ndr_id": "NDR-WH1",
            "awb": "DLV-WH1",
            "brand": "Wakefit",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer": {"name": "Aarav", "phone": "9876543210"},
            "address": {"line1": "12, MG Road", "city": "Mumbai", "pincode": "400013"},
            "items": [{"name": "Pillow"}],
        }
    }

    async with httpx.AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        # Missing secret -> 401
        r_missing = await client.post("/api/webhooks/tms", json=payload)
        assert r_missing.status_code == 401

        # Wrong secret -> 401
        r_wrong = await client.post(
            "/api/webhooks/tms",
            json=payload,
            headers={"X-Webhook-Secret": "wrong-secret"},
        )
        assert r_wrong.status_code == 401

        # Valid header -> 200
        r_ok = await client.post(
            "/api/webhooks/tms",
            json=payload,
            headers={"X-Webhook-Secret": "super-secret-hook"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"status": "ingested", "awb": "DLV-WH1"}

        # Valid query token -> 200 (deduplicated upsert)
        r_tok = await client.post("/api/webhooks/tms?token=super-secret-hook", json=payload)
        assert r_tok.status_code == 200

    await tms.aclose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_batch_list_ops_shipments_and_in_progress_metrics(session_factory):
    from app.db.models import Message

    async with session_factory() as db:
        s1 = Shipment(
            tenant_key_hash=hash_api_key("k"),
            ndr_id="NDR-M1",
            awb="DLV-M1",
            brand="Wakefit",
            reason_code="ADDRESS_ISSUE",
            customer_name="Ananya",
            customer_phone="9876543210",
            address_line1="Flat 101",
            address_city="Pune",
            address_pincode="411021",
            resolution_status="active",
        )
        s2 = Shipment(
            tenant_key_hash=hash_api_key("k"),
            ndr_id="NDR-M2",
            awb="DLV-M2",
            brand="boAt",
            reason_code="COD_NOT_READY",
            customer_name="Rohan",
            customer_phone="9123456789",
            address_line1="Plot 4",
            address_city="Mumbai",
            address_pincode="400013",
            resolution_status="pending",
        )
        db.add_all([s1, s2])
        await db.flush()

        c1 = Conversation(
            shipment_id=s1.id,
            awb=s1.awb,
            tenant_key_hash=s1.tenant_key_hash,
            tms_api_key="k",
            status="active",
            mode="ai",
            detected_language="hinglish",
        )
        db.add(c1)
        await db.flush()
        db.add(
            Message(
                conversation_id=c1.id,
                sender="customer",
                text="Kal bhej do",
                redacted_text="Kal bhej do",
                language="hinglish",
            )
        )
        await db.commit()

    test_app = FastAPI()
    test_app.include_router(ops_router)

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    async with httpx.AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        list_resp = await client.get("/api/ops/shipments")
        assert list_resp.status_code == 200
        items = {item["awb"]: item for item in list_resp.json()["items"]}
        assert items["DLV-M1"]["is_contacted"] is True
        assert items["DLV-M1"]["waiting_for_reply"] is True
        assert items["DLV-M2"]["is_contacted"] is False

        metrics_resp = await client.get("/api/ops/metrics")
        assert metrics_resp.status_code == 200
        m = metrics_resp.json()
        assert m["contacted"] == 1
        assert m["uncontacted"] == 1
        assert m["in_progress"] == 1
        assert m["pending_conversations"] == 1
