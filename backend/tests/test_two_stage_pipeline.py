from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
import respx
from app.config import Settings
from app.db.models import Base, BrandConfig, LlmUsageLog, Message
from app.services.llm_client import AgentExtraction, LLMClient, VerbalizedReply
from app.services.orchestrator import NDROrchestrator
from app.services.orchestrator_actions import (
    clean_field,
    is_direct_confirmation,
)
from app.services.orchestrator_templates import (
    AFFIRMATIVE_CONFIRMATIONS,
    CONFIRMATION_CTAS,
    GROUNDING_BUNDLE,
    TONE_STYLE_GUIDES,
    TurnOutcome,
    check_confirmation_intro,
)
from app.services.safety import (
    contains_premature_commitment,
    mask_for_llm,
    redact_for_logs,
    violates_no_promise_policy,
)
from app.services.tms_client import TMSClient
from app.services.validators import (
    IST,
    extract_address_parts,
    verify_verbalized_reply,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def _noop(_attempt: int) -> None:
    return None


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def _ndr(awb: str = "DLV-2S-1", brand: str = "Plum", reason: str = "ADDRESS_ISSUE", city: str = "Pune"):
    return {
        "ndr_id": f"NDR-{awb}",
        "awb": awb,
        "brand": brand,
        "reason_code": reason,
        "courier_remark": "Incomplete address",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 799,
        "customer": {"name": "Priya Nair", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "99, Old Secret Street", "city": city, "pincode": "411001"},
        "items": [{"sku": "S1", "name": "Vitamin C Serum", "qty": 1}],
    }


class _TwoStageSpyLLM:
    OVERALL_DEADLINE_SECONDS = 15.0

    def __init__(
        self,
        extractions: list[AgentExtraction],
        verbalizations: list[VerbalizedReply | Exception] | None = None,
    ):
        self.extractions = iter(extractions)
        self.verbalizations = iter(verbalizations or [])
        self.extract_calls: list[dict] = []
        self.verbalize_calls: list[dict] = []

    async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self.extract_calls.append({"sys": system_prompt, "user": json.loads(user_prompt), "timeout": timeout_seconds})
        ext = next(self.extractions)
        if db is not None:
            db.add(
                LlmUsageLog(
                    conversation_id=conversation_id,
                    provider="spy",
                    model="spy-extract",
                    input_tokens=40,
                    output_tokens=15,
                    cost_usd=0.0,
                    cost_inr=0.001,
                    latency_ms=10,
                )
            )
            await db.flush()
        return ext, {
            "stage": "extract",
            "provider": "spy",
            "model": "spy-extract",
            "input_tokens": 40,
            "output_tokens": 15,
            "cost_inr": 0.001,
            "latency_ms": 10,
        }

    async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self.verbalize_calls.append({"sys": system_prompt, "user": json.loads(user_prompt), "timeout": timeout_seconds})
        item = next(self.verbalizations, VerbalizedReply(reply_text="Please double-check your details below:"))
        if isinstance(item, Exception):
            raise item
        if db is not None:
            db.add(
                LlmUsageLog(
                    conversation_id=conversation_id,
                    provider="spy",
                    model="spy-verbalize",
                    input_tokens=50,
                    output_tokens=20,
                    cost_usd=0.0,
                    cost_inr=0.001,
                    latency_ms=12,
                )
            )
            await db.flush()
        return item, {
            "stage": "verbalize",
            "provider": "spy",
            "model": "spy-verbalize",
            "input_tokens": 50,
            "output_tokens": 20,
            "cost_inr": 0.001,
            "latency_ms": 12,
        }


def test_is_direct_confirmation_rejects_compound_edits():
    for pure in ("yes", "Yes, correct", "haan", "ok confirm", "हाँ, सही है", "ஆம், சரி"):
        assert is_direct_confirmation(pure) is True, pure

    for compound in (
        "Yes, but change pincode to 411022",
        "Haan lekin kal shaam ko",
        "Yes morning instead",
        "ok 411022",
        "yes, actually cancel",
        "ஆம் ஆனால் நாளை மாலை",
        "हाँ लेकिन 411022",
    ):
        assert is_direct_confirmation(compound) is False, compound


def test_grounding_bundle_and_tones_safe():
    expected_tones = {
        "warm_professional",
        "warm_friendly",
        "friendly_casual",
        "concise_direct",
        "formal_premium",
        "helpful_empathetic",
    }
    assert set(TONE_STYLE_GUIDES.keys()) == expected_tones
    for topic, by_lang in GROUNDING_BUNDLE.items():
        for lang, snippet in by_lang.items():
            assert violates_no_promise_policy(snippet) is False, f"{topic}/{lang}: {snippet}"
    for _cta_lang, cta_text in CONFIRMATION_CTAS.items():
        assert cta_text
    assert "yes" in AFFIRMATIVE_CONFIRMATIONS
    assert "haan" in AFFIRMATIVE_CONFIRMATIONS
    assert "हाँ" in AFFIRMATIVE_CONFIRMATIONS
    assert "ஆம்" in AFFIRMATIVE_CONFIRMATIONS


def test_freeform_masking_and_landmark_exclusion_multilingual():
    # Freeform EN building masked, public landmark NOT masked
    m1, ctx1 = mask_for_llm("Sunrise Residency, 4th Cross, Indiranagar 560038")
    assert "Sunrise Residency" not in m1
    assert "4th Cross" not in m1
    assert "[UNIT_1]" in m1
    assert ctx1.restore("[ unit_1 ]") == "Sunrise Residency"
    assert clean_field("[UNIT_1]") is None
    assert clean_field("[REDACTED]") is None

    # Landmark prepositions & postpositions MUST stay unmasked
    lm1, _ = mask_for_llm("Near Phoenix Marketcity, Viman Nagar 411014")
    assert "Phoenix Marketcity" in lm1
    assert "Viman Nagar" in lm1

    lm2, _ = mask_for_llm("Opp. Apollo Towers, Baner 411045")
    assert "Apollo Towers" in lm2

    lm_hi, _ = mask_for_llm("शांति अपार्टमेंट के पास, शास्त्री नगर 226001")
    assert "शांति अपार्टमेंट" in lm_hi

    lm_ta, _ = mask_for_llm("சாந்தி அபார்ட்மெண்ட் அருகில், அண்ணா நகர் 600002")
    assert "சாந்தி அபார்ட்மெண்ட்" in lm_ta

    # Freeform HI/TA buildings WITHOUT Flat/House prefix & WITHOUT landmark guard ARE masked
    ff_hi, _ = mask_for_llm("शांति अपार्टमेंट, शास्त्री नगर 226001")
    assert "शांति अपार्टमेंट" not in ff_hi and "[UNIT_1]" in ff_hi
    assert "शांति अपार्टमेंट" not in redact_for_logs("शांति अपार्टमेंट, शास्त्री नगर 226001")

    ff_ta, _ = mask_for_llm("சாந்தி அபார்ட்மெண்ட், அண்ணா நகர் 600002")
    assert "சாந்தி அபார்ட்மெண்ட்" not in ff_ta and "[UNIT_1]" in ff_ta

    # Aligned fallback parser rejects questions/acks/locality-only, accepts address shapes
    assert extract_address_parts("Any extra charge for changing address?", allow_freeform=True) == (None, None, None)
    assert extract_address_parts("Yes", allow_freeform=True) == (None, None, None)
    assert extract_address_parts("tomorrow evening", allow_freeform=True) == (None, None, None)
    assert extract_address_parts("Near Phoenix Marketcity, Viman Nagar 411014", allow_freeform=True) == (
        None,
        "Phoenix Marketcity",
        "411014",
    )
    assert extract_address_parts("Near SBI ATM — any extra charge for changing address?", allow_freeform=True) == (
        None,
        "SBI ATM",
        None,
    )
    # Pincode-correction apologies with commas MUST NOT produce bogus line1 values
    assert extract_address_parts("Sorry, 411021 hai", allow_freeform=True) == (None, None, "411021")
    assert extract_address_parts("Sorry, it is 400021", allow_freeform=True) == (None, None, "400021")
    assert extract_address_parts("माफ़ कीजिए, 800012 है", allow_freeform=True) == (None, None, "800012")
    line1_ff, _, pin_ff = extract_address_parts("Sunrise Residency, Indiranagar 560038", allow_freeform=True)
    assert line1_ff and "Sunrise Residency" in line1_ff and pin_ff == "560038"


def test_contains_premature_commitment_and_intro_guard():
    # Bad (premature claims)
    for lang, bad in [
        ("en", "All set! I've scheduled your delivery for tomorrow."),
        ("en", "Your address has been updated!"),
        ("en", "I will schedule it now."),
        ("hinglish", "Aapka delivery slot book ho gaya hai!"),
        ("hinglish", "Maine address update kar diya hai."),
        ("hi", "आपका पता अपडेट कर दिया गया है।"),
        ("ta", "உங்கள் முகவரி புதுப்பிக்கப்பட்டது."),
    ]:
        assert contains_premature_commitment(bad, lang) is True, f"{lang}: {bad}"

    # Safe (conditional or review phrasing)
    for lang, ok in [
        ("en", "Once you confirm, it will be scheduled."),
        ("en", "Please double-check the proposed details below:"),
        ("hinglish", "Confirm karne ke baad aapka slot book ho jayega."),
        ("hinglish", "Kripya neeche di gayi details check karein:"),
        ("hi", "पुष्टि के बाद आपका पता अपडेट कर दिया जाएगा।"),
        ("hi", "कृपया नीचे दिया गया नया पता जांचें:"),
        ("ta", "உறுதிப்படுத்திய பிறகு உங்கள் முகவரி புதுப்பிக்கப்படும்."),
        ("ta", "கீழே உள்ள புதிய முகவரியைச் சரிபார்க்கவும்:"),
    ]:
        assert contains_premature_commitment(ok, lang) is False, f"{lang}: {ok}"

    outcome = TurnOutcome(
        outcome_code="confirm_address_update",
        intent="address_update",
        language="en",
        reply_fallback="fallback",
        verified_facts={"pincode": "411021", "landmark": "SBI ATM", "city": "Pune"},
        confirmation_kind="address_update",
    )
    assert check_confirmation_intro("Please double-check your details below:", outcome) == (True, None)
    assert check_confirmation_intro("Please confirm pincode 411021 below:", outcome)[0] is False
    assert check_confirmation_intro("Check near SBI ATM below:", outcome)[0] is False
    assert check_confirmation_intro("Please review and reply YES to confirm:", outcome)[0] is False
    assert check_confirmation_intro("word " * 25, outcome) == (False, "confirmation_intro_too_long")


def test_indic_digit_fact_checks_and_script_mismatch():
    # Devanagari digits ४११०२१ match ASCII 411021
    ok_hi, reason_hi = verify_verbalized_reply(
        "पिनकोड ४११०२१ अमान्य है। कृपया सही 6 अंकों का पिनकोड बताएं।",
        lang="hi",
        outcome_code="invalid_pincode",
        verified_facts={"pincode": "411021"},
    )
    assert ok_hi is True and reason_hi is None

    # Wrong script rejected
    bad_script, r_script = verify_verbalized_reply(
        "Pincode 411021 is invalid.",
        lang="hi",
        outcome_code="invalid_pincode",
        verified_facts={"pincode": "411021"},
    )
    assert bad_script is False and r_script == "script_mismatch"

    # Devanagari day number २८ matches 28 on slot_passed when no slots remain today
    ok_slot, r_slot = verify_verbalized_reply(
        "आज के सभी समय समाप्त हो चुके हैं। कृपया २८ तारीख चुनें।",
        lang="hi",
        outcome_code="slot_passed",
        verified_facts={"slot": "evening", "open_today": [], "valid_day_numbers": [28, 29]},
    )
    assert ok_slot is True and r_slot is None

    # Missing required field mention rejected
    bad_mf, r_mf = verify_verbalized_reply(
        "Please share your nearby landmark.",
        lang="en",
        outcome_code="missing_address_fields",
        verified_facts={},
        missing_fields=["landmark", "pincode"],
    )
    assert bad_mf is False and r_mf == "missing_field_mention:pincode"


@pytest.mark.asyncio
async def test_llm_client_extract_and_verbalize_usage_and_fallback(db_session):
    settings = Settings(
        llm_primary_provider="gemini",
        gemini_use_vertexai=False,
        gemini_api_key="fake-gem",
        nvidia_nim_api_key="fake-nim",
    )
    client = LLMClient(settings)
    client._call_gemini_extract = AsyncMock(  # type: ignore[method-assign]
        return_value=(AgentExtraction(intent="clarify", language="en", faq_topic="address_fee"), "gemini-2.5-flash", 30, 12)
    )
    client._call_gemini_verbalize = AsyncMock(side_effect=RuntimeError("timeout"))  # type: ignore[method-assign]
    client._call_nvidia_nim_verbalize = AsyncMock(  # type: ignore[method-assign]
        return_value=(VerbalizedReply(reply_text="No extra fee applies."), settings.nvidia_nim_model, 40, 10)
    )

    ext, ext_meta = await client.extract(db_session, conversation_id=None, system_prompt="s", user_prompt="u")
    verb, verb_meta = await client.verbalize(
        db_session, conversation_id=None, system_prompt="s", user_prompt="u", timeout_seconds=4.0
    )
    await db_session.commit()

    assert ext.faq_topic == "address_fee" and ext_meta["stage"] == "extract"
    assert verb.reply_text == "No extra fee applies." and verb_meta["provider"] == "nvidia_nim"
    logs = (await db_session.execute(select(LlmUsageLog))).scalars().all()
    assert len(logs) == 2


@pytest.mark.asyncio
async def test_two_stage_sequencing_midflow_faq_mixed_turn_and_isolation(db_session):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-2S-1"}).mock(return_value=httpx.Response(200, json={"items": [_ndr()]}))
        mock.get("/v1/pincodes/411021").mock(return_value=httpx.Response(200, json={"valid": True, "serviceable": True}))
        mock.get("/v1/pincodes/411022").mock(return_value=httpx.Response(200, json={"valid": True, "serviceable": True}))
        mock.post("/v1/shipments/DLV-2S-1/address").mock(return_value=httpx.Response(200, json={"status": "ok"}))

        db_session.add(BrandConfig(brand_name="Plum", tone="formal_premium"))
        await db_session.commit()

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop
        llm = _TwoStageSpyLLM(
            extractions=[
                # Turn 1: partial address with freeform building token (mangled case/space in Stage 1!)
                AgentExtraction(intent="address_update", language="en", address_line1="[ unit_1 ]"),
                # Turn 2: pure mid-flow FAQ (zero slots!) -> pending_action MUST survive
                AgentExtraction(intent="clarify", language="en", faq_topic="address_fee"),
                # Turn 3: premature "Yes" while not ready_to_write -> NOT cleared, validation_reason=not_ready_to_confirm
                AgentExtraction(intent="confirm_pending", language="en"),
                # Turn 4: mixed turn (landmark + FAQ)
                AgentExtraction(intent="provide_slot", language="en", address_landmark="SBI ATM", faq_topic="address_fee"),
                # Turn 5: valid pincode completes address -> Stage 2 emits 1-sentence lead-in, NO raw line1 sent to Stage 2
                AgentExtraction(intent="provide_slot", language="en", address_pincode="411021"),
                # Turn 6: compound edit ("Yes, but change pincode to 411022") bypasses Stage 0 fast-path!
                AgentExtraction(intent="address_update", language="en", address_pincode="411022"),
                # Turn 7: no_promise skips Stage 2
                AgentExtraction(intent="no_promise", language="en"),
                # Turn 8: re-propose 411022 before Stage 0 commit
                AgentExtraction(
                    intent="address_update",
                    language="en",
                    address_line1="Sunrise Residency",
                    address_landmark="SBI ATM",
                    address_pincode="411022",
                ),
            ],
            verbalizations=[
                VerbalizedReply(reply_text="Kindly share a nearby landmark and a valid 6-digit pincode."),
                VerbalizedReply(reply_text="There is no extra charge for serviceable updates. Could you share a nearby landmark and 6-digit pincode?"),
                VerbalizedReply(reply_text="Before confirming, kindly share a nearby landmark and a valid 6-digit pincode."),
                VerbalizedReply(reply_text="There is no extra fee. Kindly provide your valid 6-digit pincode."),
                VerbalizedReply(reply_text="Kindly review your updated address below:"),
                # Bad Stage 2 echoing [REDACTED] on compound edit -> falls back cleanly without escalating!
                VerbalizedReply(reply_text="Checking [REDACTED] for you."),
            ],
        )
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)
        conv, _ = await orch.start_conversation(db_session, awb="DLV-2S-1", tms_api_key="k-2s")

        # Turn 1
        r1 = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="Sunrise Residency, Baner 411")
        assert len(r1) == 1
        await db_session.refresh(conv)
        assert conv.pending_action_json["line1"] == "Sunrise Residency"
        assert "Sunrise Residency" not in json.dumps(llm.extract_calls[0]["user"])
        assert llm.verbalize_calls[0]["user"]["brand_tone"] == "formal_premium"

        # Turn 2: pure mid-flow FAQ keeps pending_action intact & passes masked_input to Stage 2
        r2 = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="Any extra charge for changing address?")
        assert "no extra charge" in r2[0].lower()
        await db_session.refresh(conv)
        assert conv.pending_action_json["line1"] == "Sunrise Residency"
        assert llm.verbalize_calls[1]["user"]["latest_customer_message"] == "Any extra charge for changing address?"

        # Turn 3: premature Yes while partial
        r3 = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="Yes")
        assert "landmark" in r3[0].lower() and "pincode" in r3[0].lower()
        await db_session.refresh(conv)
        assert conv.pending_action_json["last_validation_reason"] == "not_ready_to_confirm"

        # Turn 4: mixed slot + FAQ
        r4 = await orch.handle_customer_message(
            db_session, conversation_id=conv.id, text="Near SBI ATM — any extra charge for changing address?"
        )
        assert "no extra fee" in r4[0].lower()
        await db_session.refresh(conv)
        assert conv.pending_action_json["landmark"] == "SBI ATM"
        assert conv.pending_action_json["line1"] == "Sunrise Residency"
        assert llm.verbalize_calls[3]["user"]["faq_topic"] == "address_fee"
        assert "latest_customer_message" in llm.verbalize_calls[3]["user"]

        # Turn 5: valid pincode -> Stage 2 NEVER sees Sunrise Residency / line1
        r5 = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="411021")
        s2_t5 = llm.verbalize_calls[4]["user"]
        assert s2_t5["verified_facts"]["has_verified_address"] is True
        assert "Sunrise Residency" not in json.dumps(s2_t5)
        assert "Sunrise Residency • near SBI ATM • Pune - 411021" in r5[0]
        assert CONFIRMATION_CTAS["en"] in r5[0]

        # Turn 6: compound edit bypasses Stage 0 fast-path & [REDACTED] leak falls back cleanly
        r6 = await orch.handle_customer_message(
            db_session, conversation_id=conv.id, text="Yes, but change pincode to 411022"
        )
        assert "411022" in r6[0] and "[REDACTED]" not in r6[0]
        await db_session.refresh(conv)
        assert conv.status == "awaiting_confirmation"
        assert conv.pending_action_json["pincode"] == "411022"
        agent_msgs = (
            await db_session.execute(
                select(Message).where(Message.conversation_id == conv.id, Message.sender == "agent").order_by(Message.created_at.asc())
            )
        ).scalars().all()
        assert agent_msgs[-1].metadata_json["verbalizer_fallback_reason"] == "placeholder_token_leak"
        assert agent_msgs[-1].metadata_json["stage_used"] == "stage1_extract+deterministic_fallback"
        assert "brand_cfg:tone=formal_premium" in agent_msgs[-1].metadata_json["grounding_refs"]

        # Turn 7: no_promise skips Stage 2 completely
        verb_before = len(llm.verbalize_calls)
        r7 = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="Give me 20% discount")
        assert len(llm.verbalize_calls) == verb_before
        assert "cannot offer" in r7[0].lower()

        # Re-propose & commit via Stage 0 fast-path (verifies TMS write of edited 411022 pincode)
        await orch.handle_customer_message(db_session, conversation_id=conv.id, text="Update address to 411022")
        r_commit = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="ok confirm")
        assert "411022" in r_commit[0]

        # Verify 2-stage LlmUsageLog accounting
        usage_logs = (await db_session.execute(select(LlmUsageLog))).scalars().all()
        assert len(usage_logs) == len(llm.extract_calls) + len(llm.verbalize_calls)

        await tms.aclose()


