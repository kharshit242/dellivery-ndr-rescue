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
    assert violates_no_promise_policy("Aapko 10% discount mil jayega.")
    assert violates_no_promise_policy("Hum aapko refund de denge.")
    assert violates_no_promise_policy("Discount approve ho gaya hai.")
    assert violates_no_promise_policy("Free delivery kar denge.")
    assert violates_no_promise_policy("आपको छूट मिलेगा")
    assert violates_no_promise_policy("தள்ளுபடி வழங்கப்படும்")
    assert not violates_no_promise_policy(
        "I'm sorry, I cannot offer any discounts or refunds. Would you like to reschedule?"
    )
    assert not violates_no_promise_policy(
        "Maafi chahte hain, hum koi discount ya refund offer nahi kar sakte."
    )
    assert not violates_no_promise_policy("Sorry, aapko discount nahi mil jayega.")
    assert not violates_no_promise_policy("Hum refund nahi de denge.")
    assert not violates_no_promise_policy(
        "क्षमा कीजिए, मैं कोई छूट या रिफंड नहीं दे सकता।"
    )
    assert not violates_no_promise_policy(
        "மன்னிக்கவும், என்னால் தள்ளுபடி அல்லது பணத்தைத் திரும்பப் பெறுவதை வழங்க முடியாது."
    )
