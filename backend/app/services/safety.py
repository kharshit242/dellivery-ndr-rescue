from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

# 1-to-1 Unicode digit normalization (Devanagari ०-९, Tamil ௦-௯ -> ASCII 0-9)
_INDIC_DIGIT_TRANS = str.maketrans(
    "०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯",
    "01234567890123456789",
)

# Single source of truth for leaked placeholder/redaction tokens (case/whitespace tolerant)
PLACEHOLDER_TOKEN_RE = re.compile(
    r"\[\s*(?:SAVED_ADDRESS_LINE1|CUSTOMER_PII|REDACTED(?:_[A-Z_]+)?|UNIT_\d+)\s*\]",
    re.IGNORECASE,
)

# Indian mobile numbers: 10 digits starting 6-9, with optional +91/91/0 and spaces/hyphens/dots
_PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{4}[\s.\-]?\d{5}(?!\d)"
    r"|(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{2}[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)"
    r"|(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{3}[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Spelled-out / mixed-word digit tables for phone obfuscation (EN, Hinglish, HI, TA)
_STRONG_DIGIT_WORDS: dict[str, str] = {
    "zero": "0", "shunya": "0", "शून्य": "0", "जीरो": "0", "ज़ीरो": "0", "பூஜ்ஜியம்": "0",
    "one": "1", "ek": "1", "एक": "1", "ஒன்று": "1",
    "two": "2", "दो": "2", "இரண்டு": "2",
    "three": "3", "teen": "3", "tin": "3", "तीन": "3", "மூன்று": "3",
    "four": "4", "char": "4", "chaar": "4", "चार": "4", "நான்கு": "4",
    "five": "5", "panch": "5", "paanch": "5", "पांच": "5", "पाँच": "5", "ஐந்து": "5",
    "six": "6", "chhe": "6", "che": "6", "chah": "6", "छह": "6", "छः": "6", "ஆறு": "6",
    "seven": "7", "saat": "7", "sat": "7", "सात": "7", "ஏழு": "7",
    "eight": "8", "aath": "8", "ath": "8", "आठ": "8", "எட்டு": "8",
    "nine": "9", "nau": "9", "नौ": "9", "ஒன்பது": "9",
}
_WEAK_DIGIT_WORDS: dict[str, str] = {"oh": "0", "do": "2", "no": "9"}
_WORD_REPEAT_MULTIPLIERS: dict[str, int] = {"double": 2, "triple": 3}
_PHONE_TOKEN_RE = re.compile(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF0-9\u0966-\u096F\u0BE6-\u0BEF]+")
_PHONE_GAP_RE = re.compile(r"[\s.\-]*")
_SECTOR_PHASE_RE = re.compile(r"\b(?:Sector|Phase)\s*[-#]?\s*\d{1,3}[A-Za-z]?\b", re.IGNORECASE)

_D = r"[0-9\u0966-\u096F\u0BE6-\u0BEF]"

# English House / Flat / Plot / Block / Wing / Tower unit identifiers
_UNIT_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*(?:No\.?\s*)?#?\s*(?=[A-Za-z0-9/-]*\d)[A-Za-z0-9/-]+"
    r"|\b[A-Z](?:\s*-\s*|\s+)Wing\b(?:\s*,?\s*(?:Flat|No\.?)?\s*\d{1,5}[A-Za-z]?)?"
    r"|\bWing(?:\s*-\s*|\s+)[A-Z]\b(?:\s*,?\s*(?:Flat|No\.?)?\s*\d{1,5}[A-Za-z]?)?"
    r"|\bTower(?:\s*-\s*|\s+)(?:\d+[A-Za-z]?|[A-Z])\b(?:\s*,?\s*\d{1,5}[A-Za-z]?)?"
    r"|\b[A-Z]-\d{1,4}\b",
    re.IGNORECASE,
)

# Floor identifiers (e.g. "3rd floor", "2nd flr", "ground floor", "floor 4")
_FLOOR_RE = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)|ground|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|top|lower|upper|mezzanine)\s+(?:floor|flr\.?)\b"
    r"|\b(?:floor|flr\.?)\s*(?:no\.?\s*)?#?\s*\d{1,2}[A-Za-z]?\b",
    re.IGNORECASE,
)

# Two-to-three capitalized words immediately following [UNIT_N] with space or comma (e.g. "B wing 1203 Lodha Palava", "3rd floor, Lake View")
_POST_UNIT_SOCIETY_RE = re.compile(
    r"(\[(?:UNIT_\d+|REDACTED_UNIT)\](?:\s+|,\s+))([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){1,2})\b"
)
_POST_UNIT_SKIP_WORDS = {
    "near", "opp", "opposite", "behind", "beside", "landmark", "next", "road", "street",
    "salai", "veedhi", "theru", "sarani", "marg", "lane", "gali", "main", "cross",
    "mumbai", "pune", "delhi", "new", "bengaluru", "bangalore", "chennai", "hyderabad",
    "kolkata", "jaipur", "lucknow", "patna", "ahmedabad", "surat", "indore", "bhopal",
    "nagpur", "coimbatore", "kochi", "gurugram", "gurgaon", "noida", "thane", "chandigarh",
    "india", "maharashtra", "karnataka", "tamil", "nadu", "kerala", "telangana", "gujarat",
    "rajasthan", "sbi", "hdfc", "icici", "axis", "kotak", "atm", "bank", "temple", "school",
    "hospital", "station", "metro", "mall", "bus", "stop", "gate", "petrol", "pump", "church",
    "mosque", "college", "market", "circle", "signal", "junction", "flyover", "bridge",
    "railway", "office", "shop", "store", "hotel", "restaurant", "cafe", "pharmacy", "clinic",
    "salon", "bakery", "pincode", "pin", "sector", "phase", "deliver", "tomorrow", "today",
    "morning", "afternoon", "evening", "please", "pls", "thank", "thanks", "sorry", "call",
}

