from datetime import date

from app.services.validators import (
    detect_language,
    extract_address_parts,
    extract_candidate_pincode,
    normalize_slot,
    validate_reattempt_date,
)


def test_language_script_detection():
    assert detect_language("Please come tomorrow evening") == "en"
    assert detect_language("Main ghar pe nahi tha, parso subah theek hai") == "hinglish"
    assert detect_language("हाँ चाहिए, परसों शाम में आ जाइए।") == "hi"
    assert detect_language("ஆம் வேண்டும். நாளை மாலை வாருங்கள்.") == "ta"


def test_sunday_date_is_never_booked():
    # Fri Dec 25, 2026 + 2 = Sun Dec 27 -> shifts to Mon Dec 28
    res = validate_reattempt_date(day_offset=2, ref_date=date(2026, 12, 25))
    assert res.valid is True
    assert res.original_was_sunday is True
    assert res.sunday_shifted is True
    assert res.date_iso == "2026-12-28"

    # Explicit Sunday on day +3 cannot shift past +3 window -> rejected
    res_end = validate_reattempt_date(explicit_date="2026-12-27", ref_date=date(2026, 12, 24))
    assert res_end.valid is False
    assert res_end.original_was_sunday is True

    # Normal non-Sunday date passes cleanly
    ok = validate_reattempt_date(day_offset=1, ref_date=date(2026, 12, 24))
    assert ok.valid is True
    assert ok.date_iso == "2026-12-25"
    assert ok.sunday_shifted is False


def test_pincode_slot_and_address_extraction():
    assert extract_candidate_pincode("pincode 41102") == "41102"
    assert extract_candidate_pincode("பின்கோடு 641012") == "641012"
    assert normalize_slot("shaam") == "evening"
    assert normalize_slot("மதியம்") == "afternoon"

    line1, landmark, pin = extract_address_parts(
        "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102"
    )
    assert line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert landmark == "SBI ATM"
    assert pin == "41102"