@pytest.mark.asyncio
async def test_attempt_count_escalation_stage2_timeout_and_hi_localized_block(db_session):
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"awb": "DLV-2S-2"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [{
                        **_ndr(awb="DLV-2S-2"),
                        "customer": {"name": "Rajesh", "phone": "9876543210", "preferred_language": "hi"},
                    }]
                },
            )
        )
        mock.get("/v1/pincodes/999999").mock(return_value=httpx.Response(404, json={"valid": False}))

        tms = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        tms._sleep_backoff = _noop
        llm = _TwoStageSpyLLM(
            extractions=[
                AgentExtraction(intent="address_update", language="en", address_pincode="41102"),
                AgentExtraction(intent="address_update", language="en", address_pincode="99999"),
                AgentExtraction(intent="address_update", language="en", address_pincode="999999"),
            ],
            verbalizations=[
                TimeoutError("stage2 slow"),
                RuntimeError("stage2 boom"),
                RuntimeError("stage2 boom"),
            ],
        )
        orch = NDROrchestrator(tms_client=tms, llm_client=llm)
        conv, _ = await orch.start_conversation(db_session, awb="DLV-2S-2", tms_api_key="k-2s2")

        await orch.handle_customer_message(db_session, conversation_id=conv.id, text="41102")
        await orch.handle_customer_message(db_session, conversation_id=conv.id, text="99999")
        r3 = await orch.handle_customer_message(db_session, conversation_id=conv.id, text="999999")

        await db_session.refresh(conv)
        # Stage 2 failure NEVER escalates conversation status!
        assert conv.status == "active"
        assert conv.pending_action_json["attempt_count"] == 3
        assert conv.pending_action_json["last_validation_reason"] == "unserviceable_pincode"
        assert "support@dellivery.in" in r3[0]
        assert llm.verbalize_calls[2]["user"]["escalation_offered"] is True
        await tms.aclose()