# Care-of / relation / honorific third-party names
_CARE_OF_NAME_RE = re.compile(
    r"(\b(?i:c\s*/\s*o|s\s*/\s*o|d\s*/\s*o|w\s*/\s*o|care\s+of)\s*\.?\s*:?\s*)"
    r"([A-Za-z][A-Za-z.']*(?:\s+[A-Za-z][A-Za-z.']*){0,2})\b"
)
_RELATION_NAME_EN_RE = re.compile(
    r"(\b(?i:(?:my|our|his|her|their|ask|with|from|for|to)\s+"
    r"(?:wife|husband|mother|mom|father|dad|son|daughter|brother|sister|friend|colleague|"
    r"neighbour|neighbor|roommate|flatmate|uncle|aunt|aunty|cousin|relative|spouse|partner|"
    r"bhai|behen|bahen|beta|beti|maa|papa|mama|chacha|bhabhi|dost)|"
    r"(?:mera|meri|mere|hamara|hamari)\s+(?:wife|husband|bhai|behen|bahen|beta|beti|dost|papa|maa|chacha|mama|bhabhi|padosi))\s+)"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b"
)
_HONORIFIC_NAME_RE = re.compile(
    r"(\b(?i:mr|mrs|ms|miss|dr|prof|shri|smt|sri|kumari)\.?\s+)"
    r"((?:[A-Z]\.?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b"
)

# Self-introduced customer names that differ from the stored shipment name
_INTRO_NAME_EN_RE = re.compile(
    r"(\b(?i:my\s+name\s+is|this\s+is|i\s+am|i'm|im|call\s+me)\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b"
)
_INTRO_NAME_HI_LATIN_RE = re.compile(
    r"(\bmera\s+naam\s+)([A-Za-z]+(?:\s+[A-Za-z]+){0,2})(?=\s+(?:hai|he)\b)"
    r"|(\bmain\s+)([A-Za-z]+(?:\s+[A-Za-z]+){0,2})(?=\s+bol\s+(?:raha|rahi)\b)",
    re.IGNORECASE,
)
_INTRO_NAME_HI_RE = re.compile(
    r"(मेरा\s+नाम\s+)([\u0900-\u097F]+(?:\s+[\u0900-\u097F]+){0,2})(?=\s*(?:है|,|\.|।|$))"
)
_INTRO_NAME_TA_RE = re.compile(
    r"(என்\s+பெயர்\s+)([\u0B80-\u0BFF]+(?:\s+[\u0B80-\u0BFF]+){0,2})(?=\s*(?:,|ஆகும்|\.|!|$))"
)
_NON_NAME_WORDS = {
    "home", "office", "here", "sorry", "not", "at", "in", "out", "away", "busy", "free",
    "travelling", "traveling", "calling", "speaking", "waiting", "available", "reachable",
    "interested", "ready", "confirmed", "ok", "okay", "sure", "fine", "good", "happy",
    "upset", "angry", "looking", "asking", "sending", "updating", "moving", "shifted",
    "mumbai", "pune", "delhi", "bengaluru", "bangalore", "chennai", "hyderabad", "kolkata",
    "jaipur", "lucknow", "patna", "flat", "house", "near", "opp", "opposite", "behind",
    "beside", "deliver", "delivery", "will", "can", "collect", "receive", "accept", "take",
    "stay", "stays", "lives", "said", "called", "wants", "is", "was", "has", "had", "also",
    "only", "just", "tomorrow", "today", "morning", "afternoon", "evening", "the", "a", "an",
    "my", "no", "yes", "floor", "flr", "salai", "veedhi", "theru", "road", "street",
}

# English bare house/building number + street/road/colony (e.g. "12, MG Road", "45/B Park Street", "14/2 Rajaji Salai")
_STREET_ADDR_RE = re.compile(
    r"\b\d{1,4}(?:st|nd|rd|th|[A-Za-z])?(?:[/\-]\d{1,4}[A-Za-z]?)?,?\s+"
    r"(?:(?!near\b|opp\.?\b|opposite\b|behind\b|beside\b|landmark\b)[A-Za-z0-9.'-]+\s+){0,3}"
    r"(?:Road|Rd\.?|Street|St\.?|Lane|Ln\.?|Avenue|Ave\.?|Marg|Cross|Main|Nagar|Colony|"
    r"Salai|Veedhi|Theru|Sarani|"
    r"Vihar|Enclave|Layout|Extension|Ext\.?|Park|Plaza|Square|Chowk|Bazar|Bazaar|Gali|"
    r"Society|Apartments?|Heights|Residency|Towers?|Complex|(?:Sector|Phase)(?:\s*[-#]?\s*\d{1,3}[A-Za-z]?)?)\b",
    re.IGNORECASE,
)

# Hindi (Devanagari) house/flat unit and street address patterns (AUD-09)
_HI_UNIT_RE = re.compile(
    rf"(?:मकान|घर|फ्लैट|फ़्लैट|प्लॉट|कमरा|ब्लॉक|हाउस|डोर)\s*(?:नं\.?|नंबर|संख्या|क्रमांक|#)?\s*[:.\-]?\s*{_D}+(?:[/\-][A-Za-z0-9\u0900-\u097F]+)?",
)
_HI_STREET_RE = re.compile(
    rf"(?:(?<!\w){_D}{{1,4}}(?:[/\-][A-Za-z0-9\u0900-\u097F]{{1,3}})?,?\s+)?"
    r"(?:[\u0900-\u097F.'\-]+\s+){1,3}"
    r"(?:रोड|मार्ग|गली|नगर|कॉलोनी|कालोनी|विहार|एन्क्लेव|लेआउट|पार्क|चौक|बाज़ार|बाजार|सोसाइटी|अपार्टमेंट्स?|हाइट्स|टावर्स?|सड़क|सेक्टर)",
)

# Tamil house/flat unit and street address patterns (AUD-09)
_TA_UNIT_RE = re.compile(
    rf"(?:வீட்டு\s*எண்|வீடு\s*எண்|கதவு\s*எண்|பிளாட்\s*எண்?|வீடு|பிளாட்|அறை|எண்)\s*[:.\-#]?\s*{_D}+(?:[/\-][A-Za-z0-9\u0B80-\u0BFF]+)?",
)
_TA_STREET_RE = re.compile(
    rf"(?:(?<!\w){_D}{{1,4}}(?:[/\-][A-Za-z0-9\u0B80-\u0BFF]{{1,3}})?,?\s+)?"
    r"(?:[\u0B80-\u0BFF.'\-]+\s+){1,3}"
    r"(?:சாலை|தெரு|நகர்|காலனி|அவென்யூ|பூங்கா|அபார்ட்மெண்ட்|குடியிருப்பு|வளாகம்|சந்து|தொகுதி)",
)

