"""Campaign sheets: owner-only progression and GM-declared rests (journalised server proof)."""
from uuid import uuid4

import pytest
from dataclasses import replace
from fastapi.testclient import TestClient
from copy import deepcopy
from sqlmodel import Session, select
from rpg_characters.core.character import Character

from rpg_characters.api.app import create_app

from rpg_characters.core.state_history import StateEvidence, StateEvent
from test_api_characters import api, create, headers, CatalogTransport, CurrentAccess
from test_progression_history import advance_request
from test_skeleton import identity
from test_mcp_server import tool, payload

CAMPAIGN = 'campaign/first'


@pytest.fixture
def game_api(identity, game_snapshot):
    settings, token = identity
    access = CurrentAccess()
    app = create_app(replace(settings, mechanics_version='1.3.1'),
                     rules_transport=CatalogTransport(game_snapshot), access_gateway=access)
    with TestClient(app) as client:
        yield client, token, app.state.characters, access, game_snapshot


def attached(api):
    client, token, store, access, snapshot = api
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('service/table', 'gm'), ('user/carol', 'player')):
        access.roles[sub, CAMPAIGN] = role
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    owner = headers(token, campaigns={CAMPAIGN: 'player'})
    response = client.patch(path + '/campaign', headers=owner, json={
        'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    return client, token, store, access, snapshot, char, path, owner


def gm(token, sub='user/bob', use='user'):
    return headers(token, sub=sub, token_use=use, roles=['service'] if use == 'service' else ['user'],
                   campaigns={CAMPAIGN: 'gm'})


def test_owner_levels_up_campaign_sheet_but_gm_and_player_cannot(api):
    client, token, store, access, snapshot, char, path, owner = attached(api)
    request = advance_request(snapshot, char, 2) | {'expected_version': 2}
    for denied in (gm(token), gm(token, 'service/table', 'service'),
                   headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})):
        assert client.post(path + '/level-up', headers=denied, json=request).status_code in (403, 404)
    assert client.get(path, headers=owner).json()['version'] == 2
    response = client.post(path + '/level-up', headers=owner, json=request)
    assert response.status_code == 200, response.text
    assert response.json()['derived']['total_level'] == 2 
    assert client.get(path, headers=owner).json()['campaign_ref'] == CAMPAIGN
    assert client.post(path + '/level-up', headers=owner, json=request).json() == response.json()
    access.roles.pop(('user/alice', CAMPAIGN))
    other = advance_request(snapshot, char, 3) | {'expected_version': 3}
    assert client.post(path + '/level-up', headers=owner, json=other).status_code == 404


def rest_body(version, kind='short', hp=None, **changes):
    long = kind == 'long'
    body = {'kind': kind, 'expected_version': version, 'operation_id': str(uuid4()),
            'started_at': 0, 'ended_at': 28800 if long else 3600, 'initial_hp': hp,
            'sleep_seconds': 21600 if long else 0, 'light_activity_seconds': 7200 if long else 3600}
    return body | changes


def test_rest_is_declared_by_gm_only_and_journalised(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    init = client.post(path + '/state', headers=owner, json={
        'kind': 'initialize', 'expected_version': 2, 'operation_id': str(uuid4())})
    assert init.status_code == 200, init.text
    hp = init.json()['state']['hp_current']
    damage = client.post(path + '/state', headers=owner, json={
        'kind': 'damage', 'amount': 3, 'expected_version': 3, 'operation_id': str(uuid4())})
    assert damage.status_code == 200
    body = rest_body(4, 'long', hp=hp - 3)
    # The owner, a third player, or a forged player-supplied proof never rests the sheet.
    for denied in (owner, headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})):
        assert client.post(path + '/rest', headers=denied, json=body).status_code in (403, 404)
    assert client.post(path + '/state', headers=gm(token), json={
        'kind': 'long_rest', 'expected_version': 4, 'operation_id': str(uuid4())}).status_code == 422
    assert client.get(path, headers=owner).json()['version'] == 4
    for bad in ({'rest_id': 'x'}, {'owner_sub': 'user/alice'}, {'ended_at': 10}, {'kind': 'nap'}):
        assert client.post(path + '/rest', headers=gm(token), json=body | bad).status_code == 422
    first = client.post(path + '/rest', headers=gm(token), json=body)
    assert first.status_code == 200, first.text
    assert first.json()['version'] == 5 and first.json()['state']['hp_current'] == hp
    assert client.post(path + '/rest', headers=gm(token), json=body).json() == first.json()
    assert client.post(path + '/rest', headers=gm(token), json=body | {'sleep_seconds': 25000}).status_code == 409
    with Session(store.engine) as session:
        event = session.exec(select(StateEvent).where(StateEvent.operation_id == body['operation_id'])).one()
        assert event.actor_sub == 'user/bob' and event.actor_source == 'human_gm' and event.kind == 'long_rest'
        evidence = session.exec(select(StateEvidence).where(StateEvidence.operation_id == body['operation_id'])).one()
        assert evidence.payload['trusted']['sleep_seconds'] == 21600
    # The service GM may also declare a (later) rest; a membership loss refuses it.
    second = rest_body(5, 'short', hp=hp, started_at=100000, ended_at=103600)
    access.roles.pop(('service/table', CAMPAIGN))
    assert client.post(path + '/rest', headers=gm(token, 'service/table', 'service'), json=second).status_code == 404
    access.roles['service/table', CAMPAIGN] = 'gm'
    done = client.post(path + '/rest', headers=gm(token, 'service/table', 'service'), json=second)
    assert done.status_code == 200, done.text
    with Session(store.engine) as session:
        assert session.exec(select(StateEvent).where(StateEvent.operation_id == second['operation_id'])).one().actor_source == 'agent'
    mcp = tool(client, 'rest', {'ident': path.split('/')[-1], 'kind': 'short', 'expected_version': 6,
        'operation_id': str(uuid4()), 'started_at': 200000, 'ended_at': 203600, 'initial_hp': hp,
        'sleep_seconds': 0, 'light_activity_seconds': 3600}, gm(token))
    assert payload(mcp)['version'] == 7


