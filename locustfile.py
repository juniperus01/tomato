"""SSE load scenario. Set TEAM_API_KEY before running."""
import os, json, time
from locust import HttpUser, task, between

class GatewayUser(HttpUser):
    wait_time=between(0.1,0.5)
    def on_start(self):
        self.client.headers.update({'Authorization':'Bearer '+os.environ.get('TEAM_API_KEY',''),'Content-Type':'application/json'})
    @task
    def completion(self):
        payload = {
            'model': 'mock',
            'stream': True,
            'max_tokens': 32,
            'messages': [{'role': 'user', 'content': 'Return the word tomato.'}],
        }
        started = time.perf_counter()
        with self.client.post(
            '/v1/chat/completions',
            data=json.dumps(payload),
            name='chat-completions-stream',
            stream=True,
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f'HTTP {response.status_code}')
                return
            done = False
            provider_ms = None
            for line in response.iter_lines():
                if isinstance(line, bytes):
                    line = line.decode('utf-8', errors='replace')
                if line == 'data: [DONE]':
                    done = True
                elif line.startswith(': tomato-provider-ms='):
                    try:
                        provider_ms = float(line.split('=', 1)[1])
                    except ValueError:
                        pass
            total_ms = (time.perf_counter() - started) * 1000
            response.request_meta['response_time'] = total_ms
            if not done:
                response.failure('Missing SSE [DONE] marker')
            elif provider_ms is None:
                response.failure('Missing provider timing comment')
            else:
                response.success()
                # Locust's request time includes provider time. Record an
                # additional estimate with that time subtracted for G2.
                overhead_ms = max(0, total_ms - provider_ms)
                self.environment.events.request.fire(
                    request_type='METRIC',
                    name='gateway-overhead-estimate',
                    response_time=overhead_ms,
                    response_length=0,
                    exception=None,
                    context={},
                )
