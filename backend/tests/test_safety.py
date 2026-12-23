from app.services.safety import (
    is_opt_out_message,
    mask_for_llm,
    redact_for_logs,
    violates_no_promise_policy,
)


def test_opt_out_variants():
    assert is_opt_out_message("STOP")
    assert is_opt_out_message("stop.")
    assert is_opt_out_message("stop bhejna band karo")
    assert is_opt_out_message("रुको")
    assert is_opt_out_message("நிறுத்து")
    assert not is_opt_out_message("Please come tomorrow morning")


def test_pii_masking_and_unit_roundtrip():
    raw = "Call 9876543210. Flat 302, Shanti Apartments, Sector 21, near SBI ATM, 560038"
    masked, ctx = mask_for_llm(raw, extra_pii=["9167021521", "Kavya Sharma"])
    assert "9876543210" not in masked
    assert "Flat 302" not in masked
    assert "[UNIT_1]" in masked
    assert ctx.restore("[UNIT_1], Shanti Apartments, Sector 21") == "Flat 302, Shanti Apartments, Sector 21"

    logged = redact_for_logs(raw, extra_pii=["Kavya Sharma"])
    assert "9876543210" not in logged
    assert "Flat 302" not in logged


def test_no_promise_policy_guard():
    assert violates_no_promise_policy("Sure, we will give you a 10% discount on this order.")
    assert violates_no_promise_policy("Your refund has been approved.")
    assert not violates_no_promise_policy(
        "I'm sorry, I cannot offer any discounts or refunds. Would you like to reschedule?"
    )
