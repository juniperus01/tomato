"""Basic concurrent gateway load scenario. Set TEAM_API_KEY before running."""
import os, json
from locust import HttpUser, task, between

class GatewayUser(HttpUser):
    wait_time=between(0.1,0.5)
    def on_start(self):
        self.client.headers.update({'Authorization':'Bearer '+os.environ.get('TEAM_API_KEY',''),'Content-Type':'application/json'})
    @task
    def completion(self):
        self.client.post('/v1/chat/completions',data=json.dumps({'model':'auto','messages':[{'role':'user','content':'Return the word tomato.'}]}),name='chat-completions')
