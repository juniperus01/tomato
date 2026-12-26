import httpx
import pytest
from fastapi.testclient import TestClient

import platform_service.main as platform_main


def test_redis_probe_closes_temporary_client_and_pool_when_ping_fails(monkeypatch):
    class FakePool:
        def __init__(self,connection_class=None,**connection_kwargs):
            self.connection_class=connection_class
            self.connection_kwargs=connection_kwargs
            self.disconnect_calls=0
        def disconnect(self):
            self.disconnect_calls+=1

    class FakeClient:
        instances=[]
        def __init__(self,connection_pool):
            self.connection_pool=connection_pool
            self.close_calls=0
            self.instances.append(self)
        def ping(self):
            raise RuntimeError('simulated PING failure')
        def close(self):
            self.close_calls+=1

    tls_connection_class=type('TLSConnection',(),{})
    shared_pool=FakePool(connection_class=tls_connection_class,socket_timeout=9)
    shared_client=FakeClient(shared_pool)
    FakeClient.instances.clear()
    monkeypatch.setattr(platform_main,'redis_client',shared_client)

    with pytest.raises(RuntimeError,match='simulated PING failure'):
        platform_main._probe_redis()

    probe_client=FakeClient.instances[-1]
    assert probe_client.close_calls==1
    assert probe_client.connection_pool.disconnect_calls==1
    assert probe_client.connection_pool is not shared_pool
    assert probe_client.connection_pool.connection_kwargs['socket_timeout']==2
    assert probe_client.connection_pool.connection_class is tls_connection_class
    assert shared_pool.disconnect_calls==0
    assert shared_pool.connection_kwargs['socket_timeout']==9
    assert shared_client.close_calls==0


def _client(monkeypatch):
    token='diagnostics-test-admin-token'
    monkeypatch.setattr(platform_main.settings,'admin_token',token)
    return TestClient(platform_main.app), token


def test_connectivity_diagnostic_all_checks_succeed(monkeypatch):
    client,token=_client(monkeypatch)
    monkeypatch.setattr(platform_main.httpx,'get',lambda *_args,**_kwargs: type(
        'Response',(),{'status_code':200,'is_success':True})())
    monkeypatch.setattr(platform_main,'_probe_postgres',lambda:{'status':'ok'})
    monkeypatch.setattr(platform_main,'_probe_redis',lambda:{'status':'ok'})
    response=client.get('/api/diagnostics/connectivity',headers={'Authorization':f'Bearer {token}'})
    assert response.status_code==200
    assert response.json()=={
        'gateway':{'http_status':200,'status':'ok'},
        'postgres':{'status':'ok'},
        'redis':{'status':'ok'},
    }


def test_connectivity_diagnostic_reports_gateway_failure(monkeypatch):
    client,token=_client(monkeypatch)
    monkeypatch.setattr(platform_main.httpx,'get',lambda *_args,**_kwargs: (_ for _ in ()).throw(
        httpx.ConnectError('gateway failed with password=do-not-show')))
    monkeypatch.setattr(platform_main,'_probe_postgres',lambda:{'status':'ok'})
    monkeypatch.setattr(platform_main,'_probe_redis',lambda:{'status':'ok'})
    response=client.get('/api/diagnostics/connectivity',headers={'Authorization':f'Bearer {token}'})
    assert response.status_code==503
    assert response.json()['gateway']=={'status':'error','error':'Gateway connection failed'}
    assert response.json()['postgres']['status']=='ok'
    assert response.json()['redis']['status']=='ok'


def test_connectivity_diagnostic_reports_postgres_failure(monkeypatch):
    client,token=_client(monkeypatch)
    monkeypatch.setattr(platform_main,'_probe_gateway',lambda:{'status':'ok','http_status':200})
    monkeypatch.setattr(platform_main,'_probe_postgres',lambda: (_ for _ in ()).throw(
        RuntimeError('postgresql://user:db-secret@private-host/app')))
    monkeypatch.setattr(platform_main,'_probe_redis',lambda:{'status':'ok'})
    response=client.get('/api/diagnostics/connectivity',headers={'Authorization':f'Bearer {token}'})
    assert response.status_code==503
    assert response.json()['postgres']=={'status':'error','error':'PostgreSQL connection failed'}
    assert response.json()['gateway']['status']=='ok'
    assert response.json()['redis']['status']=='ok'


def test_connectivity_diagnostic_reports_redis_failure(monkeypatch):
    client,token=_client(monkeypatch)
    monkeypatch.setattr(platform_main,'_probe_gateway',lambda:{'status':'ok','http_status':200})
    monkeypatch.setattr(platform_main,'_probe_postgres',lambda:{'status':'ok'})
    monkeypatch.setattr(platform_main,'_probe_redis',lambda: (_ for _ in ()).throw(
        RuntimeError('redis://:redis-secret@private-host:6379/0')))
    response=client.get('/api/diagnostics/connectivity',headers={'Authorization':f'Bearer {token}'})
    assert response.status_code==503
    assert response.json()['redis']=={'status':'error','error':'Redis PING failed'}
    assert response.json()['gateway']['status']=='ok'
    assert response.json()['postgres']['status']=='ok'


def test_connectivity_diagnostic_requires_valid_admin_token(monkeypatch):
    client,token=_client(monkeypatch)
    def should_not_run():
        raise AssertionError('connectivity checks ran without authentication')
    monkeypatch.setattr(platform_main,'_probe_gateway',should_not_run)
    monkeypatch.setattr(platform_main,'_probe_postgres',should_not_run)
    monkeypatch.setattr(platform_main,'_probe_redis',should_not_run)
    assert client.get('/api/diagnostics/connectivity').status_code==401
    assert client.get('/api/diagnostics/connectivity',headers={
        'Authorization':'Bearer wrong-admin-token'}).status_code==401


def test_connectivity_diagnostic_never_returns_exception_secrets(monkeypatch):
    client,token=_client(monkeypatch)
    secret_markers=('gateway-secret','database-password','redis-password')
    monkeypatch.setattr(platform_main,'_probe_gateway',lambda: (_ for _ in ()).throw(
        httpx.ConnectError('url=https://user:gateway-secret@internal/health')))
    monkeypatch.setattr(platform_main,'_probe_postgres',lambda: (_ for _ in ()).throw(
        RuntimeError('postgresql://user:database-password@internal/db')))
    monkeypatch.setattr(platform_main,'_probe_redis',lambda: (_ for _ in ()).throw(
        RuntimeError('rediss://default:redis-password@internal:6379')))
    response=client.get('/api/diagnostics/connectivity',headers={'Authorization':f'Bearer {token}'})
    assert response.status_code==503
    assert all(marker not in response.text for marker in secret_markers)
