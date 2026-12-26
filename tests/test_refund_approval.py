import secrets

from fastapi.testclient import TestClient

from agent.refund_agent import tool
from platform_service.main import app
from shared.config import settings
from shared.db import SessionLocal
from shared.models import Order, RefundApproval


def _order(order_id: str, amount: float):
    with SessionLocal() as db:
        db.add(Order(id=order_id, customer_name='Test Customer', amount=amount,
                     status='delivered', refund_status='none', days_since_delivery=2,
                     reason='Damaged item'))
        db.commit()


def test_refund_above_2000_waits_for_admin_approval_then_issues():
    order_id = f'approval-{secrets.token_hex(5)}'
    _order(order_id, 2000.01)
    pending = tool('issue_refund', {'order_id': order_id})
    assert pending['approval_pending'] is True

    headers = {'Authorization': f'Bearer {settings.admin_token}'}
    with TestClient(app) as client:
        listed = client.get('/api/refund-approvals', headers=headers)
        approval = next(row for row in listed.json() if row['order_id'] == order_id)
        decided = client.post(f"/api/refund-approvals/{approval['id']}/decision",
                              headers=headers, json={'decision': 'approve', 'reason': 'Verified'})
        assert decided.status_code == 200

    issued = tool('issue_refund', {'order_id': order_id})
    assert issued['issued'] is True
    with SessionLocal() as db:
        assert db.get(Order, order_id).refund_status == 'issued'
        assert db.scalar(__import__('sqlalchemy').select(RefundApproval).where(
            RefundApproval.order_id == order_id)).status == 'approved'


def test_exactly_2000_does_not_require_approval():
    order_id = f'approval-{secrets.token_hex(5)}'
    _order(order_id, 2000)
    result = tool('issue_refund', {'order_id': order_id})
    assert result['issued'] is True
    with SessionLocal() as db:
        assert db.scalar(__import__('sqlalchemy').select(RefundApproval).where(
            RefundApproval.order_id == order_id)) is None


def test_rejected_refund_cannot_be_issued():
    order_id = f'approval-{secrets.token_hex(5)}'
    _order(order_id, 2500)
    pending = tool('issue_refund', {'order_id': order_id})
    headers = {'Authorization': f'Bearer {settings.admin_token}'}
    with TestClient(app) as client:
        rejected = client.post(f"/api/refund-approvals/{pending['approval_id']}/decision",
                               headers=headers, json={'decision': 'reject', 'reason': 'Outside goodwill budget'})
        assert rejected.status_code == 200
    result = tool('issue_refund', {'order_id': order_id})
    assert result['issued'] is False
    assert result['approval_rejected'] is True