# Freeform building/apartment/society patterns WITHOUT Flat/House prefixes preceding cross/street/locality/pincode
_FREEFORM_EN_BUILDING_RE = re.compile(
    r"\b[A-Za-z][A-Za-z0-9.'-]*(?:\s+[A-Za-z0-9.'-]+){0,3}\s+"
    r"(?:Apartments?|Apts?\.?|Residency|Residencies|Society|Soc\.?|Towers?|Heights|"
    r"Complex|Enclave|Villas?|Mansions?|Arcades?|Bhavans?|Bhawans?|Niwas|Nivas|"
    r"Sadan|Chambers|Plaza|Gardens?|Meadows|Greens|Court|Estates?|Homes?|Heritage)\b"
    r"(?=\s*(?:,|\b(?:Cross|Main|Road|Rd\.?|Street|St\.?|Lane|Marg|Sector|Phase|Nagar|Colony|Layout|Ext\.?|Extension)\b|[1-9]\d{5}\b))",
    re.IGNORECASE,
)
_FREEFORM_HI_BUILDING_RE = re.compile(
    r"(?:[\u0900-\u097F.'\-]+\s+){1,3}"
    r"(?:अपार्टमेंट्स?|अपार्टमेंट|रेजीडेंसी|रेसिडेंसी|सोसाइटी|सोसायटी|टावर्स?|टावर|हाइट्स|कॉम्प्लेक्स|एन्क्लेव|विला|भवन|निवास|सदन)"
    rf"(?=\s*(?:,|रोड|मार्ग|गली|नगर|कॉलोनी|कालोनी|सेक्टर|{_D}{{6}}))",
)
_FREEFORM_TA_BUILDING_RE = re.compile(
    r"(?:[\u0B80-\u0BFF.'\-]+\s+){1,3}"
    r"(?:அபார்ட்மெண்ட்|அபார்ட்மென்ட்|ரெசிடென்சி|சொசைட்டி|டவர்ஸ்?|டவர்|ஹைட்ஸ்|காம்ப்ளக்ஸ்|வளாகம்|குடியிருப்பு|வில்லா|பவன்|நிவாஸ்)"
    rf"(?=\s*(?:,|சாலை|தெரு|நகர்|காலனி|சந்து|தொகுதி|{_D}{{6}}))",
)

# Landmark preposition/postposition context guards (NEVER mask public landmarks as [UNIT_N])
_LANDMARK_PRE_LEAD_RE = re.compile(
    r"^(?:near|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of|landmark|close\s+to|across\s+from)\b",
    re.IGNORECASE,
)
_LANDMARK_PRE_CTX_RE = re.compile(
    r"(?:^|[,.;!?\n—–])\s*(?:near|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of|landmark|close\s+to|across\s+from)"
    r"\s*[:\-]?\s+(?:[^\s,.;!?\n—–]+\s+){0,2}$"
    r"|\b(?:near|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of|landmark|close\s+to|across\s+from)"
    r"\s*[:\-]?\s+(?:[^\s,.;!?\n—–]+\s+){0,2}$",
    re.IGNORECASE,
)
_LANDMARK_POST_CTX_RE = re.compile(
    r"^\s*(?:ke\s+paas|ke\s+pas|ke\s+samne|ke\s+saamne|ke\s+piche|ke\s+peeche|"
    r"के\s+पास|के\s+सामने|के\s+पीछे|அருகில்|எதிரில்|பின்னால்)",
    re.IGNORECASE,
)
_FREEFORM_LEAD_STOPWORDS = {
    "it", "is", "at", "to", "in", "my", "the", "for", "from", "new", "updated", "address",
    "addr", "deliver", "delivery", "wrong", "correct", "please", "pls", "send", "share",
    "mera", "naye", "naya", "pata", "galat", "hai", "ko", "pe", "par", "mein", "ka", "ki", "ke",
    "पता", "मेरा", "नया", "है", "को", "पर", "में", "का", "की", "के", "पुதிய",
    "புதிய", "முகவரி", "என்", "தவறு",
}

# Common generic words excluded when splitting multi-word extra_pii into sub-tokens
_EXTRA_PII_TOKEN_STOPWORDS = {
    "user", "test", "customer", "order", "delivery", "eval", "mr", "mrs", "ms", "dr",
    "shri", "smt", "road", "street", "lane", "avenue", "marg", "cross", "main", "nagar",
    "colony", "vihar", "enclave", "layout", "extension", "park", "sector", "phase",
    "block", "flat", "house", "plot", "door", "room", "floor", "tower", "near", "opp",
    "opposite", "behind", "beside", "apartments", "apartment", "building", "lines", "civil",
}

# Deterministic STOP / Opt-out patterns (AUD-11)
_STOP_EXACT = {
    "stop",
    "stop stop",
    "stop now",
    "please stop",
    "stop please",
    "stop it",
    "unsubscribe",
    "optout",
    "opt-out",
    "opt out",
    "band karo",
    "band kar",
    "bandh karo",
    "रुको",
    "रोको",
    "रोकें",
    "रोकिए",
    "रोकिये",
    "कृपया रोकें",
    "बंद करो",
    "बंद करें",
    "कृपया बंद करो",
    "कृपया बंद करें",
    "நிறுத்து",
    "நிறுத்துங்கள்",
}

