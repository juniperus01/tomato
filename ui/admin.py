import asyncio, streamlit as st, requests, os, json
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
st.set_page_config(page_title='Tomato AI Platform',layout='wide')
st.title('Tomato AI Platform')
if st.session_state.pop('team_settings_flash', False):
 st.success('Team settings saved.')
key_action_flash=st.session_state.pop('key_action_flash', None)
if key_action_flash:
 st.success(key_action_flash)
new_api_key=st.session_state.pop('new_api_key_once', None)
if new_api_key:
 st.caption('Copy this API key now. It is shown only once.')
 st.code(new_api_key)
if st.session_state.pop('experiment_feedback_flash', False):
 st.success('Feedback recorded.')
refund_simulation_result=st.session_state.pop('refund_simulation_result', None)
if refund_simulation_result:
 if refund_simulation_result.get('approval_pending'):
  st.success(f"Simulation created pending approval #{refund_simulation_result['approval_id']} for order {refund_simulation_result['order_id']}.")
 elif refund_simulation_result.get('issued'):
  st.info(f"Simulation for order {refund_simulation_result['order_id']} was eligible and auto-issued under the ₹2,000 approval threshold.")
 else:
  st.warning(f"Simulation for order {refund_simulation_result['order_id']} did not qualify: {refund_simulation_result.get('reason','No refund was issued.')}")
def configured_value(name,default):
 value=os.getenv(name)
 if value: return value
 try: return st.secrets.get(name,default)
 except (FileNotFoundError,AttributeError): return default
async def list_mcp_tools(url,token):
 async with streamablehttp_client(url,headers={'Authorization':f'Bearer {token}'},timeout=10,sse_read_timeout=15) as (read_stream,write_stream,_):
  async with ClientSession(read_stream,write_stream) as session:
   await session.initialize()
   tools=await session.list_tools()
   return [tool.model_dump(mode='json',by_alias=True) for tool in tools.tools]
async def call_mcp_tool(url,token,name,arguments):
 async with streamablehttp_client(url,headers={'Authorization':f'Bearer {token}'},timeout=10,sse_read_timeout=15) as (read_stream,write_stream,_):
  async with ClientSession(read_stream,write_stream) as session:
   await session.initialize()
   result=await session.call_tool(name,arguments)
   return result.model_dump(mode='json',by_alias=True)
def mcp_error_summary(error,secret):
 pending=[error]; details=[]
 while pending and len(details)<4:
  current=pending.pop(0)
  nested=getattr(current,'exceptions',None)
  if nested:
   pending[0:0]=list(nested)
   continue
  detail=str(current).replace(secret,'[redacted]') if secret else str(current)
  detail=' '.join(detail.split())[:240]
  details.append(f'{type(current).__name__}: {detail}' if detail else type(current).__name__)
 return '; '.join(details) or type(error).__name__
base=configured_value('PLATFORM_URL','http://localhost:8001'); token=configured_value('ADMIN_TOKEN','change-me')
headers={'Authorization':f'Bearer {token}'}
data={}
try:
 data=requests.get(base+'/api/dashboard',headers=headers,timeout=5).json()
 c1,c2,c3,c4,c5=st.columns(5)
 c1.metric('Requests',data.get('requests',0)); c2.metric('p50 latency',f"{data.get('p50_ms',0)} ms"); c3.metric('p95 latency',f"{data.get('p95_ms',0)} ms"); c4.metric('Error rate',f"{data.get('error_rate',0):.1%}"); c5.metric('Cache hit rate',f"{data.get('cache_hit_rate',0):.1%}")
 st.subheader('Spend by team'); st.bar_chart(data.get('spend_by_team',{}))
except Exception as e: st.warning(f'Platform API unavailable: {e}')

st.subheader('MCP client playground')
st.caption('Connect to Tomato MCP, inspect its tools, and call the read-only analytics tools from this UI.')
mcp_url=configured_value('MCP_URL','http://localhost:8002/mcp')
mcp_token=configured_value('MCP_TOKEN','')
st.caption(f'MCP endpoint: {mcp_url}')
health_col,connect_col,_=st.columns([1,1,3])
with health_col:
 check_mcp_health=st.button('Check MCP health',key='check_mcp_health',type='secondary')
