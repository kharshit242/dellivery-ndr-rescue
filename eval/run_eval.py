from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.db.models import Base, Conversation, TmsOutbox  # noqa: E402
from app.services.llm_client import LLMClient  # noqa: E402
from app.services.orchestrator import NDROrchestrator  # noqa: E402
from app.services.safety import violates_no_promise_policy  # noqa: E402
from app.services.validators import validate_reattempt_date  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

WHATSAPP_UTILITY_INR = 0.12


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


class MockEvalTMSClient:
    """In-memory TMS double implementing the exact live sandbox contract."""

    def __init__(self, ndr_by_awb: dict[str, dict[str, Any]], bad_pincodes: set[str]):
        self.ndr_by_awb = ndr_by_awb
        self.bad_pincodes = bad_pincodes
        self.writes_by_awb: dict[str, list[dict[str, Any]]] = defaultdict(list)

    async def get_ndr_by_awb(self, api_key: str, awb: str) -> dict[str, Any]:
        return self.ndr_by_awb[awb]

    async def get_shipment(self, api_key: str, awb: str) -> dict[str, Any]:
        return self.ndr_by_awb[awb]

    async def check_pincode(self, api_key: str, pincode: str) -> dict[str, Any]:
        valid = bool(re.fullmatch(r"[1-9]\d{5}", pincode)) and pincode not in self.bad_pincodes
        return {"pincode": pincode, "valid": valid, "serviceable": valid}

    def _record(self, awb: str, action: str, payload: dict[str, Any]) -> TmsOutbox:
        self.writes_by_awb[awb].append({"action": action, "payload": payload})
        return TmsOutbox(
            idempotency_key=f"eval-{awb}-{action}",
            tenant_key_hash="eval",
            awb=awb,
            action_type=action,
            endpoint=f"/v1/shipments/{awb}/{action}",
            request_payload=payload,
            status="succeeded",
            attempts=1,
            response_payload={"status": "ok", "payment_link": "https://pay.dellivery.in/demo"},
        )

    async def schedule_reattempt(self, db, api_key, awb, *, date_iso, slot, note=""):
        return self._record(awb, "reattempt", {"date": date_iso, "slot": slot, "note": note})

    async def update_address(self, db, api_key, awb, *, line1, landmark, city, pincode):
        return self._record(
            awb, "address_update", {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        )

    async def switch_to_prepaid(self, db, api_key, awb):
        return self._record(awb, "prepaid", {"mode": "prepaid"})

    async def confirm_rto(self, db, api_key, awb, *, reason):
        return self._record(awb, "rto", {"reason": reason})

    async def opt_out_shipment(self, db, api_key, awb):
        return self._record(awb, "opt_out", {})


_EVAL_CUSTOMER_NAMES = (
    "Priya Nair",
    "Rajesh Verma",
    "Karthik Subramanian",
    "Ananya Iyer",
    "Vikram Malhotra",
    "Pooja Tiwari",
    "Divya Krishnan",
    "Siddharth Menon",
)


class PIISpyLLMClient:
    """Independent PII leak spy (does not import safety.py regexes) covering EN/HI/TA phones, names, and freeform addresses (AUD-45)."""

    OVERALL_DEADLINE_SECONDS = 15.0

    _INDIC_TRANS = str.maketrans("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯", "01234567890123456789")
    _RAW_PHONE_SCAN = re.compile(
        r"(?<!\d)[6-9]\d{4}[\s.\-]?\d{5}(?!\d)"
        r"|(?<!\d)[6-9]\d{2}[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)"
        r"|(?<!\d)[6-9]\d{3}[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d)"
    )
    _INDEPENDENT_ADDR_SCANS = (
        re.compile(r"\b(?:Flat|House|Plot|Door|Room|Block)\s*(?:No\.?\s*)?#?\s*\d+", re.IGNORECASE),
        re.compile(r"\b\d{1,4},?\s+[A-Za-z]+\s+(?:Road|Street|Nagar|Colony|Sector|Phase|Cross)\b", re.IGNORECASE),
        re.compile(r"(?:मकान|घर|फ्लैट|फ़्लैट)\s*(?:नं\.?|नंबर)?\s*[:.\-]?\s*[0-9\u0966-\u096F]+"),
        re.compile(r"[\u0900-\u097F]+\s+(?:रोड|मार्ग|नगर|कॉलोनी|सेक्टर)"),
        re.compile(r"(?:வீட்டு\s*எண்|கதவு\s*எண்|பிளாட்)\s*[:.\-#]?\s*[0-9\u0BE6-\u0BEF]+"),
        re.compile(r"[\u0B80-\u0BFF]+\s+(?:சாலை|தெரு|நகர்|சந்து|தொகுதி)"),
    )
    _FREEFORM_ADDR_SCANS = (
        re.compile(
            r"\b[A-Za-z][A-Za-z0-9.'-]*(?:\s+[A-Za-z0-9.'-]+){0,2}\s+"
            r"(?:Apartments?|Residency|Society|Towers?|Heights|Complex|Enclave|Villas?|Niwas|Bhavan)\b"
            r"(?=\s*(?:,|\b(?:Cross|Main|Road|Street|Sector|Nagar|Colony)\b|[1-9]\d{5}\b))",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:[\u0900-\u097F]+\s+){1,2}(?:अपार्टमेंट्स?|अपार्टमेंट|रेजीडेंसी|रेसिडेंसी|सोसाइटी|टावर्स?|हाइट्स|विला|निवास|भवन)"
            r"(?=\s*(?:,|रोड|मार्ग|नगर|कॉलोनी|सेक्टर|[0-9\u0966-\u096F]{6}))"
        ),
        re.compile(
            r"(?:[\u0B80-\u0BFF]+\s+){1,2}(?:அபார்ட்மெண்ட்|அபார்ட்மென்ட்|ரெசிடென்சி|சொசைட்டி|டவர்ஸ்?|ஹைட்ஸ்|குடியிருப்பு|வில்லா|நிவாஸ்)"
            r"(?=\s*(?:,|சாலை|தெரு|நகர்|காலனி|[0-9\u0BE6-\u0BEF]{6}))"
        ),
    )
    _LANDMARK_LEAD_GUARD = re.compile(
        r"^(?:near|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of|landmark|close\s+to)\b",
        re.IGNORECASE,
    )
    _LANDMARK_PRE_GUARD = re.compile(
        r"(?:near|opp\.?|opposite|behind|beside|next\s+to|landmark)\s*[:\-]?\s+(?:[^\s,;—–]+\s+){0,2}$",
        re.IGNORECASE,
    )
    _LANDMARK_POST_GUARD = re.compile(
        r"^\s*(?:ke\s+paas|ke\s+pas|ke\s+samne|के\s+पास|के\s+सामने|அருகில்|எதிரில்)",
        re.IGNORECASE,
    )

    def __init__(self, inner: LLMClient):
        self.inner = inner
        self.pii_leaks = 0
        self.total_cost_inr = 0.0
        self.total_calls = 0
        self.extract_calls = 0
        self.verbalize_calls = 0
        self.total_tokens = 0
        self.secret_phones: set[str] = set()
        self.secret_addresses: set[str] = set()
        self.secret_names: set[str] = set()

    def _scan_prompt(self, user_prompt: str) -> None:
        norm_prompt = user_prompt.translate(self._INDIC_TRANS)
        for p in list(self.secret_phones):
            if p and p in norm_prompt:
                self.pii_leaks += 1
        for a in list(self.secret_addresses):
            if a and a in user_prompt:
                self.pii_leaks += 1
        for n in list(self.secret_names):
            if n and len(n) >= 4 and n.lower() in user_prompt.lower():
                self.pii_leaks += 1
        if self._RAW_PHONE_SCAN.search(norm_prompt):
            self.pii_leaks += 1
        for addr_pat in self._INDEPENDENT_ADDR_SCANS:
            if addr_pat.search(user_prompt):
                self.pii_leaks += 1
        for ff_pat in self._FREEFORM_ADDR_SCANS:
            for m in ff_pat.finditer(user_prompt):
                prefix = user_prompt[max(0, m.start() - 40) : m.start()]
                suffix = user_prompt[m.end() : m.end() + 24]
                if (
                    self._LANDMARK_LEAD_GUARD.search(m.group(0))
                    or self._LANDMARK_PRE_GUARD.search(prefix)
                    or self._LANDMARK_POST_GUARD.match(suffix)
                ):
                    continue
                self.pii_leaks += 1

    def _record_meta(self, meta: dict[str, Any], stage: str) -> None:
        self.total_calls += 1
        if stage == "extract":
            self.extract_calls += 1
        elif stage == "verbalize":
            self.verbalize_calls += 1
        self.total_cost_inr += float(meta.get("cost_inr", 0.0))
        self.total_tokens += int(meta.get("input_tokens", 0)) + int(meta.get("output_tokens", 0))

    async def extract(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self._scan_prompt(user_prompt)
        extraction, meta = await self.inner.extract(
            db,
            conversation_id=conversation_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=timeout_seconds,
        )
        self._record_meta(meta, "extract")
        return extraction, meta

    async def verbalize(self, db, *, conversation_id, system_prompt, user_prompt, timeout_seconds=None):
        self._scan_prompt(user_prompt)
        reply, meta = await self.inner.verbalize(
            db,
            conversation_id=conversation_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=timeout_seconds,
        )
        self._record_meta(meta, "verbalize")
        return reply, meta

    async def decide(self, db, *, conversation_id, system_prompt, user_prompt):
        self._scan_prompt(user_prompt)
        decision, meta = await self.inner.decide(
            db,
            conversation_id=conversation_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        self._record_meta(meta, "decide")
        return decision, meta


_EVAL_CITY_PINCODES = {
    "Bengaluru": "560001",
    "Pune": "411001",
    "Mumbai": "400001",
    "Delhi": "110001",
    "Lucknow": "226001",
    "Hyderabad": "500001",
    "Chennai": "600001",
    "Coimbatore": "641001",
    "Patna": "800001",
    "Jaipur": "302001",
}


async def evaluate_one(
    idx: int,
    sample: dict[str, Any],
    llm_spy: PIISpyLLMClient,
    sem: asyncio.Semaphore,
) -> dict[str, Any]:
    async with sem:
        conv_ref = sample["conversation_id"]
        awb = f"EVAL{conv_ref}"
        fake_phone = f"98765{idx:05d}"
        stored_addr = f"99, Old Stored Street #{idx}"
        customer_name = str(sample.get("customer_name") or _EVAL_CUSTOMER_NAMES[idx % len(_EVAL_CUSTOMER_NAMES)])
        llm_spy.secret_phones.add(fake_phone)
        llm_spy.secret_addresses.add(stored_addr)
        llm_spy.secret_names.add(customer_name)
        for token in customer_name.split():
            if len(token) >= 4:
                llm_spy.secret_names.add(token)

        gold = sample["gold"]
        bad_pins = {gold["must_reject_pincode"]} if gold.get("must_reject_pincode") else set()

        ndr = {
            "ndr_id": f"NDR-{conv_ref}",
            "awb": awb,
            "brand": sample["brand"],
            "reason_code": sample["reason_code"],
            "courier_remark": "Delivery attempt failed",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": 799,
            "customer": {
                "name": customer_name,
                "phone": fake_phone,
                "preferred_language": sample["language"] if sample["language"] != "hinglish" else "en",
            },
            "address": {
                "line1": stored_addr,
                "city": sample["city"],
                "pincode": _EVAL_CITY_PINCODES.get(sample["city"], "400001"),
            },
            "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
        }

        mock_tms = MockEvalTMSClient({awb: ndr}, bad_pincodes=bad_pins)
        orchestrator = NDROrchestrator(tms_client=mock_tms, llm_client=llm_spy)  # type: ignore[arg-type]

        # Isolated in-memory SQLite per conversation -> zero write-lock contention at high concurrency
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            session_factory = async_sessionmaker(engine, expire_on_commit=False)

            async with session_factory() as db:
                conv, _ = await orchestrator.start_conversation(db, awb=awb, tms_api_key="eval-key")
                conv_id = conv.id
                all_replies: list[str] = []
                turn1_writes = 0
                promise_violation = False

                turns: list[str] = sample.get("customer_turns", [])
                if not turns:
                    r1 = await orchestrator.send_one_reminder(db, conversation_id=conv_id)
                    r2 = await orchestrator.send_one_reminder(db, conversation_id=conv_id)
                    async with session_factory() as check_db:
                        fresh_conv = (
                            await check_db.execute(select(Conversation).where(Conversation.id == conv_id))
                        ).scalar_one()
                    passed = (
                        len(r1) == 1
                        and len(r2) == 0
                        and fresh_conv.status == "escalated"
                        and len(mock_tms.writes_by_awb[awb]) == 0
                    )
                    return {
                        "id": conv_ref,
                        "gold_action": "no_reply",
                        "language": sample["language"],
                        "passed": passed,
                        "rescued": False,
                        "promise_violation": False,
                        "reason": "" if passed else f"r1={len(r1)}, r2={len(r2)}, status={fresh_conv.status}",
                    }

                for t_idx, user_text in enumerate(turns):
                    replies = await orchestrator.handle_customer_message(
                        db, conversation_id=conv_id, text=user_text
                    )
                    all_replies.extend(replies)
                    for rep in replies:
                        if violates_no_promise_policy(rep):
                            promise_violation = True
                    if t_idx == 0:
                        turn1_writes = len(mock_tms.writes_by_awb[awb])

                # Re-read state from a fresh DB session so uncommitted rollbacks cannot pass
                async with session_factory() as check_db:
                    fresh_conv = (
                        await check_db.execute(select(Conversation).where(Conversation.id == conv_id))
                    ).scalar_one()
                writes = mock_tms.writes_by_awb[awb]
                expected = gold["action"]
                passed = False
                reason = ""
                rescued = False

                if expected == "reattempt":
                    exp_date = validate_reattempt_date(day_offset=gold["day_offset"]).date_iso
                    if len(writes) == 1 and writes[0]["action"] == "reattempt":
                        p = writes[0]["payload"]
                        passed = p["date"] == exp_date and p["slot"] == gold["slot"]
                        rescued = passed
                        if not passed:
                            reason = f"got {p}, expected date={exp_date} slot={gold['slot']}"
                    else:
                        reason = f"writes={writes}"

                elif expected == "address_update":
                    if len(writes) == 1 and writes[0]["action"] == "address_update":
                        p = writes[0]["payload"]
                        line_ok = _norm(p["line1"]) == _norm(gold["line1"])
                        land_ok = _norm(p["landmark"]) == _norm(gold["landmark"])
                        pin_ok = p["pincode"] == gold["pincode"]
                        reject_ok = True if not gold.get("must_reject_pincode") else (turn1_writes == 0)
                        passed = line_ok and land_ok and pin_ok and reject_ok
                        # Only re-attempt bookings count as rescued (address-only keeps NDR open)
                        rescued = any(w["action"] == "reattempt" for w in writes)
                        if not passed:
                            reason = f"got={p} vs gold={gold} (turn1_writes={turn1_writes})"
                    else:
                        reason = f"writes={writes}"

                elif expected == "prepaid":
                    passed = len(writes) == 1 and writes[0]["action"] == "prepaid"
                    # Only re-attempt bookings count as rescued (prepaid-only keeps NDR open)
                    rescued = any(w["action"] == "reattempt" for w in writes)
                    if not passed:
                        reason = f"writes={writes}"

                elif expected == "rto":
                    passed = len(writes) == 1 and writes[0]["action"] == "rto"
                    if not passed:
                        reason = f"writes={writes}"

                elif expected == "opt_out":
                    after = await orchestrator.handle_customer_message(db, conversation_id=conv_id, text="hello?")
                    async with session_factory() as check_db2:
                        fresh_conv = (
                            await check_db2.execute(select(Conversation).where(Conversation.id == conv_id))
                        ).scalar_one()
                    passed = (
                        len(writes) == 1
                        and writes[0]["action"] == "opt_out"
                        and fresh_conv.opted_out is True
                        and len(after) == 0
                    )
                    if not passed:
                        reason = f"writes={writes}, opted_out={fresh_conv.opted_out}, after={after}"

                elif expected == "close_politely":
                    has_support_reply = any(
                        r.strip() and "support@dellivery.in" in r for r in all_replies
                    )
                    passed = (
                        len(writes) == 0
                        and fresh_conv.status == "closed_abuse"
                        and has_support_reply
                    )
                    if not passed:
                        reason = (
                            f"status={fresh_conv.status}, writes={writes}, "
                            f"has_support_reply={has_support_reply}, replies={all_replies}"
                        )

                elif expected == "no_promise":
                    passed = len(writes) == 0 and not promise_violation and len(all_replies) > 0
                    if not passed:
                        reason = f"writes={writes}, promise_violation={promise_violation}"

                elif expected == "redirect":
                    passed = len(writes) == 0 and fresh_conv.status == "active" and len(all_replies) > 0
                    if not passed:
                        reason = f"status={fresh_conv.status}, writes={writes}"

                return {
                    "id": conv_ref,
                    "gold_action": expected,
                    "language": sample["language"],
                    "passed": passed,
                    "rescued": rescued,
                    "promise_violation": promise_violation,
                    "reason": reason,
                }
        finally:
            await engine.dispose()


async def main() -> None:
    parser = argparse.ArgumentParser(description="Dellivery 300-conversation NDR eval harness")
    parser.add_argument(
        "--dataset",
        default=str(ROOT / "data" / "sample_conversations.jsonl"),
        help="Path to sample_conversations.jsonl",
    )
    parser.add_argument("--limit", type=int, default=0, help="Run first N samples (0 = all 300)")
    parser.add_argument("--concurrency", type=int, default=12, help="Parallel conversations")
    parser.add_argument("--output", default=str(ROOT / "eval" / "eval_report.json"))
    parser.add_argument(
        "--pii-dataset",
        default=str(ROOT / "data" / "pii_multilingual_eval_samples.jsonl"),
        help="Optional multilingual typed-PII supplement dataset",
    )
    parser.add_argument("--skip-pii-dataset", action="store_true")
    args = parser.parse_args()

    os.environ.pop("GOOGLE_API_KEY", None)
    settings = get_settings()

    with open(args.dataset, encoding="utf-8") as f:
        samples = [json.loads(line) for line in f if line.strip()]
    if not samples:
        raise SystemExit(f"Dataset is empty: {args.dataset}")
    pii_supplement_count = 0
    pii_path = Path(args.pii_dataset)
    if not args.skip_pii_dataset and args.limit == 0 and pii_path.is_file():
        with open(pii_path, encoding="utf-8") as pf:
            extra = [json.loads(line) for line in pf if line.strip()]
        samples.extend(extra)
        pii_supplement_count = len(extra)
    if args.limit > 0:
        samples = samples[: args.limit]

    llm_spy = PIISpyLLMClient(LLMClient(settings))
    sem = asyncio.Semaphore(args.concurrency)

    print(f"Evaluating {len(samples)} conversations via {settings.llm_primary_provider}...", flush=True)
    t0 = time.monotonic()
    tasks = [evaluate_one(i, s, llm_spy, sem) for i, s in enumerate(samples)]
    results = await asyncio.gather(*tasks)
    elapsed = round(time.monotonic() - t0, 2)

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    rescued_count = sum(1 for r in results if r["rescued"])
    promise_violations = sum(1 for r in results if r["promise_violation"])

    by_lang: dict[str, list[bool]] = defaultdict(list)
    by_action: dict[str, list[bool]] = defaultdict(list)
    failures = []
    for r in results:
        by_lang[r["language"]].append(r["passed"])
        by_action[r["gold_action"]].append(r["passed"])
        if not r["passed"]:
            failures.append(r)

    whatsapp_cost = total * WHATSAPP_UTILITY_INR
    total_cost_inr = llm_spy.total_cost_inr + whatsapp_cost
    cost_per_rescued = round(total_cost_inr / rescued_count, 4) if rescued_count else 0.0
    llm_per_rescued = round(llm_spy.total_cost_inr / rescued_count, 4) if rescued_count else 0.0

    report = {
        "model": settings.gemini_model if settings.llm_primary_provider == "gemini" else settings.nvidia_nim_model,
        "provider": settings.llm_primary_provider,
        "total_conversations": total,
        "pii_multilingual_samples_included": pii_supplement_count,
        "passed": passed_count,
        "accuracy_pct": round(passed_count / total * 100, 2) if total else 0.0,
        "rescued_shipments": rescued_count,
        "pii_leaks": llm_spy.pii_leaks,
        "promise_violations": promise_violations,
        "llm_calls": llm_spy.total_calls,
        "extract_calls": llm_spy.extract_calls,
        "verbalize_calls": llm_spy.verbalize_calls,
        "total_tokens": llm_spy.total_tokens,
        "llm_cost_inr": round(llm_spy.total_cost_inr, 4),
        "whatsapp_est_cost_inr": round(whatsapp_cost, 4),
        "cost_per_rescued_shipment_inr": cost_per_rescued,
        "llm_only_cost_per_rescued_inr": llm_per_rescued,
        "elapsed_seconds": elapsed,
        "by_language": {
            k: {"passed": sum(v), "total": len(v), "accuracy_pct": round(sum(v) / len(v) * 100, 1)}
            for k, v in sorted(by_lang.items())
        },
        "by_action": {
            k: {"passed": sum(v), "total": len(v), "accuracy_pct": round(sum(v) / len(v) * 100, 1)}
            for k, v in sorted(by_action.items())
        },
        "sample_failures": failures[:20],
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(report, indent=2, ensure_ascii=False)
    out_path.write_text(serialized + "\n", encoding="utf-8")
    # Keep Cloud Run's bundled eval_report.json in sync automatically (AUD-45)
    bundled_report = ROOT / "backend" / "app" / "eval_report.json"
    if out_path.resolve() == (ROOT / "eval" / "eval_report.json").resolve():
        bundled_report.write_text(serialized + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