def test_private_sheet_has_no_gm_to_declare_rest(game_api):
    client, token, store, access, snapshot = game_api
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    client.post(path + '/state', headers=headers(token), json={
        'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
    response = client.post(path + '/rest', headers=headers(token), json=rest_body(2, hp=1))
    assert response.status_code == 403


def test_check_bonus_is_computed_from_pinned_catalogue_for_owner_and_gm_only(api):
    client, token, store, access, snapshot, char, path, owner = attached(api)
    rules = snapshot['data']['mechanics']['rules']
    abilities = char['data']['progression']['abilities']
    mod = lambda name: rules['ability_modifiers'][str(abilities[name])]
    proficiency = rules['proficiency_by_level']['1']

    def ask(check, auth=owner):
        return client.get(path + '/check-bonus', headers=auth, params={'check': check})
    assert ask('ability/dexterity').json()['bonus'] == mod('dexterity')
    assert ask('save/strength').json()['bonus'] == mod('strength') + proficiency  # fighter save
    assert ask('save/dexterity').json()['bonus'] == mod('dexterity')
    assert ask('initiative').json()['bonus'] == mod('dexterity')
    skill = ask('skill/perception').json()
    trained = 'perception' in char['data']['progression']['skill_proficiencies']
    assert skill['bonus'] == mod('wisdom') + (proficiency if trained else 0) and skill['ability'] == 'wisdom'
    assert ask('ability/luck').json()['unavailable'] == 'unknown_check'
    assert ask('../etc').status_code == 422
    assert ask('ability/strength', gm(token)).json()['bonus'] == mod('strength')
    assert ask('ability/strength', headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})).status_code == 403
    mcp = tool(client, 'check_bonus', {'ident': path.split('/')[-1], 'check': 'save/strength'}, owner)
    assert payload(mcp)['bonus'] == mod('strength') + proficiency
    access.roles.pop(('user/alice', CAMPAIGN))
    assert ask('ability/strength').status_code == 404


def test_check_bonus_refuses_feats_with_unmodelled_effects(api):
    client, token, store, access, snapshot, char, path, owner = attached(api)
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        data = deepcopy(row.data)
        data['progression']['feats'].append({'ref': 'feat/resilient', 'choices': {}, 'spells': {}, 'increases': {'strength': 1}})
        row.data = data
        session.add(row)
        session.commit()
    for check in ('save/strength', 'save/dexterity', 'ability/strength'):
        body = client.get(path + '/check-bonus', headers=owner, params={'check': check}).json()
        assert body['bonus'] is None and body['unavailable'] == 'unsupported_feat_effects', check


def test_owner_cannot_rollback_or_change_choices_in_campaign(api):
    client, token, store, access, snapshot, char, path, owner = attached(api)
    request = advance_request(snapshot, char, 2) | {'expected_version': 2}
    assert client.post(path + '/level-up', headers=owner, json=request).status_code == 200
    rollback = {'expected_version': 3, 'operation_id': str(uuid4()), 'target_version': 1}
    assert client.post(path + '/rollback', headers=owner, json=rollback).status_code == 422
    choices = {'expected_version': 3, 'operation_id': str(uuid4()), 'choices': char['data']['creation']['choices']}
    assert client.patch(path + '/choices', headers=owner, json=choices).status_code == 422
    assert client.get(path, headers=owner).json()['version'] == 3


def test_mcp_refuses_rest_and_check_bonus_to_non_authorised_callers(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    ident = path.split('/')[-1]
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    body = {'ident': ident, 'kind': 'short', 'expected_version': 2, 'operation_id': str(uuid4()),
            'started_at': 0, 'ended_at': 3600, 'initial_hp': 1, 'sleep_seconds': 0}
    for who in (owner, carol):
        result = tool(client, 'rest', body, who)
        assert result['isError'] and result['structuredContent']['error']['code'] in ('forbidden', 'not_found')
    third = tool(client, 'check_bonus', {'ident': ident, 'check': 'save/strength'}, carol)
    assert third['isError'] and third['structuredContent']['error']['code'] == 'forbidden'
    assert client.get(path, headers=owner).json()['version'] == 2
