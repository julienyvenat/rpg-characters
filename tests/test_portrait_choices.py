import json
from uuid import uuid4
import httpx
import pytest
from conftest import progression_snapshot
from test_frontend_portrait import portrait_ui
from test_frontend import login
from test_skeleton import identity
from rpg_characters.core.access import DependencyUnavailable


def test_gallery_only_uses_authorized_owner_and_campaign(portrait_ui):
    client,token,char,access,_,_=portrait_ui
    calls=[]
    def transport(request):
        calls.append(json.loads(request.content))
        assert request.url.path=='/api/v1/character-portraits/choices'
        assert request.url.params['limit']=='50' and request.url.params['offset']=='0'
        return httpx.Response(200,json={'items':[{'asset_ref':'media:asset/'+str(uuid4()),'label':'<script>evil</script>'}],'total':1,'limit':50,'offset':0})
    client.app.state.media.transport=httpx.MockTransport(transport)
    login(client,token)
    page=client.get('/characters/'+char['id'].split('/')[-1])
    assert page.status_code==200
    assert calls==[{'owner_sub':'user/alice','campaign_ref':None}]
    assert '&lt;script&gt;evil&lt;/script&gt;' in page.text and '<script>evil</script>' not in page.text
    assert 'name="asset_ref" required' in page.text and 'name="asset_ref" value=' not in page.text
    assert 'action="/characters/'+char['id'].split('/')[-1]+'/portrait-jobs' not in page.text
    calls.clear()
    login(client,token,sub='user/bob')
    assert client.get('/characters/'+char['id'].split('/')[-1]).status_code==404
    assert calls==[]


@pytest.mark.parametrize('body', [{'items':[],'total':1}, {'items':[],'total':1,'offset':'bad','limit':50}, {'items':[],'total':-1,'offset':0,'limit':50}])
def test_malformed_page_rejected_by_client(portrait_ui,body):
    client,_,_,_,_,_=portrait_ui
    client.app.state.media.transport=httpx.MockTransport(lambda r:httpx.Response(200,json=body))
    with pytest.raises(DependencyUnavailable):
        client.app.state.media.choices('user/alice',None,'review')


def test_campaign_gm_cannot_browse_someone_elses_gallery(portrait_ui):
    from sqlmodel import Session
    from rpg_characters.core.character import Character
    client,token,char,access,_,_=portrait_ui
    campaign='campaign/gallery-review'
    with Session(client.app.state.characters.engine) as db:
        row=db.get(Character,char['id']);row.campaign_ref=campaign;db.add(row);db.commit()
    access.roles['user/alice',campaign]='player'
    access.roles['user/bob',campaign]='gm'
    calls=[]
    def transport(request):
        calls.append(request.url.path)
        return httpx.Response(404)
    client.app.state.media.transport=httpx.MockTransport(transport)
    login(client,token,sub='user/bob',campaigns={campaign:'gm'})
    result=client.get('/characters/'+char['id'].split('/')[-1])
    assert result.status_code==200
    assert '/api/v1/character-portraits/choices' not in calls
    assert 'id="portrait"' not in result.text


def test_client_requests_only_media_read_for_exact_fixed_origin(portrait_ui):
    client,_,_,_,_,_=portrait_ui
    scopes=[]
    class Tokens:
        def token(self,audience,requested):
            scopes.append((audience,requested));return 'review-service-token'
        def forget_without(self,campaign,audience): pass
    client.app.state.media.tokens=Tokens()
    def transport(request):
        assert str(request.url).startswith('http://localhost/api/v1/character-portraits/choices?')
        assert request.headers['authorization']=='Bearer review-service-token'
        assert json.loads(request.content)=={'owner_sub':'user/alice','campaign_ref':'campaign/gallery-review'}
        return httpx.Response(200,json={'items':[],'total':0,'offset':50,'limit':50})
    client.app.state.media.transport=httpx.MockTransport(transport)
    assert client.app.state.media.choices('user/alice','campaign/gallery-review','review',50)['items']==[]
    assert scopes==[('rpg-media',('media:read',))]


def test_selected_portrait_submits_through_ownership_authority(portrait_ui):
    from test_frontend import Forms, post
    client,token,char,_,_,_=portrait_ui
    asset='media:asset/'+str(uuid4())
    proofs=[]
    def transport(request):
        if request.url.path.endswith('/character-portraits/choices'):
            return httpx.Response(200,json={'items':[{'asset_ref':asset,'label':'Portrait d’Alix'}],'total':1,'limit':50,'offset':0})
        assert request.url.path.endswith('/verify-character-portrait')
        proofs.append(json.loads(request.content))
        return httpx.Response(200,json={'asset_ref':asset,'valid':True})
    client.app.state.media.transport=httpx.MockTransport(transport)
    login(client,token)
    path='/characters/'+char['id'].split('/')[-1]
    page=client.get(path)
    form=next(f for f in Forms(page.text).forms if '/portrait?' in f['action'])
    assert form['values']['asset_ref']==[asset]
    assert post(client,form['action'],form['values']).status_code==303
    assert proofs==[{'owner_sub':'user/alice','campaign_ref':None}]
