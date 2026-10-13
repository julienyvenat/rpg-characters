from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import pytest
from sqlmodel import Session, select
from rpg_characters.core.character import Character
from rpg_characters.core.state_history import StateEvent
from test_skeleton import identity
from test_api_characters import api, headers, create


def initialized(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    response = client.post(path + '/state', headers=headers(token), json={'kind':'initialize','expected_version':1,'operation_id':str(uuid4())})
    assert response.status_code == 200, response.text
    return path, char


def test_campaign_state_owner_human_gm_service_sources_and_live_retries(api):
    client, token, store, access, snapshot = api
    path, char = initialized(api)
    campaign = 'campaign/' + str(uuid4())
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        row.campaign_ref = campaign
        session.add(row)
        session.commit()
    actors = [('user/alice','user','player','player'), ('user/bob','user','gm','human_gm'), ('service/table','service','gm','agent')]
    for version, (subject, use, role, source) in enumerate(actors, 2):
        access.roles[(subject,campaign)] = role
        h = headers(token, sub=subject, token_use=use, roles=['service'] if use == 'service' else ['user'], campaigns={campaign:role})
        request = {'kind':'damage','amount':1,'expected_version':version,'operation_id':str(uuid4())}
        first = client.post(path + '/state', headers=h, json=request)
        assert first.status_code == 200, first.text
        assert client.post(path + '/state', headers=h, json=request).json() == first.json()
        with Session(store.engine) as session:
            event = session.exec(select(StateEvent).where(StateEvent.operation_id == request['operation_id'])).one()
            assert event.actor_sub == subject and event.actor_source == source
        access.roles.pop((subject,campaign))
        assert client.post(path + '/state', headers=h, json=request).status_code == 404
        access.roles[(subject,campaign)] = role
        if subject != 'user/alice':
            assert client.patch(path, headers=h, json={'expected_version':version+1,'operation_id':str(uuid4()),'name':'Hijack'}).status_code == 403
    access.roles[('user/carol',campaign)] = 'player'
    denied = headers(token, sub='user/carol', roles=['admin'], campaigns={campaign:'player'})
    assert client.post(path + '/state', headers=denied, json={'kind':'damage','amount':1,'expected_version':5,'operation_id':str(uuid4())}).status_code == 404


def test_metadata_cas_receipt_dto_and_state_history(api):
    client, token, store, access, snapshot = api
    path, char = initialized(api)
    request = {'expected_version':2,'operation_id':str(uuid4()),'name':'Updated','description':'PRIVATE','description_public':'Visible'}
    first = client.patch(path, headers=headers(token), json=request)
    assert first.status_code == 200, first.text
    damage = client.post(path + '/state', headers=headers(token), json={'kind':'damage','amount':1,'expected_version':3,'operation_id':str(uuid4())})
    assert damage.status_code == 200, damage.text
    assert client.patch(path, headers=headers(token), json=request).json() == first.json()
    current = client.get(path, headers=headers(token)).json()
    assert current['version'] == 4 and current['name'] == 'Updated'
    assert current['state'] == damage.json()['state']
    assert client.patch(path, headers=headers(token), json={**request,'name':'Different'}).status_code == 409
    for fields in ({'owner_sub':'user/bob'}, {'portrait_url':'https://evil.test/'}, {'name':None}, {'description':'x'*16001}, {}):
        assert client.patch(path, headers=headers(token), json={'expected_version':4,'operation_id':str(uuid4()),**fields}).status_code == 422
    access.active = False
    assert client.patch(path, headers=headers(token), json=request).status_code == 403


def test_competing_metadata_changes_preserve_one_version(api):
    client, token, store, access, snapshot = api
    path, char = initialized(api)
    requests = [{'expected_version':2,'operation_id':str(uuid4()),'name':name} for name in ('One','Two')]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda request: client.patch(path, headers=headers(token), json=request), requests))
    assert sorted(response.status_code for response in responses) == [200,409]
    assert client.get(path, headers=headers(token)).json()['version'] == 3
