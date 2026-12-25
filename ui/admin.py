import streamlit as st, requests, os
st.set_page_config(page_title='Tomato AI Platform',layout='wide')
st.title('🍅 Tomato AI Platform')
base=os.getenv('PLATFORM_URL','http://localhost:8001'); token=os.getenv('ADMIN_TOKEN','change-me')
headers={'Authorization':f'Bearer {token}'}
try:
 data=requests.get(base+'/api/dashboard',headers=headers,timeout=5).json()
 c1,c2,c3,c4=st.columns(4)
 c1.metric('Requests',data.get('requests',0)); c2.metric('p50 latency',f"{data.get('p50_ms',0)} ms"); c3.metric('p95 latency',f"{data.get('p95_ms',0)} ms"); c4.metric('Error rate',f"{data.get('error_rate',0):.1%}")
 st.subheader('Spend by team'); st.bar_chart(data.get('spend_by_team',{}))
 st.subheader('Recent traces'); st.dataframe(data.get('recent_traces',[]),use_container_width=True)
except Exception as e: st.warning(f'Platform API unavailable: {e}')

st.divider(); st.subheader('Create team')
with st.form('team'):
 name=st.text_input('Team name'); rpm=st.number_input('Requests/minute',1,10000,60); budget=st.number_input('Daily budget (INR)',1.0,100000.0,100.0); policy=st.selectbox('Routing policy',['cheapest','fastest','best_quality']); submit=st.form_submit_button('Create team')
 if submit:
  result=requests.post(base+'/api/teams',headers=headers,json={'name':name,'rpm':rpm,'budget_inr':budget,'policy':policy},timeout=10)
  if result.ok: st.success('Team created. Copy this key now:'); st.code(result.json()['api_key'])
  else: st.error(result.text)

st.subheader('Prompt registry')
with st.form('prompt'):
 pname=st.text_input('Prompt name'); template=st.text_area('Template (Python format variables)'); create=st.form_submit_button('Create new immutable version')
 if create:
  result=requests.post(base+'/api/prompts',headers=headers,json={'name':pname,'template':template},timeout=10)
  st.write(result.json() if result.ok else result.text)