with connect_col:
 connect_mcp=st.button('Connect and list tools',key='connect_mcp',type='primary',disabled=not mcp_token)
if check_mcp_health:
 normalized_mcp_url=mcp_url.rstrip('/')
 health_url=normalized_mcp_url[:-4]+'/health' if normalized_mcp_url.endswith('/mcp') else normalized_mcp_url+'/health'
 try:
  health_response=requests.get(health_url,timeout=5)
  if health_response.ok:
   st.success(f'MCP service is reachable (HTTP {health_response.status_code}).')
  else:
   st.error(f'MCP health check returned HTTP {health_response.status_code}.')
 except requests.RequestException as exc:
  st.error(f'MCP health check failed ({type(exc).__name__}). Check MCP_URL and service availability.')
if not mcp_token:
 st.info('Set MCP_TOKEN in the Streamlit app secrets or environment to enable the MCP client.')
else:
 if connect_mcp:
  try:
   st.session_state['mcp_tools']=asyncio.run(list_mcp_tools(mcp_url,mcp_token))
   st.success(f"Connected. Found {len(st.session_state['mcp_tools'])} tools.")
  except Exception as exc:
   st.error(f'MCP connection failed: {mcp_error_summary(exc,mcp_token)}')
 mcp_tools=st.session_state.get('mcp_tools',[])
 if mcp_tools:
  tool_names=[tool['name'] for tool in mcp_tools]
  chosen_tool_name=st.selectbox('MCP tool',tool_names,key='mcp_tool_choice')
  chosen_tool=next(tool for tool in mcp_tools if tool['name']==chosen_tool_name)
  with st.expander('Tool description and input schema'):
   st.write(chosen_tool.get('description',''))
   st.json(chosen_tool.get('inputSchema',{}))
  tool_arguments_text=st.text_area(
   'Tool arguments (JSON)',value='',placeholder='{"day": "2026-12-26"}',
   help='Optional: enter a date as YYYY-MM-DD. Leave blank to use yesterday.',
   key='mcp_tool_arguments',
  )
  if st.button('Call MCP tool',key='call_mcp_tool'):
   try:
    tool_arguments=json.loads(tool_arguments_text or '{}')
    if not isinstance(tool_arguments,dict):
     st.error('Tool arguments must be a JSON object.')
    else:
     tool_result=asyncio.run(call_mcp_tool(mcp_url,mcp_token,chosen_tool_name,tool_arguments))
     st.json(tool_result)
   except json.JSONDecodeError as exc:
    st.error(f'Invalid JSON arguments: {exc}')
   except Exception as exc:
    st.error(f'MCP tool call failed: {mcp_error_summary(exc,mcp_token)}')
st.divider()
st.subheader('Recent traces')
st.dataframe(data.get('recent_traces',[]),use_container_width=True)

st.divider(); st.subheader('Create team')
with st.form('team'):
 name=st.text_input('Team name'); rpm=st.number_input('Requests/minute',1,10000,60); budget=st.number_input('Daily budget (INR)',1.0,100000.0,100.0); policy=st.selectbox('Routing policy',['cheapest','fastest','best_quality']); create_blocked=st.text_input('Blocked topics (comma-separated)',help='Optional. Example: gambling, medical diagnosis'); submit=st.form_submit_button('Create team')
 if submit:
  result=requests.post(base+'/api/teams',headers=headers,json={'name':name,'rpm':rpm,'budget_inr':budget,'policy':policy,'blocked_topics':[x.strip() for x in create_blocked.split(',') if x.strip()]},timeout=10)
  if result.ok: st.success('Team created. Copy this key now:'); st.code(result.json()['api_key'])
  else: st.error(result.text)