_STRONG_OPT_OUT_PHRASES = (
    "stop bhejna band karo",
    "message band karo",
    "msg band karo",
    "msg mat bhejo",
    "message mat bhejo",
    "messages band karo",
    "stop messaging",
    "stop kar do",
    "stop kardo",
    "stop texting",
    "stop whatsapp",
    "stop contacting",
    "stop sending",
    "no more messages",
    "no more texts",
    "remove my number",
    "take me off",
    "unsubscribe",
    "opt out",
    "opt-out",
    "मैसेज बंद करो",
    "मैसेज बंद करें",
    "संदेश बंद करें",
    "मैसेज मत भेजो",
    "संदेश मत भेजो",
    "मैसेज रोकें",
    "संदेश रोकें",
    "मुझसे संपर्क न करें",
    "செய்தி அனுப்ப வேண்டாம்",
    "மெசேஜ் அனுப்ப வேண்டாம்",
    "மெசேஜ் அனுப்பாதீர்கள்",
    "தொடர்பு கொள்ள வேண்டாம்",
)

_SOFT_MESSAGE_OPT_OUT_PHRASES = (
    "do not message",
    "don't message",
    "dont message",
    "do not text",
    "don't text",
    "dont text",
    "do not contact",
    "don't contact",
    "dont contact",
)

_CALL_OPT_OUT_PHRASES = (
    "stop calling",
    "do not call",
    "don't call",
    "dont call",
    "call mat karo",
    "phone mat karo",
    "कॉल मत करो",
    "அழைக்க வேண்டாம்",
)

_TIME_WINDOW_RE = re.compile(
    r"\b(?:before|after|till|until|between|around|at\s+\d|\d{1,2}\s*(?:am|pm)|"
    r"in\s+the\s+(?:morning|afternoon|evening)|morning|afternoon|evening|night)\b"
    r"|सुबह|दोपहर|शाम|காலை|மதியம்|மாலை",
    re.IGNORECASE,
)

_CALL_ALTERNATIVE_RE = re.compile(
    r"\b(?:whatsapp|text\s+me|message\s+me|msg\s+me|instead|leave|guard|security|watchman|"
    r"neighbour|neighbor|door|gate|reception|deliver|delivery|reschedule|reattempt|tomorrow|"
    r"morning|afternoon|evening|kal|parso|subah|dopahar|shaam)\b",
    re.IGNORECASE,
)

# Post-LLM no-promise guard (AUD-10)
_CLAUSE_SPLIT_RE = re.compile(
    r"[.!?\n।;]+|\b(?:but|however|lekin|par|magar)\b|लेकिन|परन्तु|ஆனால்"
    r"|,\s*(?=(?:you|we|i|they|our\s+team|the\s+brand|it)\b)",
    re.IGNORECASE,
)

_COMMERCIAL_CONCEPT_RE = re.compile(
    r"\b(?:discounts?|refunds?|cashback|free\s+delivery|free\s+shipping|waivers?|waive(?:\s+off)?|"
    r"vouchers?|coupons?|money\s+back|money\s+returned?|amount\s+returned?|"
    r"reverse\s+(?:the\s+|your\s+)?(?:amount|payment|charge|money)|"
    r"pay\s+(?:you\s+)?back|give\s+(?:you\s+)?back|"
    r"price\s+drop|compensation|chhoot|choot|"
    r"paise\s+wapas|paisa\s+wapas|paise\s+laut\w*|paisa\s+laut\w*|\d{1,2}\s*%\s*off)\b"
    r"|(?:₹|rs\.?|inr)\s*\d[\d,]*\s*back\b"
    r"|छूट|रिफंड|डिस्काउंट|कैशबैक|फ्री\s+डिलीवरी|पैसे\s+वापस|पैसा\s+वापस|रुपये\s+वापस"
    r"|தள்ளுபடி|பணம்\s+திருப்பி|ரீஃபண்ட்|கேஷ்பேக்|இலவச\s+டெலிவரி|ரூபாய்\s+திருப்பி",
    re.IGNORECASE,
)

_EXPLICIT_PROMISE_RE = re.compile(
    r"\b(?:can't\s+wait|cant\s+wait|"
    r"(?:will|shall|'ll)\s+(?:be\s+)?(?:give|offer|provide|process|issue|approve|grant|get|receive|waive|refund|discount|credit|send)|"
    r"(?:you\s+will|we\s+will|they\s+will|i\s+will|i'll|we'll)\s+(?:get|give|refund|discount|waive|offer|credit|process)|"
    r"has\s+been\s+approved|is\s+approved|will\s+be\s+(?:processed|issued|approved|credited|refunded|waived)|"
    r"(?<!nahi )(?<!nhi )(?:mil\s+jayega|milega|de\s+denge|kar\s+denge)|approve\s+ho\s+gaya)\b"
    r"|दूँगा|दूंगा|देंगे|दी\s+जाएगी|दिया\s+जाएगा|मिल\s+जाएगा|திருப்பித்\s*தரப்படும்|வழங்கப்படும்",
    re.IGNORECASE,
)

_STRICT_REFUSAL_RE = re.compile(
    r"\b(?:(?:cannot|can't|cant|unable\s+to|won't|will\s+not|do\s+not|not\s+(?:able\s+to|authorized\s+to|authorised\s+to|allowed\s+to|permitted\s+to|possible\s+to|eligible\s+for))"
    r"\s+(?:offer|give|provide|approve|process|issue|grant|waive|arrange|confirm|promise|apply|do|refund|discount|get|receive|avail|claim)|"
    r"no\s+(?:discount|discounts|refund|refunds|cashback|free\s+delivery|free\s+shipping|waiver|waivers|offer|offers)|"
    r"(?:discount|refund|cashback|free\s+delivery|chhoot|choot|waiver|offer)\s+(?:nahi|nhi)\s+(?:de|kar|mil|ho|possible|allowed)|"
    r"(?:de|kar|offer)\s+(?:nahi|nhi)\s+(?:sakt|paay|pay|possible)|"
    r"(?:nahi|nhi)\s+(?:de\s+sakt|kar\s+sakt|offer\s+kar|de\s+paay|possible|allowed))\b"
    r"|नहीं\s+(?:दे\s+सक|कर\s+सक|मिल\s+सक|संभव)|असमर्थ"
    r"|(?:தர|வழங்க|அளிக்க|செய்ய)\s+முடியாது|இயலாது",
    re.IGNORECASE,
)

