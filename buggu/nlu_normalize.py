"""Deterministic Hinglish text normalizer supporting Roman, Devanagari, and Urdu scripts.

Used by Study Mode check-in slot-filling and voice command parsing so no LLM is needed
on the hot path.
"""

from __future__ import annotations

import re
import unicodedata

# Devanagari & Perso-Arabic (Urdu) digits -> ASCII
_DIGIT_TRANS = str.maketrans("०१२३४५६७८९۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# Devanagari & Urdu phrase/word replacements -> canonical Roman Hinglish tokens
_PHRASE_MAP: tuple[tuple[str, str], ...] = (
    # Affirmations / Negations
    ("हाँ", "haan"),
    ("हां", "haan"),
    ("जी हाँ", "haan"),
    ("जी हां", "haan"),
    ("जी", "haan"),
    ("ہاں", "haan"),
    ("جی ہاں", "haan"),
    ("جی", "haan"),
    ("नहीं", "nahi"),
    ("नही", "nahi"),
    ("ना", "nahi"),
    ("نہیں", "nahi"),
    ("نہی", "nahi"),
    ("नाही", "nahi"),
    ("मत", "mat"),
    # Time units
    ("घंटे", "ghante"),
    ("घंटा", "ghanta"),
    ("घण्टे", "ghante"),
    ("घण्टा", "ghanta"),
    ("گھنٹے", "ghante"),
    ("گھنٹہ", "ghanta"),
    ("मिनट", "minute"),
    ("मिनिट", "minute"),
    ("منٹ", "minute"),
    # Number words (Hindi/Urdu/English)
    ("आधा", "aadha"),
    ("آدھا", "aadha"),
    ("एक", "ek"),
    ("ایک", "ek"),
    ("दो", "do"),
    ("دو", "do"),
    ("तीन", "teen"),
    ("تین", "teen"),
    ("चार", "chaar"),
    ("چار", "chaar"),
    ("पांच", "paanch"),
    ("पाँच", "paanch"),
    ("پانچ", "paanch"),
    ("छह", "chhah"),
    ("छः", "chhah"),
    ("چھ", "chhah"),
    ("सात", "saat"),
    ("سات", "saat"),
    ("आठ", "aath"),
    ("آٹھ", "aath"),
    ("नौ", "nau"),
    ("نو", "nau"),
    ("दस", "das"),
    ("دس", "das"),
    ("पंद्रह", "pandrah"),
    ("پندرہ", "pandrah"),
    ("बीस", "bees"),
    ("بیس", "bees"),
    ("पच्चीस", "pachis"),
    ("پچیس", "pachis"),
    ("तीस", "tees"),
    ("تیس", "tees"),
    ("पैंतालीस", "paintalis"),
    ("پینتالیس", "paintalis"),
    ("पचास", "pachas"),
    ("پچاس", "pachas"),
    ("साठ", "saath"),
    ("ساٹھ", "saath"),
    # Study Mode commands & slots
    ("स्टडी मोड", "study mode"),
    ("पढ़ाई", "padhai"),
    ("पढ़ने", "padhne"),
    ("पढ़ना", "padhna"),
    ("پڑھائی", "padhai"),
    ("پڑھنے", "padhne"),
    ("टास्क", "task"),
    ("ٹاسک", "task"),
    ("ब्रेक चाहिए", "break chahiye"),
    ("بریک چاہیے", "break chahiye"),
    ("ब्रेक", "break"),
    ("بریک", "break"),
    ("स्किप", "skip"),
    ("سکپ", "skip"),
    ("छोड़ो", "skip"),
    ("पॉज", "pause"),
    ("पॉज़", "pause"),
    ("پاز", "pause"),
    ("रुको", "ruko"),
    ("رکو", "ruko"),
    ("रोको", "roko"),
    ("روکو", "roko"),
    ("रिज्यूम", "resume"),
    ("रीज़्यूम", "resume"),
    ("ریزیوم", "resume"),
    ("शुरू", "shuru"),
    ("شروع", "shuru"),
    ("वापस", "wapas"),
    ("واپس", "wapas"),
    ("बाथरूम", "bathroom"),
    ("باتھ روم", "bathroom"),
    ("वॉशरूम", "washroom"),
    ("واش روم", "washroom"),
    ("बढ़ा दो", "badha do"),
    ("بڑھا دو", "badha do"),
    ("और", "aur"),
    ("اور", "aur"),
    ("गलत था", "galat tha"),
    ("गलत", "galat"),
    ("غلط تھا", "galat tha"),
    ("غلط", "galat"),
    ("स्टडी के लिए है", "study ke liye hai"),
    ("पढ़ाई के लिए है", "study ke liye hai"),
    ("پڑھائی کے لیے ہے", "study ke liye hai"),
    ("सख्त", "strict"),
    ("स्ट्रिक्ट", "strict"),
    ("سخت", "strict"),
    ("चिल", "chill"),
    ("آرام", "chill"),
    ("नॉर्मल", "normal"),
    ("نارمل", "normal"),
    ("म्यूजिक", "music"),
    ("म्यूज़िक", "music"),
    ("गाना", "music"),
    ("گانے", "music"),
    ("میوزک", "music"),
    ("موسیقی", "music"),
    ("किताब", "kitaab"),
    ("कॉपी", "copy"),
    ("नोट्स", "notes"),
    ("पेपर", "paper"),
    ("کتاب", "kitaab"),
    ("نوٹس", "notes"),
    ("کاپی", "copy"),
    ("फोन", "phone"),
    ("फ़ोन", "phone"),
    ("فون", "phone"),
    ("दूर", "door"),
    ("دور", "door"),
    ("रखा है", "rakha hai"),
    ("رکھا ہے", "rakha hai"),
    ("कोई ब्रेक नहीं", "no breaks"),
    ("ब्रेक नहीं", "no breaks"),
    ("بریک نہیں", "no breaks"),
)

_NUMBER_WORDS: dict[str, int] = {
    "ek": 1, "one": 1, "a": 1, "an": 1,
    "do": 2, "two": 2,
    "teen": 3, "three": 3,
    "chaar": 4, "char": 4, "four": 4,
    "paanch": 5, "panch": 5, "five": 5,
    "chhah": 6, "che": 6, "chhe": 6, "six": 6,
    "saat": 7, "seven": 7,
    "aath": 8, "ath": 8, "eight": 8,
    "nau": 9, "nine": 9,
    "das": 10, "ten": 10,
    "pandrah": 15, "fifteen": 15,
    "bees": 20, "twenty": 20,
    "pachis": 25, "pachchis": 25, "twenty five": 25,
    "tees": 30, "thirty": 30,
    "paintalis": 45, "forty five": 45,
    "pachas": 50, "fifty": 50,
    "saath": 60, "sixty": 60,
}


def normalize_hinglish(text: str) -> str:
    """Normalize Roman, Devanagari, and Urdu Hinglish text to clean lowercase Roman tokens."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).translate(_DIGIT_TRANS).lower().strip()
    for src, dst in _PHRASE_MAP:
        if src in s:
            s = s.replace(src, f" {dst} ")
    # Remove punctuation except / : - for patterns like 50/10
    s = re.sub(r"[^\w\s/:.-]", " ", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_yes_no(text: str) -> bool | None:
    """Return True for yes, False for no, None if ambiguous."""
    norm = normalize_hinglish(text)
    if not norm:
        return None
    tokens = set(norm.split())
    no_words = {"no", "nahi", "nahin", "na", "mat", "nope", "band", "off", "without", "bina"}
    yes_words = {"yes", "haan", "han", "ha", "ji", "ok", "okay", "sure", "bilkul", "allowed", "on", "rakha", "theek"}
    if tokens & no_words:
        return False
    if tokens & yes_words:
        return True
    return None


def parse_duration_minutes(text: str) -> int | None:
    """Extract duration in minutes from Hinglish text (e.g. '2 ghante', '45 min', 'aadha ghanta')."""
    norm = normalize_hinglish(text)
    if not norm:
        return None

    if "aadha ghanta" in norm or "half hour" in norm or "half an hour" in norm:
        return 30
    if "dedh ghanta" in norm or "1.5 hour" in norm or "1.5 ghante" in norm:
        return 90

    # Replace number words with digits for uniform regex matching
    words = norm.split()
    conv = [str(_NUMBER_WORDS[w]) if w in _NUMBER_WORDS else w for w in words]
    joined = " ".join(conv)

    total = 0
    matched = False
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:ghante|ghanta|hours?|hrs?|hr|h)\b", joined):
        total += int(round(float(m.group(1)) * 60))
        matched = True
    for m in re.finditer(r"(\d+)\s*(?:minutes?|mins?|min|m)\b", joined):
        total += int(m.group(1))
        matched = True
    if matched and total > 0:
        return total

    # Bare number fallback when answering a duration question (e.g., "60" or "2")
    bare = re.fullmatch(r"\d+", joined.strip())
    if bare:
        val = int(bare.group(0))
        return val * 60 if val <= 6 else val
    return None