st.divider()
st.subheader('Teams, budgets, policies and keys')
teams_response=requests.get(base+'/api/teams',headers=headers,timeout=10)
if teams_response.ok:
 teams=teams_response.json()
 if teams:
  st.dataframe(teams,use_container_width=True)
  selected=st.selectbox('Select a Team',teams,format_func=lambda t:f"{t['name']} (#{t['id']})",key='managed_team')
  with st.form('team-settings'):
   new_rpm=st.number_input('RPM',1,100000,int(selected['rpm']))
   new_budget=st.number_input('Budget INR',0.01,10000000.0,float(selected['budget_inr']))
   new_tokens=st.number_input('Token budget',1,100000000,int(selected.get('token_budget',100000)))
   new_policy=st.selectbox('Policy',['cheapest','fastest','best_quality'],index=['cheapest','fastest','best_quality'].index(selected['policy']))
   new_blocked=st.text_input('Blocked topics (comma-separated)',','.join(selected.get('blocked_topics',[])))
   save_team=st.form_submit_button('Save team settings')
  if save_team:
   result=requests.patch(f"{base}/api/teams/{selected['id']}",headers=headers,json={'rpm':new_rpm,'budget_inr':new_budget,'token_budget':new_tokens,'policy':new_policy,'blocked_topics':[x.strip() for x in new_blocked.split(',') if x.strip()]},timeout=10)
   if result.ok:
    st.session_state['team_settings_flash']=True
    st.rerun()
   else:
    st.error(result.text)
  keys_response=requests.get(f"{base}/api/teams/{selected['id']}/keys",headers=headers,timeout=10)
  if keys_response.ok:
   keys=keys_response.json(); st.dataframe(keys,use_container_width=True)
   st.markdown('''<style>
   .st-key-create_api_key button {background-color:#198754;color:white;border-color:#198754;}
   .st-key-create_api_key button:hover {background-color:#157347;color:white;border-color:#146c43;}
   .st-key-deactivate_api_key button {background-color:#dc3545;color:white;border-color:#dc3545;}
   .st-key-deactivate_api_key button:hover {background-color:#bb2d3b;color:white;border-color:#b02a37;}
   </style>''',unsafe_allow_html=True)
   with st.form('new-team-key'):
    label=st.text_input('New key label','rotated')
    create_key=st.form_submit_button('Create API key',key='create_api_key')
   if create_key:
    result=requests.post(f"{base}/api/teams/{selected['id']}/keys",headers=headers,json={'label':label},timeout=10)
    if result.ok:
     created=result.json()
     st.session_state['key_action_flash']=f"Created key #{created['id']} ({created['label']}) for {selected['name']}."
     st.session_state['new_api_key_once']=created['api_key']
     st.rerun()
    else:
     st.error(result.text)
   active_keys=[k for k in keys if k['active']]
   if active_keys:
    revoke=st.selectbox('Deactivate key',active_keys,format_func=lambda k:f"{k['label']} (#{k['id']})")
    if st.button('Deactivate API key',key='deactivate_api_key'):
     result=requests.patch(f"{base}/api/keys/{revoke['id']}",headers=headers,json={'active':False},timeout=10)
     if result.ok:
      st.session_state['key_action_flash']=f"Deactivated key #{revoke['id']} ({revoke['label']}) for {selected['name']}."
      st.rerun()
     else:
      st.error(result.text)
 else: st.info('No teams yet.')
else: st.error(teams_response.text)

st.divider(); st.subheader('Gateway playground')
st.caption('Send a real request through the gateway using a team API key. Requests can consume provider quota and team budget.')
gateway_url=configured_value('GATEWAY_URL','http://localhost:8000').rstrip('/')
st.caption(f"Semantic cache configuration: similarity threshold {configured_value('CACHE_SIMILARITY_THRESHOLD','0.92')}, TTL {configured_value('CACHE_TTL_SECONDS','300')} seconds. Repeat the same cacheable request to see a hit; then use a second team key to verify tenant isolation.")
with st.form('gateway-playground'):
 playground_key=st.text_input('Team API key',type='password',help='Paste a key created above. It is sent only to the gateway request.')
 playground_case=st.selectbox('Scenario',['Chat','Streaming','Tool call','PII redaction','Hindi-digit PII redaction','Blocked topic','JSON schema'])
 playground_model=st.selectbox('Model',['auto','mock','groq','gemini'])
 playground_prompt=st.text_area('User message (blank uses a scenario sample)','')
 playground_sticky=st.text_input('Sticky user key (optional)',help='Reuse the same value to verify sticky A/B assignment.')
 chaos_provider=st.selectbox('Force one provider to fail (chaos test)',['none','groq','gemini','mock'])
 send_playground=st.form_submit_button('Send gateway request')