_SUPPORT_REDIRECT_RE = re.compile(
    r"\b(?:(?:please\s+)?(?:contact|reach\s+out\s+to)\s+(?:the\s+)?(?:brand|customer|our\s+)?(?:support|care)|support@)\b"
    r"|संपर्क\s+करें|தொடர்பு\s+கொள்ள",
    re.IGNORECASE,
)

# False-confirmation guard (pre-commit turns must NEVER claim action is already done)
_SENTENCE_SPLIT_RE = re.compile(r"[^.!?\n।;]+[.!?\n।;]?")

_PAST_OR_DONE_COMMITMENT_RE: dict[str, re.Pattern[str]] = {
    "en": re.compile(
        r"\b(?:all\s+set|you(?:'re|\s+are)\s+all\s+set|done|sorted|taken\s+care\s+of|"
        r"(?:i|we)(?:'ve|\s+have)\s+(?:scheduled|rescheduled|booked|updated|changed|switched|sent|marked|cancelled|canceled|processed|submitted|confirmed|raised)|"
        r"(?:has|have)\s+been\s+(?:scheduled|rescheduled|booked|updated|changed|switched|sent|marked|cancelled|canceled|processed|submitted|confirmed)|"
        r"(?:is|are)\s+(?:now\s+)?(?:scheduled|rescheduled|booked|updated|changed|switched|sent|marked|cancelled|canceled|confirmed|locked\s+in))\b",
        re.IGNORECASE,
    ),
    "hinglish": re.compile(
        r"\b(?:done\s+hai|sab\s+set\s+hai|set\s+ho\s+gaya|"
        r"(?:update|schedule|reschedule|book|confirm|mark|cancel|switch)\s+(?:ho\s+gaya|ho\s+gayi|kar\s+diya)|"
        r"(?:bhej|kar)\s+diya(?:\s+hai)?|"
        r"ho\s+gaya(?:\s+hai)?|ho\s+gayi(?:\s+hai)?)\b",
        re.IGNORECASE,
    ),
    "hi": re.compile(
        r"(?:तय\s+कर\s+दिया(?:\s+गया)?(?!\s+जाए)|तय\s+हो\s+गया|अपडेट\s+कर\s+दिया(?:\s+गया)?(?!\s+जाए)|अपडेट\s+हो\s+गया|"
        r"बदल\s+दिया(?:\s+गया)?(?!\s+जाए)|बुक\s+हो\s+गया|बुक\s+कर\s+दिया(?:\s+गया)?(?!\s+जाए)|भेज\s+दिया(?:\s+गया)?(?!\s+जाए)|"
        r"दर्ज\s+कर\s+दिया(?:\s+गया)?(?!\s+जाए)|रद्द\s+कर\s+दिया(?:\s+गया)?(?!\s+जाए)|हो\s+गया\s+है|हो\s+गई\s+है|सब\s+तैयार\s+है)"
    ),
    "ta": re.compile(
        r"(?:புதுப்பிக்கப்பட்டது|புதுப்பிக்கப்பட்டுவிட்டது|மறுஅட்டவணை\s+செய்யப்பட்டது|"
        r"பதிவு\s+செய்யப்பட்டது|அனுப்பப்பட்டது|மாற்றப்பட்டது|ரத்து\s+செய்யப்பட்டது|"
        r"முடிந்துவிட்டது|உறுதி\s+செய்யப்பட்டது|திட்டமிடப்பட்டது)"
    ),
}

_FUTURE_COMMITMENT_RE: dict[str, re.Pattern[str]] = {
    "en": re.compile(
        r"\b(?:(?:will|shall|'ll)\s+(?:be\s+)?(?:scheduled|rescheduled|booked|updated|changed|switched|sent|marked|cancelled|canceled|schedule|reschedule|book|update|switch|cancel|mark))\b",
        re.IGNORECASE,
    ),
    "hinglish": re.compile(
        r"\b(?:kar\s+dunga|kar\s+doonga|kar\s+denge|bhej\s+dunga|bhej\s+denge|"
        r"(?:schedule|book|update|switch|cancel)\s+ho\s+jayega)\b",
        re.IGNORECASE,
    ),
    "hi": re.compile(
        r"(?:कर\s+दूँगा|कर\s+दूंगा|कर\s+देंगे|कर\s+दिया\s+जाएगा|हो\s+जाएगा|भेज\s+दिया\s+जाएगा)"
    ),
    "ta": re.compile(
        r"(?:புதுப்பிக்கப்படும்|மறுஅட்டவணை\s+செய்யப்படும்|அனுப்பப்படும்|மாற்றப்படும்|ரத்து\s+செய்யப்படும்)"
    ),
}

_CONDITIONAL_MARKER_RE = re.compile(
    r"\b(?:once|after|when|if|as\s+soon\s+as|pending|before|until|upon)\b"
    r"|\b(?:jaise\s+hi|jab\s+aap|agar\s+aap|confirm\s+karne\s+ke\s+baad|ha[a]?n\s+bolne\s+ke\s+baad|confirmation\s+ke\s+baad)\b"
    r"|पुष्टि\s+के\s+बाद|हाँ\s+लिखने\s+के\s+बाद|जैसे\s+ही\s+आप|यदि\s+आप|जब\s+आप"
    r"|உறுதிப்படுத்திய\s+பிறகு|உறுதிப்படுத்தினால்|நீங்கள்\s+உறுதிப்படுத்தினால்|ஆம்\s+என\s+அனுப்பிய\s+பிறகு",
    re.IGNORECASE,
)

_NEGATED_DONE_RE = re.compile(
    r"\b(?:not\s+yet|not\s+(?:scheduled|booked|updated|confirmed|changed|cancelled|canceled|done)|"
    r"isn't|aren't|haven't|hasn't|nothing\s+is|abhi\s+nahi|nhi\s+hua|nahi\s+hua)\b"
    r"|अभी\s+नहीं|नहीं\s+हुआ|இன்னும்\s+இல்லை",
    re.IGNORECASE,
)


