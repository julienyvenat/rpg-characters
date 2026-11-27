"""R-5: a sheet stays its owner's property and continues, as a new sheet, in a later campaign."""
from uuid import uuid4

from sqlmodel import Session, select

from rpg_characters.core.character import Character
from rpg_characters.core.history import Revision
from test_api_characters import create, headers
from test_creation_complete import valid_choices
from test_mcp_server import tool
from test_progression_history import advance_request
from test_skeleton import identity
from test_text_sheet import HOMEBREW, TEXT, as_, campaign_with, text_api, text_body


def op(**body):
    return {'operation_id': str(uuid4())} | body


def continued(client, path, auth, campaign, version, **changes):
    return client.post(path + '/continuations', headers=auth, json=op(campaign_ref=campaign, expected_version=version) | changes)


def test_rules_sheet_continues_with_progression_and_fresh_state(text_api):
    client, token, store, access, snapshot = text_api
    first, second = campaign_with(access, 'dnd5e-srd-5.2.1'), campaign_with(access, 'dnd5e-srd-5.2.1')
    claims = {first: 'player', second: 'player'}
    alice = {'Authorization': 'Bearer ' + token(campaigns=claims, scope=['characters:read', 'characters:write', 'characters:state'])}
    char, _ = create(client, token, snapshot, description='Passé privé')
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    leveled = client.post(path + '/level-up', headers=alice, json=advance_request(snapshot, char, 2))
    assert leveled.status_code == 200, leveled.text
    assert client.post(path + '/state', headers=alice, json=op(kind='initialize', expected_version=2)).status_code == 200
    assert client.post(path + '/state', headers=alice, json=op(kind='damage', amount=3, expected_version=3)).status_code == 200
    attached = client.patch(path + '/campaign', headers=alice, json=op(campaign_ref=first, expected_version=4))
    assert attached.status_code == 200, attached.text
    source = attached.json()
    body = op(campaign_ref=second, expected_version=5)
    response = client.post(path + '/continuations', headers=alice, json=body)
    assert response.status_code == 201, response.text
    sheet = response.json()
    assert sheet['id'] != source['id'] and sheet['owner_sub'] == 'user/alice'
    assert sheet['continued_from'] == 'characters:' + source['id'] and source['continued_from'] is None
    assert sheet['campaign_ref'] == second and sheet['universe_ref'] == 'codex:universe/test'
    assert sheet['data'] == source['data'] and sheet['derived'] == source['derived'] and sheet['derived']['total_level'] == 2
    assert sheet['state'] == {} and sheet['portrait_asset'] is None and sheet['version'] == 2
    assert (sheet['name'], sheet['description'], sheet['edition_id'], sheet['adapter_version']) == (
        source['name'], 'Passé privé', source['edition_id'], source['adapter_version'])
    assert sheet['sheet_mode'] == 'rules' and 'combat' in sheet
    # The source keeps its single campaign history, untouched.
    assert client.get(path, headers=alice).json() == source
    assert client.post(path + '/continuations', headers=alice, json=body).json() == sheet
    new = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    assert [row['kind'] for row in client.get(new + '/history', headers=alice).json()['items']] == ['creation', 'level_up']
    # The new sheet replays: state, progression and listing all work.
    up = client.post(new + '/level-up', headers=alice, json=advance_request(snapshot, sheet, 3))
    assert up.status_code == 200, up.text
    assert up.json()['derived']['total_level'] == 3
    initialized = client.post(new + '/state', headers=alice, json=op(kind='initialize', expected_version=3))
    assert initialized.status_code == 200, initialized.text
    assert initialized.json()['state']['hp_current'] > 0
    assert client.get('/api/v1/characters?campaign_ref=' + second, headers=alice).json()['total'] == 1
    assert client.get(new + '/check-bonuses', headers=alice).status_code == 200
    # Conflicts: same campaign, second continuation, reused operation, stale version.
    for response, code in ((continued(client, path, alice, first, 5), 'same_campaign'),
                           (continued(client, path, alice, second, 5), 'continuation_exists'),
                           (client.post(path + '/continuations', headers=alice, json=body | {'expected_version': 4}), 'operation_conflict')):
        assert response.status_code == 409 and response.json()['error']['code'] == code, response.text
    third = campaign_with(access, 'dnd5e-srd-5.2.1')
    alice3 = {'Authorization': 'Bearer ' + token(campaigns={third: 'player'}, scope=['characters:write', 'characters:read'])}
    assert continued(client, path, alice3, third, 4).status_code == 409
    other_universe = campaign_with(access, 'dnd5e-srd-5.2.1')
    access.universes[other_universe] = 'codex:universe/elsewhere'
    alice4 = {'Authorization': 'Bearer ' + token(campaigns={other_universe: 'player'}, scope=['characters:write'])}
    assert continued(client, path, alice4, other_universe, 5).status_code == 422
    with Session(store.engine) as session:
        assert len(session.exec(select(Character)).all()) == 2
        assert {row.kind for row in session.exec(select(Revision).where(Revision.character_id == sheet['id']))} == {
            'creation', 'level_up', 'state:initialize'}


