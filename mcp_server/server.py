"""Authenticated, read-only MCP analytics server for Tomato traces."""

import hmac
import os
from datetime import date, datetime, time, timedelta

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import func, select

from shared.db import SessionLocal, create_schema
from shared.config import validate_production_config
from shared.models import Team, Trace


allowed_hosts = [
    host.strip() for host in os.getenv(
        'MCP_ALLOWED_HOSTS',
        'tomato-mcp.onrender.com,mcp-server:8002,localhost:8002,127.0.0.1:8002',
    ).split(',') if host.strip()
]
mcp = FastMCP(
    'Tomato analytics',
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
    ),
)
create_schema()


def _range(day: str | None):
    selected = date.fromisoformat(day) if day else date.today() - timedelta(days=1)
    start = datetime.combine(selected, time.min)
    return selected, start, start + timedelta(days=1)


@mcp.tool()
def top_spending_team(day: str | None = None) -> dict:
    """Return the team with the highest traced spend on YYYY-MM-DD (default yesterday)."""
    selected, start, end = _range(day)
    with SessionLocal() as db:
        row = db.execute(
            select(Team.name, func.coalesce(func.sum(Trace.cost_inr), 0.0).label('spend'))
            .join(Trace, Trace.team_id == Team.id)
            .where(Trace.created_at >= start, Trace.created_at < end)
            .group_by(Team.id, Team.name)
            .order_by(func.sum(Trace.cost_inr).desc())
            .limit(1)
        ).first()
    return {'date': selected.isoformat(), 'team': row.name if row else None,
            'spend_inr': round(float(row.spend), 6) if row else 0.0}


@mcp.tool()
def error_rate(day: str | None = None) -> dict:
    """Return request count and error rate for YYYY-MM-DD (default yesterday)."""
    selected, start, end = _range(day)
    with SessionLocal() as db:
        total, errors = db.execute(
            select(func.count(Trace.id), func.count(Trace.id).filter(Trace.error.is_(True)))
            .where(Trace.created_at >= start, Trace.created_at < end)
        ).one()
    return {'date': selected.isoformat(), 'requests': total, 'errors': errors,
            'error_rate': errors / total if total else 0.0}


@mcp.tool()
def cache_stats(day: str | None = None) -> dict:
    """Return cache hits and hit rate for YYYY-MM-DD (default yesterday)."""
    selected, start, end = _range(day)
    with SessionLocal() as db:
        total, hits = db.execute(
            select(func.count(Trace.id), func.count(Trace.id).filter(Trace.cache_hit.is_(True)))
            .where(Trace.created_at >= start, Trace.created_at < end)
        ).one()
    return {'date': selected.isoformat(), 'requests': total, 'cache_hits': hits,
            'hit_rate': hits / total if total else 0.0}


class BearerAuth:
    """Require MCP_TOKEN on every HTTP request to the MCP endpoint."""

    def __init__(self, app):
        validate_production_config('mcp', require_redis=False, require_mcp=True)
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            if scope.get('path') == '/health':
                await send({'type': 'http.response.start', 'status': 200,
                            'headers': [(b'content-type', b'application/json')]})
                await send({'type': 'http.response.body',
                            'body': b'{"status":"ok","service":"mcp"}'})
                return
            expected = os.getenv('MCP_TOKEN', '')
            supplied = dict(scope.get('headers', [])).get(b'authorization', b'').decode()
            if not expected or not hmac.compare_digest(supplied, f'Bearer {expected}'):
                await send({'type': 'http.response.start', 'status': 401,
                            'headers': [(b'content-type', b'application/json')]})
                await send({'type': 'http.response.body',
                            'body': b'{"error":"MCP bearer token required"}'})
                return
        await self.app(scope, receive, send)


app = BearerAuth(mcp.streamable_http_app())