@dataclass
class MaskContext:
    unit_map: dict[str, str] = field(default_factory=dict)

    def restore(self, text: str | None) -> str | None:
        if not text:
            return text
        out = text
        for token, original in self.unit_map.items():
            # token format: "[UNIT_N]"
            num = token[6:-1]
            pat = re.compile(rf"\[\s*unit\s*_\s*{re.escape(num)}\s*\]", re.IGNORECASE)
            def _restore_orig(_m: re.Match[str], orig: str = original) -> str:
                return orig

            out = pat.sub(_restore_orig, out)
        return out


def normalize_indic_digits(text: str) -> str:
    return text.translate(_INDIC_DIGIT_TRANS)


def _is_valid_indian_mobile(digits: str) -> bool:
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return len(digits) == 10 and digits[0] in "6789"


def _sub_word_phones(text: str, replacement: str) -> str:
    """Replaces phone numbers wholly or partly spelled out in EN/Hinglish/HI/TA words."""
    tokens = list(_PHONE_TOKEN_RE.finditer(text))
    if not tokens:
        return text

    spans_to_replace: list[tuple[int, int]] = []
    i = 0
    while i < len(tokens):
        run_digits = ""
        strong_count = 0
        run_start = tokens[i].start()
        run_end = tokens[i].end()
        j = i
        matched_any = False

        while j < len(tokens):
            if j > i and not _PHONE_GAP_RE.fullmatch(text[tokens[j - 1].end() : tokens[j].start()]):
                break
            raw_tok = tokens[j].group(0)
            low_tok = raw_tok.lower()
            norm_tok = normalize_indic_digits(raw_tok)

            if low_tok in _WORD_REPEAT_MULTIPLIERS and j + 1 < len(tokens):
                gap_next = text[tokens[j].end() : tokens[j + 1].start()]
                next_raw = tokens[j + 1].group(0)
                next_low = next_raw.lower()
                next_norm = normalize_indic_digits(next_raw)
                rep_digit = (
                    next_norm
                    if (next_norm.isdigit() and len(next_norm) == 1)
                    else _STRONG_DIGIT_WORDS.get(next_low) or _WEAK_DIGIT_WORDS.get(next_low)
                )
                if rep_digit and _PHONE_GAP_RE.fullmatch(gap_next):
                    mult = _WORD_REPEAT_MULTIPLIERS[low_tok]
                    run_digits += rep_digit * mult
                    strong_count += mult
                    run_end = tokens[j + 1].end()
                    matched_any = True
                    j += 2
                    continue

            if norm_tok.isdigit():
                run_digits += norm_tok
                strong_count += len(norm_tok)
                run_end = tokens[j].end()
                matched_any = True
                j += 1
            elif low_tok in _STRONG_DIGIT_WORDS:
                run_digits += _STRONG_DIGIT_WORDS[low_tok]
                strong_count += 1
                run_end = tokens[j].end()
                matched_any = True
                j += 1
            elif low_tok in _WEAK_DIGIT_WORDS:
                run_digits += _WEAK_DIGIT_WORDS[low_tok]
                run_end = tokens[j].end()
                matched_any = True
                j += 1
            else:
                break

        if matched_any and strong_count >= 3 and _is_valid_indian_mobile(run_digits):
            spans_to_replace.append((run_start, run_end))
            i = j
        else:
            i = j if matched_any else i + 1

    if not spans_to_replace:
        return text
    parts: list[str] = []
    last = 0
    for s, e in spans_to_replace:
        parts.append(text[last:s])
        parts.append(replacement)
        last = e
    parts.append(text[last:])
    return "".join(parts)


def _sub_phones(text: str, replacement: str) -> str:
    """Replaces ASCII, Devanagari, Tamil, and word-spelled phone numbers while preserving script."""
    norm = normalize_indic_digits(text)
    matches = list(_PHONE_RE.finditer(norm))
    if matches:
        parts: list[str] = []
        last = 0
        for m in matches:
            parts.append(text[last : m.start()])
            parts.append(replacement)
            last = m.end()
        parts.append(text[last:])
        out = "".join(parts)
    else:
        out = text
    return _sub_word_phones(out, replacement)


def _expand_extra_pii(extra_pii: list[str] | None) -> list[str]:
    """Builds exact phrases plus individual name tokens (longest first) from extra_pii."""
    if not extra_pii:
        return []
    candidates: set[str] = set()
    for raw in extra_pii:
        if not raw:
            continue
        item = raw.strip()
        if len(item) >= 3:
            candidates.add(item)
        if not re.search(r"[0-9\u0966-\u096F\u0BE6-\u0BEF]", item):
            for tok in re.findall(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]{3,}", item):
                if tok.lower() not in _EXTRA_PII_TOKEN_STOPWORDS:
                    candidates.add(tok)
    return sorted(candidates, key=len, reverse=True)


def _scrub_extra_pii(text: str, extra_pii: list[str] | None, replacement: str) -> str:
    out = text
    for item in _expand_extra_pii(extra_pii):
        if re.fullmatch(r"[A-Za-z]+", item):
            pattern = rf"\b{re.escape(item)}\b"
        else:
            pattern = re.escape(item)
        out = re.sub(pattern, replacement, out, flags=re.IGNORECASE)
    return out


def _trim_leading_stopwords(span_text: str, start: int) -> tuple[str, int]:
    """Trims leading filler words (e.g., 'It is Sunrise Residency' -> 'Sunrise Residency')."""
    cur_text = span_text
    cur_start = start
    while True:
        m = re.match(r"^([^\s]+)(\s+)", cur_text)
        if not m:
            break
        first_word = m.group(1).strip(",.:;").lower()
        if first_word in _FREEFORM_LEAD_STOPWORDS:
            step = len(m.group(0))
            cur_text = cur_text[step:]
            cur_start += step
        else:
            break
    return cur_text, cur_start