def test_only_the_owner_continues(text_api):
    client, token, store, access, snapshot = text_api
    first, second = campaign_with(access, 'dnd5e-srd-5.2.1'), campaign_with(access, 'dnd5e-srd-5.2.1')
    alice = as_(token, 'user/alice', first, 'player')
    char = client.post('/api/v1/characters', headers=alice, json={
        'name': 'Hero', 'expected_version': 0, 'operation_id': str(uuid4()), 'campaign_ref': first,
        'choices': valid_choices(snapshot)})
    assert char.status_code == 201, char.text
    path = '/api/v1/characters/' + char.json()['id'].split('/')[-1]
    for sub, role, status in (('user/bob', 'player', 404), ('user/gm', 'gm', 404), ('service/gm-agents', 'gm', 403)):
        assert continued(client, path, as_(token, sub, second, role), second, 1).status_code == status, sub
    assert continued(client, path, as_(token, 'user/alice', 'campaign/' + str(uuid4()), 'player'),
                     'campaign/' + str(uuid4()), 1).status_code == 404
    access.active = False
    assert continued(client, path, as_(token, 'user/alice', second, 'player'), second, 1).status_code == 403
    access.active = True
    archived = client.request('DELETE', path, headers=alice, json=op(expected_version=1))
    assert archived.status_code == 200, archived.text
    assert continued(client, path, as_(token, 'user/alice', second, 'player'), second, 2).status_code == 404


def test_text_sheet_continues_and_mcp_tool(text_api):
    client, token, store, access, snapshot = text_api
    first, second, rules = campaign_with(access), campaign_with(access), campaign_with(access, 'dnd5e-srd-5.2.1')
    claims = {first: 'player', second: 'player', rules: 'player'}
    alice = {'Authorization': 'Bearer ' + token(campaigns=claims, scope=['characters:read', 'characters:write'])}
    sheet = client.post('/api/v1/characters', headers=alice, json=text_body(campaign_ref=first)).json()
    ident = sheet['id'].split('/')[-1]
    assert continued(client, '/api/v1/characters/' + ident, alice, rules, 1).status_code == 422
    body = op(campaign_ref=second, expected_version=1)
    result = tool(client, 'continue_character', {'ident': ident, 'body': body}, alice)
    assert not result.get('isError'), result
    copy = result['structuredContent']
    assert copy['sheet_mode'] == 'text' and copy['data'] == {'text_sheet': TEXT} and copy['derived'] == {}
    assert copy['edition_id'] == HOMEBREW and copy['campaign_ref'] == second and copy['continued_from'] == 'characters:' + sheet['id']
    assert client.post('/api/v1/characters/' + ident + '/continuations', headers=alice, json=body).json() == copy
    renamed = client.patch('/api/v1/characters/' + copy['id'].split('/')[-1], headers=alice,
                           json=op(expected_version=1, name='Kira II'))
    assert renamed.status_code == 200, renamed.text
