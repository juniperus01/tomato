from shared.guardrails import redact,restore,blocked

def test_pii_redaction_and_restore():
 raw='Call me at 9876543210 or jiya@example.com; PAN ABCDE1234F'
 result=redact(raw)
 assert '9876543210' not in result.text and 'jiya@example.com' not in result.text
 assert restore(result.text,result.mapping)==raw

def test_blocked_topic():
 assert blocked('please discuss gambling', ['gambling'])=='gambling'
 assert blocked('hello', ['gambling']) is None