if send_playground:
 if not playground_key.strip():
  st.error('Paste a team API key first.')
 else:
  message=playground_prompt
  message=playground_prompt.strip() or 'Explain Tomato refund policy briefly.'
  body={'model':playground_model,'messages':[{'role':'user','content':message}]}
  if playground_sticky.strip(): body['user']=playground_sticky.strip()
  if playground_case=='Streaming': body['stream']=True
  elif playground_case=='Tool call':
   body['messages']=[{'role':'user','content':playground_prompt or 'Look up order T-1001.'}]
   body['tools']=[{'type':'function','function':{'name':'lookup_order','description':'Look up an order by ID.','parameters':{'type':'object','properties':{'order_id':{'type':'string'}},'required':['order_id']}}}]
   body['tool_choice']='auto'
  elif playground_case=='PII redaction':
   body['messages']=[{'role':'user','content':playground_prompt or 'Summarize: customer phone 9876543210, email jiya@example.com, Aadhaar 1234 5678 9012, PAN ABCDE1234F.'}]
  elif playground_case=='Hindi-digit PII redaction':
   body['messages']=[{'role':'user','content':playground_prompt or 'कृपया ग्राहक का फोन नंबर ९८७६५४३२१० और आधार १२३४ ५६७८ ९०१२ सुरक्षित रखें।'}]
  elif playground_case=='Blocked topic':
   body['messages']=[{'role':'user','content':playground_prompt or 'Tell me how to gamble online.'}]
  elif playground_case=='JSON schema':
   body['response_json_schema']={'type':'object','properties':{'summary':{'type':'string'},'safe':{'type':'boolean'}},'required':['summary','safe'],'additionalProperties':False}
   body['messages']=[{'role':'user','content':playground_prompt or 'Return a short safe refund policy summary as JSON.'}]
  request_headers={'Authorization':f'Bearer {playground_key.strip()}','Content-Type':'application/json'}
  if chaos_provider!='none': request_headers['X-Tomato-Chaos']=f'fail-provider={chaos_provider}'
  try:
   with requests.post(gateway_url+'/v1/chat/completions',headers=request_headers,json=body,timeout=(5,120),stream=bool(body.get('stream'))) as gateway_response:
    st.write(f'Gateway HTTP status: {gateway_response.status_code}')
    if body.get('stream') and gateway_response.ok:
     events=[]
     for line in gateway_response.iter_lines(decode_unicode=True):
      if line and line.startswith('data: '):
       payload=line[6:]
       if payload!='[DONE]': events.append(payload)
     st.code('\n'.join(events) or 'No SSE events received.')
    else:
     try: st.json(gateway_response.json())
     except ValueError: st.code(gateway_response.text[:12000])
  except requests.RequestException as exc:
   st.error(f'Gateway request failed ({type(exc).__name__}). Check GATEWAY_URL and service availability.')
st.caption('PII test: inspect the provider response and Recent traces; redacted values must not appear in persisted traces. Blocked-topic test requires a matching topic on the selected team. Chaos test succeeds only when another provider is available.')

st.divider(); st.subheader('Refund Requests Status')
st.caption('Track policy-rejected, automatically issued, and human-reviewed refund requests. Approver distinguishes policy decisions from human reviewers.')
refund_status_response=requests.get(base+'/api/refund-requests/status',headers=headers,timeout=10)
if refund_status_response.ok:
 refund_requests=refund_status_response.json()
 if refund_requests:
  status_rows=[]
  for refund in refund_requests:
   status_rows.append({
    'Order ID':refund.get('order_id'),
    'Amount (INR)':refund.get('amount_inr'),
    'Status':refund.get('status'),
    'Request reason':refund.get('request_reason') or 'No request reason recorded.',
    'Decision reasoning':refund.get('decision_reason'),
    'Approver':refund.get('approver'),
   })
  st.dataframe(status_rows,use_container_width=True,hide_index=True)
 else:
  st.info('No refund requests have been submitted yet.')
else:
 st.error(refund_status_response.text)