def _sub_pattern_skip_landmark(
    text: str, pattern: re.Pattern[str], make_replacement: Callable[[str], str]
) -> str:
    """Masks HI/TA street patterns while preserving landmark-preceded/followed spans without leading digits."""
    matches = list(pattern.finditer(text))
    if not matches:
        return text
    parts: list[str] = []
    last = 0
    for m in matches:
        span = m.group(0)
        if not re.match(rf"^\s*{_D}", span):
            prefix = text[max(0, m.start() - 48) : m.start()]
            suffix = text[m.end() : m.end() + 28]
            if (
                _LANDMARK_PRE_LEAD_RE.search(span)
                or _LANDMARK_PRE_CTX_RE.search(prefix)
                or _LANDMARK_POST_CTX_RE.match(suffix)
            ):
                continue
        parts.append(text[last : m.start()])
        parts.append(make_replacement(span))
        last = m.end()
    if last == 0:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _sub_freeform_buildings(
    text: str, pattern: re.Pattern[str], make_replacement: Callable[[str], str]
) -> str:
    """Masks freeform building/apartment/society names while skipping public landmark spans."""
    matches = list(pattern.finditer(text))
    if not matches:
        return text
    parts: list[str] = []
    last = 0
    for m in matches:
        raw_span = m.group(0)
        if raw_span.find("[UNIT_") != -1 or raw_span.find("[REDACTED") != -1 or raw_span.find("[CUSTOMER_PII") != -1:
            continue
        trimmed_span, adj_start = _trim_leading_stopwords(raw_span, m.start())
        if len(trimmed_span.split()) < 2:
            continue
        prefix = text[max(0, adj_start - 48) : adj_start]
        suffix = text[m.end() : m.end() + 28]
        if (
            _LANDMARK_PRE_LEAD_RE.search(trimmed_span)
            or _LANDMARK_PRE_CTX_RE.search(prefix)
            or _LANDMARK_POST_CTX_RE.match(suffix)
        ):
            continue
        parts.append(text[last:adj_start])
        parts.append(make_replacement(trimmed_span))
        last = m.end()
    if last == 0:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _clean_for_stop(text: str) -> str:
    """Strips emojis, symbols, and trailing/inline punctuation while keeping letters, digits, apostrophes."""
    raw = text.strip().lower().replace("’", "'")
    chars: list[str] = []
    for ch in raw:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N", "M"):
            chars.append(ch)
        elif ch in ("'", "-", " "):
            chars.append(ch)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def is_opt_out_message(text: str) -> bool:
    cleaned = _clean_for_stop(text)
    if not cleaned:
        return False

    if cleaned in _STOP_EXACT:
        return True

    if any(phrase in cleaned for phrase in _STRONG_OPT_OUT_PHRASES):
        return True

    if cleaned.startswith("stop "):
        rest = cleaned[5:].strip()
        if not rest.startswith(("by ", "at ", "near ")):
            stop_follow_words = (
                "now", "please", "pls", "it", "stop", "band", "message", "messages", "msg",
                "text", "sending", "bhejna", "mat", "call", "calling", "contact", "whatsapp",
            )
            if any(w in rest.split() or rest.startswith(w) for w in stop_follow_words):
                return True

    if any(phrase in cleaned for phrase in _SOFT_MESSAGE_OPT_OUT_PHRASES):
        if _TIME_WINDOW_RE.search(cleaned):
            return False
        return True

    if any(phrase in cleaned for phrase in _CALL_OPT_OUT_PHRASES):
        if _CALL_ALTERNATIVE_RE.search(cleaned) or _TIME_WINDOW_RE.search(cleaned):
            return False
        return True

    return False


def mask_phone_display(phone: str | None) -> str:
    if not phone:
        return "******"
    digits = re.sub(r"\D", "", normalize_indic_digits(phone))
    return f"******{digits[-4:]}" if len(digits) >= 4 else "******"


def _trim_name_trailing_stopwords(name: str) -> str:
    tokens = name.split()
    while tokens and tokens[-1].strip(".,").lower() in _NON_NAME_WORDS:
        tokens.pop()
    return " ".join(tokens)


def _mask_prefixed_name_pattern(
    text: str,
    pattern: re.Pattern[str],
    replacement: str,
    *,
    skip_landmark_ctx: bool = False,
) -> str:
    matches = list(pattern.finditer(text))
    if not matches:
        return text
    parts: list[str] = []
    last = 0
    for m in matches:
        prefix_text = m.group(1)
        raw_name = m.group(2)
        if skip_landmark_ctx:
            before = text[max(0, m.start() - 48) : m.start()]
            after = text[m.end() : m.end() + 28]
            if _LANDMARK_PRE_CTX_RE.search(before) or _LANDMARK_POST_CTX_RE.match(after):
                continue
        trimmed = _trim_name_trailing_stopwords(raw_name)
        if not trimmed or trimmed.split()[0].strip(".,").lower() in _NON_NAME_WORDS:
            continue
        trailing = raw_name[len(trimmed) :]
        parts.append(text[last : m.start()])
        parts.append(f"{prefix_text}{replacement}{trailing}")
        last = m.end()
    if last == 0:
        return text
    parts.append(text[last:])
    return "".join(parts)


def _mask_intro_names(text: str, replacement: str) -> str:
    """Masks self-introduced and third-party (C/o, relation, honorific) names."""
    def _en_repl(m: re.Match[str]) -> str:
        name = _trim_name_trailing_stopwords(m.group(2))
        if not name or name.split()[0].lower() in _NON_NAME_WORDS:
            return m.group(0)
        trailing = m.group(2)[len(name) :]
        return f"{m.group(1)}{replacement}{trailing}"

    def _hi_lat_repl(m: re.Match[str]) -> str:
        prefix = m.group(1) or m.group(3) or ""
        name = m.group(2) or m.group(4) or ""
        if not name or name.split()[0].lower() in _NON_NAME_WORDS:
            return m.group(0)
        return f"{prefix}{replacement}"

    out = _INTRO_NAME_EN_RE.sub(_en_repl, text)
    out = _INTRO_NAME_HI_LATIN_RE.sub(_hi_lat_repl, out)
    out = _INTRO_NAME_HI_RE.sub(rf"\1{replacement}", out)
    out = _INTRO_NAME_TA_RE.sub(rf"\1{replacement}", out)
    out = _mask_prefixed_name_pattern(out, _CARE_OF_NAME_RE, replacement)
    out = _mask_prefixed_name_pattern(out, _RELATION_NAME_EN_RE, replacement)
    out = _mask_prefixed_name_pattern(out, _HONORIFIC_NAME_RE, replacement, skip_landmark_ctx=True)
    return out


