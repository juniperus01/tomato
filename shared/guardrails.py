import re
from dataclasses import dataclass, field

# Placeholder map is request-local and must never be persisted or logged.
PATTERNS = [
    ('PHONE', re.compile(r'(?<!\d)(?:\+91[- ]?)?[6-9]\d{9}(?!\d)')),
    ('EMAIL', re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')),
    ('AADHAAR', re.compile(r'(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)')),
    ('PAN', re.compile(r'\b[A-Z]{5}\d{4}[A-Z]\b', re.I)),
]

DEVANAGARI_DIGITS = str.maketrans('०१२३४५६७८९', '0123456789')

@dataclass
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)

def redact(text: str) -> Redaction:
    mapping = {}
    for kind, pattern in PATTERNS:
        # Translating these digits preserves string length, so match offsets
        # still point to the original text used in the restoration map.
        normalized = text.translate(DEVANAGARI_DIGITS)
        matches = list(pattern.finditer(normalized))
        for m in reversed(matches):
            token = f'[[{kind}_{len(mapping)+1}]]'
            mapping[token] = text[m.start():m.end()]
            text = text[:m.start()] + token + text[m.end():]
    return Redaction(text, mapping)

def restore(text: str, mapping: dict[str, str]) -> str:
    for token, value in mapping.items():
        text = text.replace(token, value)
    return text

def blocked(text: str, topics: list[str]) -> str | None:
    lower = text.lower()
    for topic in topics or []:
        if topic.lower() in lower:
            return topic
    return None
