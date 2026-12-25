from shared.guardrails import redact,restore,blocked

def test_pii_redaction_and_restore():
 raw='Call me at 9876543210 or jiya@example.com; PAN ABCDE1234F'
 result=redact(raw)
 assert '9876543210' not in result.text and 'jiya@example.com' not in result.text
 assert restore(result.text,result.mapping)==raw

def test_blocked_topic():
 assert blocked('please discuss gambling', ['gambling'])=='gambling'
 assert blocked('hello', ['gambling']) is None

def test_redacts_devanagari_and_mixed_digit_phone_numbers():
 raw='फोन करें ९८७६५४३२१० or +91 ९८७६५४३२१०'
 result=redact(raw)
 assert '९८७६५४३२१०' not in result.text
 assert restore(result.text,result.mapping)==raw

def test_redacts_aadhaar_pan_and_hindi_context_numbers():
 raw='आधार १२३४ ५६७८ ९०१२; PAN ABCDE1234F; फोन ९८७६५४३२१०'
 result=redact(raw)
 assert all(value not in result.text for value in ('१२३४ ५६७८ ९०१२','ABCDE1234F','९८७६५४३२१०'))
 assert restore(result.text,result.mapping)==raw