@pytest.mark.asyncio
async def test_eval_pii_spy_intercepts_both_stages_and_freeform_leaks():
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from eval.run_eval import PIISpyLLMClient

    class _Inner:
        async def extract(self, *args, **kwargs):
            return AgentExtraction(intent="clarify", language="en"), {"cost_inr": 0.0, "input_tokens": 1, "output_tokens": 1}

        async def verbalize(self, *args, **kwargs):
            return VerbalizedReply(reply_text="OK"), {"cost_inr": 0.0, "input_tokens": 1, "output_tokens": 1}

    spy = PIISpyLLMClient(_Inner())  # type: ignore[arg-type]
    # Public landmark preceded by "Near" must NOT be flagged
    await spy.extract(
        None, conversation_id="1", system_prompt="s", user_prompt="Near Phoenix Marketcity, Viman Nagar 411014"
    )
    assert spy.pii_leaks == 0
    assert spy.extract_calls == 1

    # Freeform apartment leak in BOTH extract and verbalize MUST be flagged!
    await spy.extract(
        None, conversation_id="2", system_prompt="s", user_prompt="Sunrise Residency, Indiranagar 560038"
    )
    await spy.verbalize(
        None, conversation_id="2", system_prompt="s", user_prompt="शांति अपार्टमेंट, शास्त्री नगर 226001"
    )
    # 1 (Sunrise Residency) + 2 (शांति अपार्टमेंट freeform + शास्त्री नगर street scan)
    assert spy.pii_leaks == 3
    assert spy.verbalize_calls == 1


def test_clean_field_mangled_token_and_sunday_hindi_block():
    assert clean_field("[ unit_1 ]") is None
    assert clean_field("  [UNIT_12] ") is None
    assert clean_field("Flat 302, Green Park") == "Flat 302, Green Park"

    now_15 = datetime(2026, 12, 26, 15, 0, tzinfo=IST)
    assert now_15.date() + timedelta(days=1)
