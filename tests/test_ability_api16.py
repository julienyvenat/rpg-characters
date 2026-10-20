from uuid import uuid4
from dataclasses import replace

from fastapi.testclient import TestClient
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport, CurrentAccess, create
from test_creation_complete import valid_choices
from test_skeleton import identity


def test_ability_grant_requires_gm_and_owner_approval_before_removal(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version=game_snapshot['data']['version'])
    access = CurrentAccess()
    with TestClient(create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=access)) as client:
        character, _ = create(client, token, game_snapshot)
        path = '/api/v1/characters/' + character['id'].split('/')[-1]
        owner = {'Authorization': 'Bearer ' + token(scope=['characters:read', 'characters:write', 'characters:state'])}
        initialized = client.post(path + '/state', headers=owner,
                                  json={'kind': 'initialize', 'expected_version': 1,
                                        'operation_id': str(uuid4())})
        assert initialized.status_code == 200, initialized.text
        campaign = 'campaign/' + str(uuid4())
        with Session(client.app.state.characters.engine) as session:
            row = session.get(Character, character['id'])
            row.campaign_ref = campaign
            session.add(row)
            session.commit()
        access.roles[('user/alice', campaign)] = 'player'
        access.roles[('user/bob', campaign)] = 'gm'
        access.ability = lambda char, ref, catalog, req: {
            'ref': ref, 'source': 'codex', 'max_uses': 2, 'recharge': 'long_rest'}
        access.campaign_players = lambda ref, req: {'user/alice'}
        owner = {'Authorization': 'Bearer ' + token(scope=['characters:read', 'characters:write', 'characters:state'],
                                                    campaigns={campaign: 'player'})}
        gm = {'Authorization': 'Bearer ' + token(sub='user/bob', scope=['characters:read', 'characters:state', 'characters:grant'],
                                                 campaigns={campaign: 'gm'})}
        ref = 'codex:ability/night-sight'
        grant = {'kind': 'grant_ability', 'ref': ref, 'expected_version': 2,
                 'operation_id': str(uuid4()), 'reason': 'Quest reward'}
        assert client.post(path + '/abilities/operations', headers=owner, json=grant).status_code in (403, 404)
        first = client.post(path + '/abilities/operations', headers=gm, json=grant)
        assert first.status_code == 200, first.text
        assert first.json()['state']['abilities'][0]['max_uses'] == 2
        assert client.post(path + '/abilities/operations', headers=gm, json=grant).json() == first.json()
        access.roles[('user/alice', campaign)] = 'gm'
        own_gm = {'Authorization': 'Bearer ' + token(scope=['characters:read','characters:write','characters:state','characters:grant'],
                                                        campaigns={campaign:'gm'})}
        assert client.post(path + '/abilities/operations', headers=own_gm, json={
            'kind':'grant_ability','ref':'rules:spell/fireball','reason':'Self grant',
            'expected_version':3,'operation_id':str(uuid4())}).status_code == 403
        access.roles[('user/alice', campaign)] = 'player'
        use = {'kind': 'use_ability', 'ref': ref, 'amount': 1, 'expected_version': 3,
               'operation_id': str(uuid4())}
        assert client.post(path + '/abilities/operations', headers=owner, json=use).status_code == 200
        removal = {'kind': 'remove_ability', 'ref': ref, 'expected_version': 4,
                   'operation_id': str(uuid4()), 'reason': 'GM ruling'}
        assert client.post(path + '/abilities/operations', headers=gm, json=removal).status_code == 403
        assert client.post(path + '/abilities/operations', headers=owner, json=removal).status_code in (403, 404)
        approval = {key: removal[key] for key in ('ref', 'expected_version', 'operation_id')}
        assert client.post(path + '/abilities/removal-approvals', headers=owner, json=approval).status_code == 200
        removed = client.post(path + '/abilities/operations', headers=gm, json=removal)
        assert removed.status_code == 200, removed.text
        assert removed.json()['state']['abilities'] == []
        assert removed.json()['state']['ability_debts'][ref] == 1
        access.roles.pop(('user/bob', campaign))
        assert client.post(path + '/abilities/operations', headers=gm, json=removal).status_code == 404


def test_unanimous_players_recomputed_and_service_cannot_vote(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version=game_snapshot['data']['version'])
    access = CurrentAccess()
    with TestClient(create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=access)) as client:
        created = client.post('/api/v1/characters',headers={'Authorization':'Bearer '+token(
            scope=['characters:read','characters:write','characters:state'])},json={
            'name':'Vote target','expected_version':0,'operation_id':str(uuid4()),
            'choices':valid_choices(game_snapshot)})
        assert created.status_code == 201, created.text
        ident = created.json()['id']
        path = '/api/v1/characters/'+ident.split('/')[-1]
        owner = {'Authorization':'Bearer '+token(scope=['characters:read','characters:write','characters:state'])}
        assert client.post(path+'/state',headers=owner,json={
            'kind':'initialize','expected_version':1,'operation_id':str(uuid4())}).status_code == 200
        campaign = 'campaign/'+str(uuid4())
        with Session(client.app.state.characters.engine) as session:
            row = session.get(Character,ident)
            row.campaign_ref = campaign
            session.add(row)
            session.commit()
        for sub, role in [('user/alice','player'),('user/gm','gm'),
                          ('user/carol','player'),('user/dave','player')]:
            access.roles[(sub,campaign)] = role
        roster = {'user/carol','user/dave'}
        access.campaign_players = lambda ref, req: set(roster)
        access.ability = lambda char, ref, catalog, req: {
            'ref':ref,'source':'codex','max_uses':1,'recharge':'none'}
        gm = {'Authorization':'Bearer '+token(sub='user/gm',scope=[
            'characters:read','characters:state','characters:grant'],campaigns={campaign:'gm'})}
        ref = 'codex:ability/night-sight'
        assert client.post(path+'/abilities/operations',headers=gm,json={
            'kind':'grant_ability','ref':ref,'reason':'GM grant','expected_version':2,
            'operation_id':str(uuid4())}).status_code == 200
        removal = {'kind':'remove_ability','ref':ref,'reason':'Group decision',
                   'expected_version':3,'operation_id':str(uuid4())}
        vote = {key:removal[key] for key in ('ref','expected_version','operation_id')}
        def voter(sub):
            return {'Authorization':'Bearer '+token(sub=sub,scope=['characters:read'],
                                                     campaigns={campaign:'player'})}
        service = {'Authorization':'Bearer '+token(sub='service/gm-agents',token_use='service',
            roles=['service'],scope=['characters:read','characters:grant'],campaigns={campaign:'gm'})}
        assert client.post(path+'/abilities/removal-approvals',headers=service,json=vote).status_code == 403
        assert client.post(path+'/abilities/removal-approvals',headers=voter('user/carol'),json=vote).status_code == 200
        assert client.post(path+'/abilities/operations',headers=gm,json=removal).status_code == 403
        assert client.post(path+'/abilities/removal-approvals',headers=voter('user/dave'),json=vote).status_code == 200
        roster.add('user/eve')
        assert client.post(path+'/abilities/operations',headers=gm,json=removal).status_code == 403
        roster.remove('user/eve')
        assert client.post(path+'/abilities/operations',headers=gm,json=removal).status_code == 200
