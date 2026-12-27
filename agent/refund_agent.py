"""Reference refund-resolution agent. Every model call goes through Tomato Gateway."""
import os, json, time
from openai import OpenAI
from sqlalchemy import select, update
from shared.db import SessionLocal, create_schema
from shared.models import Order, RefundApproval
from shared.config import settings

create_schema()
TOOLS=[
 {'type':'function','function':{'name':'get_order','description':'Fetch an order by ID','parameters':{'type':'object','properties':{'order_id':{'type':'string'}},'required':['order_id']}}},
 {'type':'function','function':{'name':'check_refund_policy','description':'Check refund eligibility using deterministic business rules','parameters':{'type':'object','properties':{'order_id':{'type':'string'}},'required':['order_id']}}},
 {'type':'function','function':{'name':'issue_refund','description':'Issue an eligible refund. Refunds above INR 2000 require human approval; keep the customer chat open while approval is pending. Operation is idempotent.','parameters':{'type':'object','properties':{'order_id':{'type':'string'}},'required':['order_id']}}},
 {'type':'function','function':{'name':'escalate','description':'Escalate a case to a human','parameters':{'type':'object','properties':{'order_id':{'type':'string'},'reason':{'type':'string'}},'required':['order_id','reason']}}}
]

def tool(name,args):
 db=SessionLocal()
 try:
  # Serialize same-order refund attempts so a single durable approval row is created.
  order=db.scalar(select(Order).where(Order.id==args['order_id']).with_for_update())
  if not order: return {'error':'Order not found'}
  if name=='get_order': return {'id':order.id,'amount':order.amount,'status':order.status,'refund_status':order.refund_status,'days_since_delivery':order.days_since_delivery,'reason':order.reason}
  if name=='check_refund_policy':
   eligible=order.status=='delivered' and order.days_since_delivery<=7 and order.refund_status=='none'
   return {'eligible':eligible,'amount':order.amount,'reason':'Within 7-day return window' if eligible else 'Outside policy or already processed'}
  if name=='issue_refund':
   # Conditional update makes issuance atomic under concurrent retries.
   if order.refund_status=='issued':
    return {'issued':True,'already_issued':True,'amount':order.amount,'order_id':order.id}
   eligible=order.status=='delivered' and order.days_since_delivery<=7 and order.refund_status=='none'
   if not eligible:
    if order.refund_status=='none':
     order.refund_status='rejected'
     db.commit()
    if order.status!='delivered': reason='Order is not marked delivered.'
    elif order.days_since_delivery>7: reason='Order is outside the 7-day refund window.'
    else: reason='Order is not eligible for a refund under the current policy.'
    return {'issued':False,'approval_rejected':True,'reason':reason,'order_id':order.id}
   approval=None
   if order.amount>2000:
    approval=db.scalar(select(RefundApproval).where(RefundApproval.order_id==order.id))
    if approval is None:
     approval=RefundApproval(order_id=order.id,amount_inr=order.amount,request_reason=order.reason or '')
     db.add(approval)
     db.commit()
     db.refresh(approval)
    if approval.status=='pending':
     return {'issued':False,'approval_pending':True,'approval_id':approval.id,'amount':order.amount,'order_id':order.id}
    if approval.status=='rejected':
     return {'issued':False,'approval_rejected':True,'approval_id':approval.id,'reason':approval.decision_reason or 'A reviewer rejected the refund'}
    if approval.status!='approved':
     return {'issued':False,'reason':'Approval is not in an actionable state'}
   result=db.execute(update(Order).where(Order.id==order.id,Order.status=='delivered',Order.days_since_delivery<=7,Order.refund_status=='none').values(refund_status='issued'))
   db.commit()
   if result.rowcount==1: return {'issued':True,'already_issued':False,'amount':order.amount,'order_id':order.id}
   db.refresh(order)
   if order.refund_status=='issued': return {'issued':True,'already_issued':True,'amount':order.amount,'order_id':order.id}
   return {'issued':False,'reason':'Policy check failed'}
  if name=='escalate': return {'escalated':True,'order_id':order.id,'reason':args['reason']}
 finally: db.close()

def wait_for_refund_decision(order_id):
 deadline=time.monotonic()+max(0,settings.refund_approval_wait_seconds)
 while True:
  with SessionLocal() as db:
   approval=db.scalar(select(RefundApproval).where(RefundApproval.order_id==order_id))
   if approval and approval.status in ('approved','rejected'):
    return {'status':approval.status,'reason':approval.decision_reason or ''}
  remaining=deadline-time.monotonic()
  if remaining<=0: return {'status':'pending'}
  time.sleep(min(max(0.1,settings.refund_approval_poll_seconds),remaining))

def main():
 client=OpenAI(base_url=settings.gateway_url+'/v1',api_key=os.getenv('AGENT_API_KEY',''))
 messages=[{'role':'system','content':'You are Tomato refund support. Inspect orders and policy before action. Never issue a refund unless check_refund_policy says eligible. Escalate uncertain cases.'},{'role':'user','content':input('Customer: ')}]
 for _ in range(5):
  res=client.chat.completions.create(model='auto',messages=messages,tools=TOOLS,tool_choice='auto')
  msg=res.choices[0].message; messages.append(msg.model_dump(exclude_none=True))
  if not msg.tool_calls: print(msg.content); return
  for call in msg.tool_calls:
   args=json.loads(call.function.arguments); output=tool(call.function.name,args)
   if call.function.name=='issue_refund' and output.get('approval_pending'):
    print(f"Your ₹{output['amount']:.2f} refund request is waiting for a human reviewer. Please keep this chat open.",flush=True)
    decision=wait_for_refund_decision(output['order_id'])
    if decision['status']=='approved':
     output=tool('issue_refund',args)
    elif decision['status']=='rejected':
     output={'issued':False,'approval_rejected':True,'reason':decision.get('reason') or 'A reviewer rejected the refund'}
    else:
     output={'issued':False,'approval_pending':True,'order_id':output['order_id'],'amount':output['amount'],'reason':'No reviewer decision arrived before the chat wait limit; the request remains pending.'}
   messages.append({'role':'tool','tool_call_id':call.id,'content':json.dumps(output)})
 print('Escalated: maximum tool-call steps reached.')
if __name__=='__main__': main()