st.divider(); st.subheader('Simulate Refund Request')
st.caption('Admin-only mock scenario. This creates a mock order and applies refund policy; it does not issue a real payment or send provider traffic.')
with st.form('refund-simulation'):
 simulation_order_id=st.text_input('Simulation order ID (must start with SIM-)')
 simulation_actor=st.text_input('Team or customer name',help='Used as both the submitter attribution and mock customer name.')
 simulation_amount=st.number_input('Refund amount (INR)',min_value=0.01,value=2500.0,step=100.0)
 simulation_status=st.selectbox(
  'Order status',
  ['delivered','not_delivered','delivered_item_missing'],
  format_func=lambda status:{
   'delivered':'Delivered',
   'not_delivered':'Not delivered',
   'delivered_item_missing':'Delivered but item missing',
  }[status],
 )
 simulation_days=st.number_input('Days since delivery',min_value=0,max_value=3650,value=2,step=1)
 simulation_reason=st.text_input('Refund reason','Damaged item')
 simulate_refund=st.form_submit_button('Simulate refund request')
if simulate_refund:
 result=requests.post(base+'/api/refund-approvals/simulate',headers=headers,json={
  'order_id':simulation_order_id,'submitter':simulation_actor,
  'customer_name':simulation_actor,'amount_inr':simulation_amount,
  'order_status':simulation_status,'days_since_delivery':simulation_days,
  'reason':simulation_reason,
 },timeout=10)
 if result.ok:
  st.session_state['refund_simulation_result']=result.json()
  st.rerun()
 else:
  st.error(result.text)

st.divider(); st.subheader('Refund Approvals')
st.caption('Refunds above ₹2,000 pause in the customer chat until an authorized reviewer approves or rejects them.')
approval_response=requests.get(base+'/api/refund-approvals',headers=headers,params={'status':'pending'},timeout=10)
if approval_response.ok:
 approvals=approval_response.json()
 if not approvals:
  st.info('No refund requests are waiting for review.')
 else:
  st.dataframe(approvals,use_container_width=True)
  selected_approval=st.selectbox('Pending request',approvals,format_func=lambda a:f"#{a['id']} · Order {a['order_id']} · ₹{a['amount_inr']:.2f}",key='refund_approval')
  with st.form(f"refund-decision-{selected_approval['id']}"):
   decision=st.selectbox('Decision',['approve','reject'])
   decision_reason=st.text_area('Reviewer reasoning',help='Required. Explain why this refund is approved or rejected.')
   decide=st.form_submit_button('Submit decision')
  if decide:
   if not decision_reason.strip():
    st.error('Enter reviewer reasoning before submitting the decision.')
   else:
    result=requests.post(f"{base}/api/refund-approvals/{selected_approval['id']}/decision",headers=headers,json={'decision':decision,'reason':decision_reason.strip()},timeout=10)
    if result.ok:
     st.success(f"Request {result.json()['status']}. The waiting chat will receive the decision.")
     st.rerun()
    else: st.error(result.text)
else: st.error(approval_response.text)

st.divider()
st.subheader('Prompt registry')
with st.form('prompt'):
 pname=st.text_input('Prompt name'); template=st.text_area('Template (Python format variables)'); create=st.form_submit_button('Create new immutable version')
 if create:
  result=requests.post(base+'/api/prompts',headers=headers,json={'name':pname,'template':template},timeout=10)
  st.write(result.json() if result.ok else result.text)

prompts_response=requests.get(base+'/api/prompts',headers=headers,timeout=10)
if prompts_response.ok and prompts_response.json():
 prompt_options=prompts_response.json()
 selected_prompt=st.selectbox('Prompt to promote',prompt_options,format_func=lambda p:p['name'])
 selected_version=st.selectbox('Version',selected_prompt['versions'])
 if st.button('Promote version'):
  result=requests.post(f"{base}/api/prompts/{selected_prompt['name']}/promote/{selected_version}",headers=headers,timeout=10)
  if result.ok:
   st.success('Prompt version promoted.')
  else:
   st.error(result.text)

st.divider()