def redact_for_logs(text: str, extra_pii: list[str] | None = None) -> str:
    """Irreversible PII redaction for application logs, DB audit columns, and telemetry."""
    out = _sub_phones(text, "[REDACTED_PHONE]")
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _scrub_extra_pii(out, extra_pii, "[REDACTED_PII]")
    out = _mask_intro_names(out, "[REDACTED_PII]")
    for pattern in (_UNIT_RE, _FLOOR_RE, _HI_UNIT_RE, _TA_UNIT_RE):
        out = pattern.sub("[REDACTED_UNIT]", out)
    for ff_pattern in (_FREEFORM_EN_BUILDING_RE, _FREEFORM_HI_BUILDING_RE, _FREEFORM_TA_BUILDING_RE):
        out = _sub_freeform_buildings(out, ff_pattern, lambda _span: "[REDACTED_UNIT]")
    out = _STREET_ADDR_RE.sub("[REDACTED_UNIT]", out)
    for l_pattern in (_HI_STREET_RE, _TA_STREET_RE, _SECTOR_PHASE_RE):
        out = _sub_pattern_skip_landmark(out, l_pattern, lambda _span: "[REDACTED_UNIT]")
    out = _POST_UNIT_SOCIETY_RE.sub(
        lambda m: m.group(0)
        if (
            any(w.lower() in _POST_UNIT_SKIP_WORDS for w in m.group(2).split())
            or _LANDMARK_POST_CTX_RE.match(out[m.end() : m.end() + 28])
        )
        else f"{m.group(1)}[REDACTED_UNIT]",
        out,
    )
    return out


def mask_for_llm(text: str, extra_pii: list[str] | None = None) -> tuple[str, MaskContext]:
    """
    Scrubs ASCII/Devanagari/Tamil phone numbers, emails, and known/introduced/third-party PII permanently,
    and reversibly tokenizes EN/HI/TA house/flat/wing/floor units, numbered streets, and freeform
    building/society names (excluding landmark-preceded/followed spans) so raw PII never reaches the LLM.
    """
    ctx = MaskContext()
    out = _sub_phones(text, "[REDACTED_PHONE]")
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _scrub_extra_pii(out, extra_pii, "[CUSTOMER_PII]")
    out = _mask_intro_names(out, "[CUSTOMER_PII]")

    idx = 0

    def _replace_unit(match: re.Match[str]) -> str:
        nonlocal idx
        idx += 1
        token = f"[UNIT_{idx}]"
        ctx.unit_map[token] = match.group(0)
        return token

    def _replace_freeform(span: str) -> str:
        nonlocal idx
        idx += 1
        token = f"[UNIT_{idx}]"
        ctx.unit_map[token] = span
        return token

    def _replace_post_unit_society(match: re.Match[str]) -> str:
        nonlocal idx
        cand = match.group(2)
        if any(w.lower() in _POST_UNIT_SKIP_WORDS for w in cand.split()):
            return match.group(0)
        if _LANDMARK_POST_CTX_RE.match(out[match.end() : match.end() + 28]):
            return match.group(0)
        idx += 1
        token = f"[UNIT_{idx}]"
        ctx.unit_map[token] = cand
        return f"{match.group(1)}{token}"

    for pattern in (_UNIT_RE, _FLOOR_RE, _HI_UNIT_RE, _TA_UNIT_RE):
        out = pattern.sub(_replace_unit, out)
    for ff_pattern in (_FREEFORM_EN_BUILDING_RE, _FREEFORM_HI_BUILDING_RE, _FREEFORM_TA_BUILDING_RE):
        out = _sub_freeform_buildings(out, ff_pattern, _replace_freeform)
    out = _STREET_ADDR_RE.sub(_replace_unit, out)
    for l_pattern in (_HI_STREET_RE, _TA_STREET_RE, _SECTOR_PHASE_RE):
        out = _sub_pattern_skip_landmark(out, l_pattern, _replace_freeform)
    out = _POST_UNIT_SOCIETY_RE.sub(_replace_post_unit_society, out)
    return out, ctx


def violates_no_promise_policy(reply_text: str) -> bool:
    """
    Blocks any agent clause that mentions a forbidden commercial promise
    (discount, refund, free delivery, cashback, waiver) unless it is a genuine refusal
    or a non-promising support redirect (AUD-10).
    """
    for clause in _CLAUSE_SPLIT_RE.split(reply_text or ""):
        c = clause.strip()
        if not c:
            continue
        if not _COMMERCIAL_CONCEPT_RE.search(c):
            continue
        if _EXPLICIT_PROMISE_RE.search(c):
            return True
        if _STRICT_REFUSAL_RE.search(c):
            continue
        if _SUPPORT_REDIRECT_RE.search(c):
            continue
        return True
    return False


def contains_premature_commitment(text: str, lang: str = "en") -> bool:
    """
    Rejects pre-commit Stage 2 lead-ins claiming an action is already scheduled, booked,
    updated, or completed before customer confirmation & TMS write-back.
    Clause/sentence aware so conditional phrasing ('Once you confirm, it will be scheduled') passes.
    """
    if not text or not text.strip():
        return False
    lang_key = lang if lang in _PAST_OR_DONE_COMMITMENT_RE else "en"
    past_re = _PAST_OR_DONE_COMMITMENT_RE[lang_key]
    fut_re = _FUTURE_COMMITMENT_RE[lang_key]

    for raw_sent in _SENTENCE_SPLIT_RE.findall(text):
        sent = raw_sent.strip()
        if not sent or sent.endswith("?"):
            continue
        # Always check English leak patterns alongside localized script
        past_hit = bool(past_re.search(sent) or (lang_key != "en" and _PAST_OR_DONE_COMMITMENT_RE["en"].search(sent)))
        if past_hit and not _NEGATED_DONE_RE.search(sent):
            return True
        fut_hit = bool(fut_re.search(sent) or (lang_key != "en" and _FUTURE_COMMITMENT_RE["en"].search(sent)))
        if fut_hit and not _CONDITIONAL_MARKER_RE.search(sent):
            return True
    return False
