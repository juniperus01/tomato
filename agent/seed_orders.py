from shared.db import Base,engine,SessionLocal
from shared.models import Order
Base.metadata.create_all(bind=engine)
with SessionLocal() as db:
 for row in [Order(id='T-1001',customer_name='Asha',amount=1299,status='delivered',days_since_delivery=2,reason='damaged'),Order(id='T-1002',customer_name='Ravi',amount=2499,status='delivered',days_since_delivery=12,reason='wrong item'),Order(id='T-1003',customer_name='Meera',amount=799,status='delivered',days_since_delivery=1,reason='changed mind'),Order(id='T-1004',customer_name='Kabir',amount=599,status='missing',days_since_delivery=0,reason='not received')]:
  if not db.get(Order,row.id): db.add(row)
 db.commit()
print('Seeded mock orders')
