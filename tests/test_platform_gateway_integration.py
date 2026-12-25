import secrets
import json

from fastapi.testclient import TestClient

from gateway.main import app as gateway_app
from platform_service.main import app as platform_app
from shared.config import settings
import gateway.main as gateway_module


def test_team_key_mock_completion_and_sticky_ab_report():
    token = settings.admin_token
    suffix = secrets.token_hex(4)
    with TestClient(platform_app) as platform, TestClient(gateway_app) as gateway:
        created = platform.post('/api/teams', headers={'Authorization': f'Bearer {token}'}, json={
            'name': f'integration-{suffix}', 'rpm': 100, 'budget_inr': 100,
            'token_budget': 100000, 'policy': 'cheapest',
        })
        assert created.status_code == 200
        team_id = created.json()['team_id']
        api_key = created.json()['api_key']

        experiment = platform.post('/api/experiments', headers={'Authorization': f'Bearer {token}'}, json={
            'name': f'ab-{suffix}', 'kind': 'ab', 'team_id': team_id,
            'config': {'variants': [{'name': 'control', 'provider': 'mock', 'weight': 100},
                                    {'name': 'candidate', 'provider': 'mock', 'weight': 0.01}]},
        })
        assert experiment.status_code == 200

        result = gateway.post('/v1/chat/completions', headers={
            'Authorization': f'Bearer {api_key}', 'X-Tomato-Sticky-Key': 'customer-1',
        }, json={'model': 'auto', 'max_tokens': 32,
                 'messages': [{'role': 'user', 'content': 'Say tomato.'}]})
        assert result.status_code == 200
        assert result.headers['x-tomato-experiment'] == str(experiment.json()['id'])
        assert result.headers['x-tomato-variant'] in {'control', 'candidate'}
        assert result.json()['choices'][0]['message']['content'].startswith('Mock provider response:')
        assert result.json()['id']

        report = platform.get(f"/api/experiments/{experiment.json()['id']}/report",
                              headers={'Authorization': f'Bearer {token}'})
        assert report.status_code == 200
        assert set(report.json()['variants']) == {'control', 'candidate'}


def test_pii_is_redacted_at_provider_and_restored_in_buffered_sse(monkeypatch):
    token = settings.admin_token
    suffix = secrets.token_hex(4)
    with TestClient(platform_app) as platform:
        created = platform.post('/api/teams', headers={'Authorization': f'Bearer {token}'}, json={
            'name': f'pii-{suffix}', 'rpm': 100, 'budget_inr': 100,
            'token_budget': 100000, 'policy': 'cheapest',
        })
        api_key = created.json()['api_key']

        captured = {}
        async def fake_create(payload):
            captured.update(payload)
            return {
                'id': 'provider-id', 'object': 'chat.completion', 'created': 1,
                'model': 'mock-model', 'usage': {'prompt_tokens': 10, 'completion_tokens': 8},
                'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
                    'role': 'assistant', 'content': '{"phone":"[[PII_1]]"}',
                    'tool_calls': [{'id': 'call-1', 'type': 'function', 'function': {
                        'name': 'save_phone', 'arguments': '{"phone":"[[PII_1]]"}'
                    }}],
                }}],
            }
        monkeypatch.setattr(gateway_module.PROVIDERS['mock'], 'create', fake_create)
        raw_phone = '9876543210'
        with TestClient(gateway_app) as gateway:
            response = gateway.post('/v1/chat/completions', headers={
                'Authorization': f'Bearer {api_key}',
            }, json={
                'model': 'mock', 'stream': True,
                'response_json_schema': {'type': 'object', 'required': ['phone'],
                                         'properties': {'phone': {'type': 'string'}}},
                'messages': [{'role': 'user', 'content': f'Call {raw_phone}'}],
                'tools': [{'type': 'function', 'function': {'name': 'save_phone',
                          'description': f'Handle phone {raw_phone}', 'parameters': {'type': 'object'}}}],
            })
        assert response.status_code == 200
        assert raw_phone not in json.dumps(captured)
        assert '[[PII_1]]' in json.dumps(captured)
        chunks = [json.loads(line[6:]) for line in response.text.splitlines()
                  if line.startswith('data: {')]
        serialized = json.dumps(chunks)
        assert raw_phone in serialized
        assert 'data: [DONE]' in response.text


def test_eval_dataset_admin_api_persists_cases():
    token = settings.admin_token
    name = f'eval-{secrets.token_hex(4)}'
    with TestClient(platform_app) as client:
        response = client.post('/api/eval/datasets', headers={'Authorization': f'Bearer {token}'}, json={
            'name': name, 'cases': [{'input': 'case', 'expected': 'review'}],
        })
        assert response.status_code == 200
        datasets = client.get('/api/eval/datasets', headers={'Authorization': f'Bearer {token}'})
        assert any(dataset['id'] == response.json()['dataset_id'] for dataset in datasets.json())
