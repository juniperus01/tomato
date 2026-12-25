from gateway.billing import estimate_request
from gateway.semantic_cache import scope_and_text


def test_semantic_scope_keeps_system_and_prior_turns_exact():
    first = {'model': 'auto', 'messages': [
        {'role': 'system', 'content': 'Refund policy A'},
        {'role': 'user', 'content': 'Check order T-1001'},
    ]}
    paraphrase = {'model': 'auto', 'messages': [
        {'role': 'system', 'content': 'Refund policy A'},
        {'role': 'user', 'content': 'Please review order T-1001'},
    ]}
    changed_system = {'model': 'auto', 'messages': [
        {'role': 'system', 'content': 'Refund policy B'},
        {'role': 'user', 'content': 'Please review order T-1001'},
    ]}
    first_scope, _ = scope_and_text(9, first)
    paraphrase_scope, _ = scope_and_text(9, paraphrase)
    changed_scope, _ = scope_and_text(9, changed_system)
    assert first_scope == paraphrase_scope
    assert first_scope != changed_scope


def test_reservation_estimate_covers_prompt_and_requested_output_limit():
    estimate, tokens = estimate_request({
        'messages': [{'role': 'user', 'content': 'Hello Tomato'}],
        'max_tokens': 64,
    })
    assert tokens >= 64
    assert estimate > 0
