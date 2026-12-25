import re
from dataclasses import dataclass, field

# Placeholder map is request-local and must never be persisted or logged.
PATTERNS = [
    ('PHONE', re.compile(r'(?<!\d)(?:\+91[- ]?)?[6-9]\d{9}(?!\d)')),
    ('EMAIL', re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')),
    ('AADHAAR', re.compile(r'(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)')),
    ('PAN', re.compile(r'\b[A-Z]{5}\d{4}[A-Z]\b', re.I)),
]

@dataclass
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)

def redact(text: str) -> Redaction:
    mapping = {}
    for kind, pattern in PATTERNS:
        def replace(m):
            token = f'[[{kind}_{len(mapping)+1}]]'
            mapping[token] = m.group(0)
            return token
        text = pattern.sub(replace, text)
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
