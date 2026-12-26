"""Redacts sensitive-looking text before an analysis is stored.

The main risk is LLM output: a summary may quote whatever was on the page. This
is pattern matching, so it cannot recognise names or postal addresses.
"""
import re
from urllib.parse import urlsplit

_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)
_LONG_TOKEN = re.compile(r"\b(?=\w*\d)\w{20,}\b")  # 20+ unbroken characters with a digit

_SECRET_KEY = re.compile(r"token|secret|password|passwd|session|api_?key|auth", re.IGNORECASE)


def _redact_secret_pair(match: re.Match) -> str:
    """Redact "session_token=abc" but keep "lang=en"."""
    return "[token removed]" if _SECRET_KEY.search(match.group(1)) else match.group()


# The (?<!...) at the start of a pattern stops it retrying from every character
# of a long run, which would make hostile input very slow.
_TEXT_RULES = [
    # JSON web tokens, then "Bearer abc", then "token=abc"
    (re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?"), "[token removed]"),
    (re.compile(r"\bbearer\s+[\w.~+/=-]{8,}", re.IGNORECASE), "[token removed]"),
    (re.compile(r"(?<![\w-])([\w-]+)=[^\s&;,]+"), _redact_secret_pair),
    (_UUID, "[token removed]"),
    (_LONG_TOKEN, "[token removed]"),
    (re.compile(r"(?<![\w.%+-])[\w.%+-]+@[\w-]+(?:\.[\w-]+)+"), "[email removed]"),
    # Phone and card numbers: 10+ digits, optionally separated
    (re.compile(r"(?<!\w)\+?\(?\d(?:[\s().-]{0,2}\d){9,}(?!\w)"), "[number removed]"),
]


def strip_url(url: str) -> str:
    """Remove the parts of a URL that can carry credentials or tokens."""
    parts = urlsplit(url)
    host = parts.netloc.rpartition("@")[2].lower()
    path = re.sub(r";[^/]*", "", parts.path)  # e.g. ;jsessionid=...
    for pattern in (_UUID, _LONG_TOKEN):
        path = pattern.sub("[removed]", path)
    return f"{parts.scheme.lower()}://{host}{path or '/'}"


def _strip_url_match(match: re.Match) -> str:
    try:
        return strip_url(match.group())
    except ValueError:  # not parseable as a URL
        return "[url removed]"


def redact(text: str) -> str:
    text = _URL.sub(_strip_url_match, text)
    for pattern, replacement in _TEXT_RULES:
        text = pattern.sub(replacement, text)
    return text
