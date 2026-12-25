
import asyncio
import time

from openai import AsyncOpenAI
from shared.config import settings


PRICES = {
    'groq': {
        'input': 0.00006,
        'output': 0.00008,
        'quality': 0.82
    },
    'gemini': {
        'input': 0.00010,
        'output': 0.00040,
        'quality': 0.88
    },
    'mock': {
        'input': 0.0,
        'output': 0.0,
        'quality': 0.5
    },
}


class ProviderFailure(Exception):
    def __init__(
        self,
        provider,
        message,
        status_code=None,
        quota_exhausted=False,
        retryable=False,
        retry_after=None
    ):
        self.provider = provider
        self.status_code = status_code
        self.quota_exhausted = quota_exhausted
        self.retryable = retryable
        self.retry_after = retry_after

        super().__init__(message)


def is_quota_exhausted(exc):
    """
    Detect permanent quota exhaustion separately from
    ordinary temporary rate limits.
    """
    status_code = getattr(exc, 'status_code', None)

    if status_code != 429:
        return False

    details = str(exc).lower()

    body = getattr(exc, 'body', None)

    if body:
        details += ' ' + str(body).lower()

    quota_keywords = [
        'quota',
        'resource_exhausted',
        'daily limit',
        'per day limit',
        'billing',
        'exceeded your current quota',
        'requests per day limit exceeded',
    ]

    return any(keyword in details for keyword in quota_keywords)


def wrap_provider_error(provider_name, exc):
    status_code = getattr(exc, 'status_code', None)
    headers = getattr(getattr(exc, 'response', None), 'headers', {}) or {}
    retryable = (status_code == 408 or status_code == 429 or
                 isinstance(status_code, int) and status_code >= 500 or
                 'timeout' in type(exc).__name__.lower())
    return ProviderFailure(
        provider_name,
        str(exc),
        status_code=status_code,
        quota_exhausted=is_quota_exhausted(exc),
        retryable=retryable,
        retry_after=headers.get('retry-after') if hasattr(headers, 'get') else None
    )


class Provider:

    def __init__(self, name):
        self.name = name

        if name == 'groq':
            self.model = settings.groq_model
            self.client = AsyncOpenAI(
                api_key=settings.groq_api_key or 'missing',
                base_url='https://api.groq.com/openai/v1'
            )

        elif name == 'gemini':
            self.model = settings.gemini_model
            self.client = AsyncOpenAI(
                api_key=settings.gemini_api_key or 'missing',
                base_url='https://generativelanguage.googleapis.com/v1beta/openai/'
            )

        else:
            self.model = 'mock-model'
            self.client = None

    async def create(self, payload):

        if self.name == 'mock':
            await asyncio.sleep(0.015)

            messages = payload.get('messages', [])

            text = next(
                (
                    m.get('content', '')
                    for m in reversed(messages)
                    if m.get('role') == 'user'
                ),
                ''
            )

            prompt_tokens = max(1, len(str(messages)) // 4)
            completion_tokens = max(1, len(text) // 4)

            return {
                'id': 'mock-' + str(int(time.time() * 1000)),
                'object': 'chat.completion',
                'created': int(time.time()),
                'model': payload.get('model', 'auto'),
                'choices': [
                    {
                        'index': 0,
                        'message': {
                            'role': 'assistant',
                            'content': f'Mock provider response: {text}'
                        },
                        'finish_reason': 'stop'
                    }
                ],
                'usage': {
                    'prompt_tokens': prompt_tokens,
                    'completion_tokens': completion_tokens,
                    'total_tokens': prompt_tokens + completion_tokens
                }
            }

        if not self.client.api_key or self.client.api_key == 'missing':
            raise ProviderFailure(
                self.name,
                f'{self.name} API key is not configured'
            )

        body = dict(payload)
        body['model'] = self.model
        body.pop('route', None)

        try:
            return await self.client.chat.completions.create(**body)

        except Exception as exc:
            raise wrap_provider_error(self.name, exc) from exc

    async def stream(self, payload):

        if self.name == 'mock':
            result = await self.create(payload)

            content = result['choices'][0]['message']['content']

            for word in content.split(' '):
                yield {
                    'choices': [
                        {
                            'index': 0,
                            'delta': {'content': word + ' '},
                            'finish_reason': None
                        }
                    ]
                }

            yield {
                'choices': [
                    {
                        'index': 0,
                        'delta': {},
                        'finish_reason': 'stop'
                    }
                ],
                'usage': result['usage']
            }

            return

        if not self.client.api_key or self.client.api_key == 'missing':
            raise ProviderFailure(
                self.name,
                f'{self.name} API key is not configured'
            )

        body = dict(payload)
        body['model'] = self.model
        body['stream'] = True
        body['stream_options'] = {'include_usage': True}

        try:
            stream = await self.client.chat.completions.create(**body)

            async for chunk in stream:
                yield chunk.model_dump(exclude_none=True)

        except Exception as exc:
            raise wrap_provider_error(self.name, exc) from exc


PROVIDERS = {
    name: Provider(name)
    for name in ('groq', 'gemini', 'mock')
}


def available_provider_names():
    # Test hook exposes all accepted provider names.
    return ['groq', 'gemini', 'mock']