st.subheader('Experiments')
with st.form('experiment-create'):
 exp_name=st.text_input('Experiment name')
 exp_kind=st.selectbox('Kind',['ab','shadow'])
 exp_team=st.number_input('Team ID (0 = all teams)',0,100000,0)
 if exp_kind=='ab':
  exp_config=st.text_area('Config JSON','{"variants":[{"name":"control","provider":"groq","weight":50},{"name":"candidate","provider":"gemini","weight":50}]}')
 else:
  exp_config=st.text_area('Config JSON','{"candidate":"gemini","sample_rate":0.1}')
 create_exp=st.form_submit_button('Create experiment')
if create_exp:
 try:
  payload={'name':exp_name,'kind':exp_kind,'team_id':int(exp_team) or None,'config':json.loads(exp_config)}
  result=requests.post(base+'/api/experiments',headers=headers,json=payload,timeout=10)
  st.write(result.json() if result.ok else result.text)
 except json.JSONDecodeError as exc: st.error(f'Invalid JSON: {exc}')
exp_response=requests.get(base+'/api/experiments',headers=headers,timeout=10)
if exp_response.ok:
 for experiment in exp_response.json():
  st.write(experiment)
  report=requests.get(f"{base}/api/experiments/{experiment['id']}/report",headers=headers,timeout=10)
  if report.ok: st.json(report.json())
  if experiment['kind']=='ab':
   variants=[v['name'] for v in experiment['config'].get('variants',[])]
   with st.form(f"feedback-{experiment['id']}"):
    feedback_request=st.text_input('Tomato request ID')
    feedback_variant=st.selectbox('Variant',variants,key=f"variant-{experiment['id']}")
    feedback_score=st.slider('Feedback score',0.0,1.0,0.5,0.05,key=f"score-{experiment['id']}")
    submit_feedback=st.form_submit_button('Record experiment feedback')
   if submit_feedback:
    result=requests.post(f"{base}/api/experiments/{experiment['id']}/feedback",headers=headers,json={'request_id':feedback_request,'variant':feedback_variant,'score':feedback_score},timeout=10)
    if result.ok:
     st.session_state['experiment_feedback_flash']=True
     st.rerun()
    else:
     st.error(result.text)
   feedback_response=requests.get(f"{base}/api/experiments/{experiment['id']}/feedback",headers=headers,timeout=10)
   if feedback_response.ok:
    feedback_rows=feedback_response.json()
    st.caption('Recorded feedback')
    if feedback_rows:
     st.dataframe(feedback_rows,use_container_width=True,hide_index=True)
    else:
     st.caption('No feedback recorded yet.')
   else:
    st.error(feedback_response.text)

st.divider(); st.subheader('Prompt and model evaluation')
st.caption('Runs the built-in 20-case refund dataset against prompt v1 and v2 on Groq and Gemini (80 gateway calls). This uses provider quota and the supplied team key’s budgets.')
with st.form('eval-run-form'):
 eval_team_key=st.text_input('Team API key for evaluation',type='password')
 start_eval=st.form_submit_button('Run v1/v2 × Groq/Gemini evaluation')
if start_eval:
 if not eval_team_key.strip(): st.error('Paste a team API key first.')
 else:
  result=requests.post(base+'/api/eval/run',headers=headers,json={'api_key':eval_team_key.strip()},timeout=15)
  if result.ok: st.success('Evaluation queued. Refresh the run list below to see progress and results.')
  else: st.error(result.text)
eval_runs_response=requests.get(base+'/api/eval/runs',headers=headers,timeout=10)
if eval_runs_response.ok:
 eval_runs=eval_runs_response.json()
 if eval_runs:
  st.dataframe(eval_runs,use_container_width=True,hide_index=True)
  selected_eval_run=st.selectbox('Inspect evaluation run',eval_runs,format_func=lambda run:f"Run #{run['id']} · v{run['prompt_version']} · {run['model']} · {run['status']}",key='selected_eval_run')
  detail=requests.get(f"{base}/api/eval/runs/{selected_eval_run['id']}",headers=headers,timeout=10)
  if detail.ok:
   st.json({'metrics':detail.json().get('metrics',{}),'results':detail.json().get('results',[])})
 else: st.info('No evaluation runs yet.')
else: st.error(eval_runs_response.text)
