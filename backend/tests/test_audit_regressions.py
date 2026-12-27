from __future__ import annotations

import asyncio

import httpx
import pytest
import pytest_asyncio
import respx
from app.api.chat_routes import router as chat_router
from app.api.ops_routes import router as ops_router
from app.config import get_settings
from app.db.models import Base, BrandConfig, Conversation, Message, Shipment, TimelineEvent, TmsOutbox
from app.db.session import get_db
from app.services.orchestrator import NDROrchestrator
from app.services.poller import retry_failed_outbox_writes
from app.services.safety import is_opt_out_message, mask_for_llm, violates_no_promise_policy
from app.services.security import OpsUser, SecurityMiddleware, create_chat_token, create_ops_token
from app.services.tms_client import TMSClient, TMSClientError, hash_api_key
from app.services.validators import detect_language, extract_reattempt_parts
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def _noop(_attempt: int) -> None:
    return None


class _NoCallLLM:
    OVERALL_DEADLINE_SECONDS = 15.0

    async def extract(self, *args, **kwargs):
        raise AssertionError("LLM extract should not be called during deterministic regression tests")

    async def verbalize(self, *args, **kwargs):
        raise AssertionError("LLM verbalize should not be called during deterministic regression tests")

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


def _ops_headers() -> dict[str, str]:
    token, _ = create_ops_token(OpsUser(email="test@dellivery.com", name="NDR Desk Ops"), get_settings())
    return {"Authorization": f"Bearer {token}"}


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

        async def do_start():
            async with session_factory() as db:
                return await orch.start_conversation(db, awb="DLV-STOP1", tms_api_key="key-stop")

        started = await asyncio.gather(*[do_start() for _ in range(4)])
        conv_ids = {c.id for c, _ in started}
        assert len(conv_ids) == 1
        conv_id = next(iter(conv_ids))

        # Verify TMS API key is encrypted in raw SQLite storage (AUD-13)
        async with session_factory() as db:
            raw_val = (
                await db.execute(text("SELECT tms_api_key FROM conversations WHERE id = :cid"), {"cid": conv_id})
            ).scalar_one()
            assert raw_val.startswith("enc:v1:") and "key-stop" not in raw_val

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
async def test_ops_auth_tenant_isolation_phone_reveal_and_brand_validation(session_factory, monkeypatch):
    monkeypatch.setenv("TMS_API_KEY", "tenant-a-key")
    monkeypatch.setenv("OPS_ADMIN_PASSWORD", "TestAdminPassword!2026")
    get_settings.cache_clear()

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
        s_a = Shipment(
            tenant_key_hash=hash_api_key("tenant-a-key"),
            ndr_id="NDR-A",
            awb="DLV-SHARED",
            brand="NoRTOBrand",
            reason_code="CUSTOMER_REFUSED",
            customer_name="Riya Sen",
            customer_phone="9876543210",
            address_line1="12, Park Street",
            address_city="Kolkata",
            address_pincode="700016",
            resolution_status="active",
        )
        s_b = Shipment(
            tenant_key_hash=hash_api_key("tenant-b-key"),
            ndr_id="NDR-B",
            awb="DLV-SHARED",
            brand="Wakefit",
            reason_code="ADDRESS_ISSUE",
            customer_name="Other Tenant",
            customer_phone="9999999999",
            address_line1="99, Other Road",
            address_city="Delhi",
            address_pincode="110001",
            resolution_status="rescued",
        )
        db.add_all([s_a, s_b])
        await db.flush()
        c_a = Conversation(
            shipment_id=s_a.id,
            awb=s_a.awb,
            tenant_key_hash=s_a.tenant_key_hash,
            tms_api_key="tenant-a-key",
            status="active",
            mode="ai",
            detected_language="en",
        )
        db.add(c_a)
        await db.flush()
        db.add(
            Message(
                conversation_id=c_a.id,
                sender="customer",
                text="Please help",
                redacted_text="Please help",
                language="en",
            )
        )
        await db.commit()
        conv_id = c_a.id

    test_app = FastAPI()
    test_app.add_middleware(SecurityMiddleware, max_body_bytes=4096, rate_limit_per_min=100)
    test_app.include_router(ops_router)
    test_app.include_router(chat_router)
    tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
    test_app.state.tms_client = tms
    test_app.state.orchestrator = NDROrchestrator(tms_client=tms, llm_client=_NoCallLLM())

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    async with httpx.AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        # 1. Unauthenticated ops & chat calls blocked with 401 (AUD-01)
        assert (await client.get("/api/ops/shipments")).status_code == 401
        assert (await client.get("/api/ops/metrics")).status_code == 401
        assert (await client.post("/api/ops/shipments/DLV-SHARED/reveal-phone")).status_code == 401
        assert (await client.get(f"/api/chat/{conv_id}")).status_code == 401

        # 2. Login returns valid Bearer token
        login = await client.post(
            "/api/ops/auth/login",
            json={"email": "test@dellivery.com", "password": "TestAdminPassword!2026"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # 3. Tenant isolation: only Tenant A shipment returned (AUD-19)
        q_resp = await client.get("/api/ops/shipments", headers=headers)
        assert q_resp.status_code == 200
        assert q_resp.json()["total_matching"] == 1
        assert q_resp.json()["items"][0]["customer_name"] == "Riya Sen"

        # 4. LIKE wildcard '%' treated literally (AUD-38)
        like_resp = await client.get("/api/ops/shipments?q=%25", headers=headers)
        assert like_resp.status_code == 200
        assert like_resp.json()["total_matching"] == 0

        # 5. POST /reveal-phone returns phone and logs server-derived actor (AUD-01, AUD-25)
        rev = await client.post("/api/ops/shipments/DLV-SHARED/reveal-phone", headers=headers)
        assert rev.status_code == 200
        assert rev.json()["customer_phone"] == "9876543210"
        assert rev.json()["revealed_by"] == "test@dellivery.com"

        async with session_factory() as db:
            ev = (
                await db.execute(select(TimelineEvent).where(TimelineEvent.event_type == "pii_phone_revealed"))
            ).scalar_one()
            assert ev.details_json.get("actor_email") == "test@dellivery.com"

        # 6. Manual override enforces brand allowed_actions
        act_resp = await client.post(
            "/api/ops/shipments/DLV-SHARED/manual-action",
            headers=headers,
            json={"action": "rto", "reason": "Customer refused"},
        )
        assert act_resp.status_code == 403

        # 7. Brand policy rejects bogus actions, languages, empty tone (AUD-18)
        bad_brand = await client.patch(
            "/api/ops/brands/NoRTOBrand",
            headers=headers,
            json={"tone": "", "allowed_actions": ["bogus"], "supported_languages": []},
        )
        assert bad_brand.status_code == 422

        # 8. Unknown conversation remind returns 404 (AUD-38)
        rem_404 = await client.post("/api/ops/conversations/does-not-exist/remind", headers=headers)
        assert rem_404.status_code == 404

        # 9. Scoped chat token allows reading own thread; empty message returns 422; oversized returns 413 (AUD-01, 20, 38)
        ctok = create_chat_token(conv_id, get_settings())
        chat_ok = await client.get(f"/api/chat/{conv_id}", headers={"X-Chat-Token": ctok})
        assert chat_ok.status_code == 200
        empty_msg = await client.post(
            f"/api/chat/{conv_id}/messages",
            headers={"X-Chat-Token": ctok},
            json={"text": "   "},
        )
        assert empty_msg.status_code == 422
        big_msg = await client.post(
            f"/api/chat/{conv_id}/messages",
            headers={"X-Chat-Token": ctok},
            json={"text": "a" * 5000},
        )
        assert big_msg.status_code == 413

    await tms.aclose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_webhook_header_only_and_payload_validation(session_factory, monkeypatch):
    monkeypatch.setenv("TMS_WEBHOOK_SECRET", "super-secret-hook")
    monkeypatch.setenv("TMS_API_KEY", "wh-tenant-key")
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

    valid_payload = {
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
        assert (await client.post("/api/webhooks/tms", json=valid_payload)).status_code == 401
        # Query-string token rejected -> 401 (AUD-36)
        assert (await client.post("/api/webhooks/tms?token=super-secret-hook", json=valid_payload)).status_code == 401
        # Header secret accepted -> 200
        ok = await client.post(
            "/api/webhooks/tms",
            json=valid_payload,
            headers={"X-Webhook-Secret": "super-secret-hook"},
        )
        assert ok.status_code == 200 and ok.json() == {"status": "ingested", "awb": "DLV-WH1", "auto_started": False}

        # Malformed cod_amount & customer string -> 422 (AUD-04)
        bad_cod = await client.post(
            "/api/webhooks/tms",
            json={"awb": "DLV-BAD1", "cod_amount": "Rs 500"},
            headers={"X-Webhook-Secret": "super-secret-hook"},
        )
        assert bad_cod.status_code == 422

        bad_cust = await client.post(
            "/api/webhooks/tms",
            json={"awb": "DLV-BAD2", "customer": "not-a-dict"},
            headers={"X-Webhook-Secret": "super-secret-hook"},
        )
        assert bad_cust.status_code == 422

    await tms.aclose()
    get_settings.cache_clear()
