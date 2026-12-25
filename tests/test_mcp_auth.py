from fastapi.testclient import TestClient

from mcp_server.server import app


def test_mcp_health_is_public_but_tools_require_bearer(monkeypatch):
    monkeypatch.setenv('MCP_TOKEN', 'test-mcp-secret')
    with TestClient(app) as client:
        assert client.get('/health').status_code == 200
        assert client.get('/mcp').status_code == 401

