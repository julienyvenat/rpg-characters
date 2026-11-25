"""Two-sheet gifts commit and replay as one transaction."""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from rpg_characters.core.state_history import ItemInstance, ItemAudit
from test_api_characters import CatalogTransport, CurrentAccess
from test_creation_complete import valid_choices
from test_skeleton import identity


def test_gift_and_forced_quest_move_are_atomic_and_replayable(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version=game_snapshot['data']['version'])
    access = CurrentAccess()
    with TestClient(create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=access)) as client:
        campaign = 'campaign/' + str(uuid4())
        sheets = {}
        for name in ('alice', 'bob'):
            sub = 'user/' + name
            h = {'Authorization': 'Bearer ' + token(sub=sub, scope=['characters:read','characters:write','characters:state'],
                                                      campaigns={campaign:'player'})}
            body = {'name': name, 'expected_version': 0, 'operation_id': str(uuid4()),
                    'choices': valid_choices(game_snapshot)}
            created = client.post('/api/v1/characters', headers=h, json=body)
            assert created.status_code == 201, created.text
            ident = created.json()['id']
            path = '/api/v1/characters/' + ident.split('/')[-1]
            initialized = client.post(path + '/state', headers=h, json={
                'kind':'initialize','expected_version':1,'operation_id':str(uuid4())})
            assert initialized.status_code == 200, initialized.text
            with Session(client.app.state.characters.engine) as session:
                row = session.get(Character, ident)
                row.campaign_ref = campaign
                session.add(row)
                session.commit()
            access.roles[(sub, campaign)] = 'player'
            sheets[name] = (ident, path, h)
        access.roles[('user/gm', campaign)] = 'gm'
        gm = {'Authorization': 'Bearer ' + token(sub='user/gm', scope=['characters:read','characters:state','characters:grant'],
                                                 campaigns={campaign:'gm'})}
        alice, a_path, a_h = sheets['alice']
        bob, b_path, b_h = sheets['bob']
        grant = {'kind':'grant_item','ref':'equipment/rope','quantity':2,'reason':'Found stash',
                 'expected_version':2,'operation_id':str(uuid4())}
        g = client.post(a_path+'/inventory/grants',headers=gm,json=grant)
        assert g.status_code == 200, g.text
        gift = {'kind':'gift','recipient_id':bob,'ref':'equipment/rope','quantity':1,
                'expected_version':3,'recipient_expected_version':2,'operation_id':str(uuid4())}
        sent = client.post(a_path+'/inventory/transfers',headers=a_h,json=gift)
        assert sent.status_code == 200, sent.text
        assert client.post(a_path+'/inventory/transfers',headers=a_h,json=gift).json() == sent.json()
        assert client.get(a_path+'/inventory',headers=a_h).status_code == 200
        got = client.get(b_path+'/inventory',headers=b_h)
        assert got.status_code == 200, got.text
        assert any(row['ref']=='equipment/rope' for row in got.json()['items'])
        quest_id = str(uuid4())
        marked = {'kind':'grant_item','ref':'equipment/dagger','quantity':1,'binding':'quest',
                  'instance_id':quest_id,'reason':'Quest token','expected_version':4,
                  'operation_id':str(uuid4())}
        q = client.post(a_path+'/inventory/grants',headers=gm,json=marked)
        assert q.status_code == 200, q.text
        access.character_engagement = lambda *args: False
        access.character_assigned = lambda *args: False
        assert client.request('DELETE', a_path, headers=a_h, json={
            'expected_version':5, 'operation_id':str(uuid4())}).status_code == 409
        agent = {'Authorization': 'Bearer ' + token(sub='service/gm-agents',token_use='service',roles=['service'],
                    scope=['characters:read','characters:state','characters:grant'],campaigns={campaign:'gm'})}
        access.roles[('service/gm-agents',campaign)] = 'gm'
        assert client.post(a_path+'/inventory/transfers',headers=agent,json={
            'kind':'force','recipient_id':bob,'ref':'equipment/dagger','quantity':1,
            'instance_id':quest_id,'reason':'Unauthorized marked move','expected_version':5,
            'recipient_expected_version':3,'operation_id':str(uuid4())}).status_code == 403
        assert client.post(b_path+'/inventory/grants',headers=gm,
                           json={**marked,'expected_version':3,'operation_id':str(uuid4())}).status_code in (409,422)
        quest_gift = {
            'kind':'gift','recipient_id':bob,'ref':'equipment/dagger','quantity':1,
            'instance_id':quest_id,'expected_version':5,'recipient_expected_version':3,
            'operation_id':str(uuid4())}
        denied = client.post(a_path+'/inventory/transfers',headers=a_h,json=quest_gift)
        assert denied.status_code == 403
        approved = client.post(a_path+'/inventory/quest-gift-approvals',headers=gm,json=quest_gift)
        assert approved.status_code == 200, approved.text
        assert client.post(a_path+'/inventory/quest-gift-approvals',headers=agent,
                           json={**quest_gift,'operation_id':str(uuid4())}).status_code == 403
        assert client.post(a_path+'/inventory/transfers',headers=a_h,json=quest_gift).status_code == 200
        access.roles.pop(('user/gm', campaign))
        assert client.post(a_path+'/inventory/transfers',headers=a_h,json=quest_gift).status_code == 200
        access.roles[('user/gm', campaign)] = 'gm'
        forced = client.post(b_path+'/inventory/transfers',headers=gm,json={
            'kind':'reverse','recipient_id':alice,'ref':'equipment/dagger','quantity':1,
            'instance_id':quest_id,'reason':'Reverse quest gift','expected_version':4,
            'recipient_expected_version':6,'operation_id':str(uuid4()),
            'reverses_operation_id':quest_gift['operation_id']})
        assert forced.status_code == 200, forced.text
        with Session(client.app.state.characters.engine) as session:
            registry = session.get(ItemInstance,quest_id)
            assert registry.holder_id == alice
        assert client.get(a_path,headers=a_h).status_code == 200
        assert client.get(b_path,headers=b_h).status_code == 200
        access.item = lambda char, ref, catalog, req: {
            'id':'item/lantern','universe_id':'universe/test','category':'other','rules_ref':None}
        codex = client.post(a_path+'/inventory/grants',headers=gm,json={
            'kind':'grant_item','ref':'codex:item/lantern','quantity':1,'reason':'Codex grant',
            'expected_version':7,'operation_id':str(uuid4())})
        assert codex.status_code == 200, codex.text
        codex_gift = client.post(a_path+'/inventory/transfers',headers=a_h,json={
            'kind':'gift','recipient_id':bob,'ref':'codex:item/lantern','quantity':1,
            'expected_version':8,'recipient_expected_version':5,'operation_id':str(uuid4())})
        assert codex_gift.status_code == 200, codex_gift.text
        later = client.post(b_path+'/state',headers=b_h,json={
            'kind':'damage','amount':1,'expected_version':6,'operation_id':str(uuid4())})
        assert later.status_code == 200, later.text
        assert any(item['ref']=='codex:item/lantern' for item in later.json()['state']['inventory'])
        with Session(client.app.state.characters.engine) as session:
            audits = session.exec(select(ItemAudit)).all()
            assert audits and all(audit.request_id for audit in audits)
            assert len([row for row in audits if row.service == 'service/gm-agents']) == 0
        concurrent = [{
            'kind':'gift','recipient_id':bob,'ref':'equipment/rope','quantity':1,
            'expected_version':9,'recipient_expected_version':7,'operation_id':str(uuid4())}
            for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda body: client.post(a_path+'/inventory/transfers',
                                                                headers=a_h,json=body), concurrent))
        assert sorted(response.status_code for response in responses) == [200,409]
        rules_grant = client.post(a_path+'/inventory/grants',headers=gm,json={
            'kind':'grant_item','ref':'rules:equipment/rope','quantity':1,'reason':'Rules item',
            'expected_version':10,'operation_id':str(uuid4())})
        assert rules_grant.status_code == 200, rules_grant.text
        rules_gift = client.post(a_path+'/inventory/transfers',headers=a_h,json={
            'kind':'gift','recipient_id':bob,'ref':'rules:equipment/rope','quantity':1,
            'expected_version':11,'recipient_expected_version':8,'operation_id':str(uuid4())})
        assert rules_gift.status_code == 200, rules_gift.text
        assert client.get(b_path+'/inventory',headers=b_h).status_code == 200
