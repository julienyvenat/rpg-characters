"""Distinct, stable 409 detail codes for archive / detach / restore (owner-only paths)."""
from uuid import uuid4

import pytest
from sqlmodel import Session

from rpg_characters.core.character import Character
from test_api_characters import api, create, headers  # noqa: F401  (fixture)
from test_campaigns import member
from test_mcp_server import tool
from test_restore07 import archive, attached_archived, mutation, path_of
from test_skeleton import identity  # noqa: F401  (fixture)

ASSET = {'inventory': [{'ref': 'codex:item/torch', 'quantity': 1}], 'abilities': []}


def attached(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = path_of(char)
    version = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(1)}).json()['version']
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False
    return client, token, store, access, auth, char, path, version


def row(store, char):
    with Session(store.engine) as session:
        value = session.get(Character, char['id'])
        return value.version, value.archived_at, value.campaign_ref


def set_state(store, char, state):
    store._replay = lambda *args, **kwargs: None  # direct state injection, replay is not under test
    with Session(store.engine) as session:
        value = session.get(Character, char['id'])
        value.state = state
        session.add(value)
        session.commit()


def code_of(response):
    assert response.status_code == 409, response.text
    return response.json()['error']['code']


def archive_call(client, auth, path, version):
    return client.request('DELETE', path, headers=auth, json=mutation(version))


def detach_call(client, auth, path, version):
    return client.post(path + '/campaign/detach', headers=auth, json=mutation(version))


def restore_call(client, auth, path, version):
    return client.post(path + '/restore', headers=auth, json=mutation(version))


@pytest.mark.parametrize('call', [archive_call, detach_call])
def test_engaged_assigned_stale_and_assets_have_their_own_code(api, call):
    client, token, store, access, auth, char, path, version = attached(api)
    before = row(store, char)
    access.character_engagement = lambda *args: True
    assert code_of(call(client, auth, path, version)) == 'character_engaged'
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: True
    assert code_of(call(client, auth, path, version)) == 'character_assigned'
    access.character_assigned = lambda *args: False
    assert code_of(call(client, auth, path, version + 5)) == 'version_conflict'
    assert row(store, char) == before  # refusals mutate nothing
    set_state(store, char, ASSET)
    assert code_of(call(client, auth, path, version)) == 'character_has_assets'
    assert row(store, char) == before
    set_state(store, char, {'inventory': [], 'abilities': []})
    assert call(client, auth, path, version).status_code == 200
    assert row(store, char) != before  # real mutation once the cause is gone


def test_detach_of_a_private_sheet_or_replayed_operation_codes(api):
    client, token, store, access, auth, char, path, version = attached(api)
    body = mutation(version)
    assert client.post(path + '/campaign/detach', headers=auth, json=body).status_code == 200
    again = client.post(path + '/campaign/detach', headers=auth, json=mutation(version + 1))
    assert code_of(again) == 'character_not_attached'
    other = client.post(path + '/campaign/detach', headers=auth, json={**body, 'expected_version': version + 9})
    assert code_of(other) == 'operation_conflict'


def test_restore_codes_one_per_cause(api):
    client, token, store, access, auth, char, path, version = attached_archived(api)
    before = row(store, char)
    access.character_engagement = lambda *args: True
    assert code_of(restore_call(client, auth, path, version)) == 'character_engaged'
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: True
    assert code_of(restore_call(client, auth, path, version)) == 'character_assigned'
    access.character_assigned = lambda *args: False
    assert code_of(restore_call(client, auth, path, version + 3)) == 'version_conflict'
    saved = access.roles.pop(('user/alice', 'campaign/first'))
    assert code_of(restore_call(client, auth, path, version)) == 'campaign_invalid'
    set_state(store, char, ASSET)
    opt = {**mutation(version), 'detach_if_campaign_invalid': True}
    assert code_of(client.post(path + '/restore', headers=auth, json=opt)) == 'character_has_assets'
    assert row(store, char) == before
    access.roles['user/alice', 'campaign/first'] = saved
    set_state(store, char, {'inventory': [], 'abilities': []})
    assert restore_call(client, auth, path, version).status_code == 200
    assert code_of(restore_call(client, auth, path, version + 1)) == 'character_not_archived'


def test_non_owner_and_non_member_keep_the_generic_404(api):
    client, token, store, access, auth, char, path, version = attached(api)
    access.character_engagement = lambda *args: True  # the cause exists, nobody else may learn it
    access.roles['user/bob', 'campaign/first'] = 'player'
    bob = headers(token, sub='user/bob', campaigns={'campaign/first': 'player'})
    for response in (archive_call(client, bob, path, version), detach_call(client, bob, path, version),
                     restore_call(client, bob, path, version)):
        assert response.status_code == 404 and response.json()['error']['code'] == 'not_found'
    # An owner whose campaign claim is not backed by Hub gets 404 too, before any engagement check.
    access.roles.pop(('user/alice', 'campaign/first'))
    assert archive_call(client, auth, path, version).json()['error']['code'] == 'not_found'
    assert row(store, char)[1] is None


def test_mcp_returns_the_same_detail_code(api):
    client, token, store, access, auth, char, path, version = attached(api)
    access.character_engagement = lambda *args: True
    result = tool(client, 'archive_character', {'ident': path.split('/')[-1], 'body': mutation(version)}, auth)
    assert result['isError'] and result['structuredContent']['error']['code'] == 'character_engaged'


def test_fresh_authority_projection_never_exposes_gameplay_and_matches_mcp(api):
    client,token,store,access,auth,char,path,version=attached(api)
    response=client.get(path+'/authority',headers=auth)
    assert response.status_code==200
    value=response.json()
    assert set(value)=={'id','owner_sub','campaign_ref','edition_id','universe_ref','name','version'}
    assert value['id']==char['id'] and value['version']==version
    result=tool(client,'get_character_authority',{'ident':path.split('/')[-1]},auth)
    assert result['structuredContent']==value
    access.roles['user/bob','campaign/first']='player'
    bob=headers(token,sub='user/bob',campaigns={'campaign/first':'player'})
    assert client.get(path+'/authority',headers=bob).status_code==403
    with Session(store.engine) as db:
        character=db.get(Character,char['id'])
        character.campaign_ref='campaign/not-allowed'
        db.add(character);db.commit()
    assert client.get(path+'/authority',headers=auth).status_code==404
