import pytest
from conftest import progression_snapshot
from test_api_characters import api
from test_skeleton import identity
from test_frontend import login,post
from test_description_creation import profile,description_form
from rpg_characters.core.sso import digest

@pytest.mark.parametrize('stage',['proposal','final_campaigns','final_mutation'])
@pytest.mark.parametrize('revocation',['logout','expiry'])
def test_browser_revocation_never_returns_private_proposal(api,stage,revocation):
 client,token,store,access,_=api
 cookie,_=login(client,token)
 form=description_form(client)
 form['values']['description']=['Une elfe archère protégeant les voyageurs.']
 def revoke():
  if revocation=='logout':client.app.state.sso.logout(cookie)
  else:
   with client.app.state.sso.db() as db:db.execute('UPDATE sessions SET expires = 0 WHERE browser = ?',(digest(cookie),))
 class Proposals:
  def propose(self,*args):
   if stage=='proposal':revoke()
   return profile()
 client.app.state.description_client=Proposals()
 original_campaigns=access.campaign_choices;calls={'campaigns':0,'mutation':0}
 def campaigns(*args):
  result=original_campaigns(*args);calls['campaigns']+=1
  if stage=='final_campaigns' and calls['campaigns']==2:revoke()
  return result
 access.campaign_choices=campaigns
 original_mutation=store.authorize_mutation
 def mutation(*args,**kwargs):
  result=original_mutation(*args,**kwargs);calls['mutation']+=1
  if stage=='final_mutation' and calls['mutation']==2:revoke()
  return result
 store.authorize_mutation=mutation
 response=post(client,form['action'],form['values'])
 assert response.status_code in (401,403)
 assert 'Alix des bois' not in response.text
