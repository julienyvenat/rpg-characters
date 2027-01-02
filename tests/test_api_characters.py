"""Signed JWTs, fresh hub decisions, pinned rules and HTTP/core concordance."""
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from rpg_characters.api.app import create_app
from rpg_characters.core.access import AccessGateway, CampaignIncompatible, DependencyUnavailable
from rpg_characters.core.character import Character
from rpg_characters.core.history import Revision
from test_creation_complete import valid_choices
from test_progression_history import advance_request
from test_skeleton import identity


class CatalogTransport:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        assert version == self.snapshot['data']['version']
        result = deepcopy(self.snapshot)
        result['lang'] = lang
        return result


class CurrentAccess:
    def __init__(self):
        self.active = True
        self.roles = {}
        self.calls = []
        self.available = True

    def check(self, principal, campaign, request_id):
        self.calls.append((principal['sub'], campaign))
        if not self.available:
            raise DependencyUnavailable()
        return self.roles.get((principal['sub'], campaign)) if campaign else 'active' if self.active else None

    def campaign(self, principal, campaign_ref, edition, request_id, *, universe_ref=None):
        claimed = principal.get('campaigns', {}).get(campaign_ref)
        if claimed not in ('gm', 'player') or self.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        if edition != 'dnd5e-srd-5.2.1' or universe_ref not in (None, 'codex:universe/test'):
            raise ValueError('Incompatible campaign')
        return 'codex:universe/test'

    def campaign_choices(self, principal, request_id):
        return [{'ref':ref,'name':'Campagne de test','universe_ref':'codex:universe/test'}
                for ref, role in principal.get('campaigns',{}).items() if self.check(principal,ref,request_id)==role]

    def campaign_progression(self, campaign_ref, request_id):
        if not self.available:
            raise DependencyUnavailable()
        return {'mode': 'xp', 'absents_included': True, 'hit_points': 'average', 'gm_type': 'human'}

    def universe(self, ref, edition, request_id, *, campaign_ref=None):
        if not self.available:
            raise DependencyUnavailable()
        assert ref == 'codex:universe/test'

    theme_value = None  # direction artistique, lot 6 : la charte par défaut

    def theme(self, universe_ref, campaign_ref, request_id):
        self.calls.append(('theme', universe_ref, campaign_ref))
        return self.theme_value


@pytest.fixture
def api(identity, progression_snapshot):
    settings, token = identity
    access = CurrentAccess()
    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot), access_gateway=access)
    with TestClient(app) as client:
        yield client, token, app.state.characters, access, progression_snapshot


def headers(token, **changes):
    return {'Authorization': 'Bearer ' + token(scope=['characters:read', 'characters:write', 'characters:state'], **changes)}


def create(client, token, snapshot, **changes):
    value = {'name': 'Private hero', 'universe_ref': None,
             'expected_version': 0, 'operation_id': str(uuid4()), 'choices': valid_choices(snapshot)}
    value.update(changes)
    response = client.post('/api/v1/characters', headers=headers(token), json=value)
    assert response.status_code == 201, response.text
    return response.json(), value


def test_create_choice_version_and_receipt_then_revocation(api):
    client, token, store, access, snapshot = api
    char, value = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    assert client.post('/api/v1/characters', headers=headers(token), json=value).json() == char
    changed = {**value, 'name': 'Changed'}
    assert client.post('/api/v1/characters', headers=headers(token), json=changed).status_code == 409
    assert client.get(path, headers=headers(token)).json()['owner_sub'] == 'user/alice'
    change = {'expected_version': 1, 'operation_id': str(uuid4()), 'choices': value['choices']}
    revised = client.patch(path + '/choices', headers=headers(token), json=change)
    assert revised.status_code == 200, revised.text
    assert revised.json()['version'] == 2
    assert client.patch(path + '/choices', headers=headers(token), json=change).json() == revised.json()
    stale = {**change, 'operation_id': str(uuid4())}
    assert client.patch(path + '/choices', headers=headers(token), json=stale).status_code == 409
    access.active = False
    assert client.post('/api/v1/characters', headers=headers(token), json=value).status_code == 403
    assert client.patch(path + '/choices', headers=headers(token), json=change).status_code == 403
    access.available = False
    assert client.patch(path + '/choices', headers=headers(token), json=change).status_code == 503
    with Session(store.engine) as session:
        assert len(session.exec(select(Revision)).all()) == 2


def test_progression_state_inventory_history_export(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    request = advance_request(snapshot, char, 2)
    response = client.post(path + '/level-up', headers=headers(token), json=request)
    assert response.status_code == 200, response.text
    assert response.json()['derived']['total_level'] == 2
    initialize = {'kind': 'initialize', 'operation_id': str(uuid4()), 'expected_version': 2}
    response = client.post(path + '/state', headers=headers(token), json=initialize)
    assert response.status_code == 200, response.text
    health = response.json()['state']['hp_current']
    damage = {'kind': 'damage', 'amount': 2, 'operation_id': str(uuid4()), 'expected_version': 3}
    response = client.post(path + '/state', headers=headers(token), json=damage)
    assert response.status_code == 200, response.text
    assert response.json()['state']['hp_current'] == health - 2
    assert client.post(path + '/state', headers=headers(token), json=damage).json() == response.json()
    history = client.get(path + '/history?limit=1&offset=1', headers=headers(token)).json()
    assert history['total'] == 4 and history['items'][0]['version'] == 2
    inventory = client.get(path + '/inventory?limit=1', headers=headers(token)).json()
    assert inventory['total'] == len(response.json()['state']['inventory'])
    assert inventory['items'] == response.json()['state']['inventory'][:1]
    exported = client.get(path + '/export', headers=headers(token)).json()
    assert exported['character']['state']['hp_current'] == health - 2
    assert exported['character']['data']['creation']['provenance']['license'] == 'CC BY 4.0'
    assert client.post(path + '/state', headers=headers(token), json={**damage, 'amount': True}).status_code == 422
    assert client.post(path + '/state', headers=headers(token), json={**damage, 'owner_sub': 'user/bob'}).status_code == 422


def test_projection_permissions_filter_before_count_and_campaign_exclusion(api):
    client, token, store, access, snapshot = api
    alice, _ = create(client, token, snapshot)
    other, _ = create(client, token, snapshot, operation_id=str(uuid4()))
    campaign = 'campaign/' + str(uuid4())
    with Session(store.engine) as session:
        row = session.get(Character, other['id'])
        row.owner_sub = 'user/bob'
        row.description = 'SECRET'
        row.description_public = 'Public description'
        row.campaign_ref = campaign
        session.add(row)
        session.commit()
    access.roles[('user/alice', campaign)] = 'player'
    h = headers(token, campaigns={campaign: 'player'})
    page = client.get('/api/v1/characters?limit=1&offset=1', headers=h).json()
    assert page['total'] == 2 and len(page['items']) == 1
    path = '/api/v1/characters/' + other['id'].split('/')[-1]
    view = client.get(path, headers=h).json()
    assert set(view) == {'id', 'name', 'description_public', 'level', 'class_ref', 'species_ref', 'sheet_mode'}
    assert 'SECRET' not in str(view)
    for suffix in ('history', 'inventory', 'export'):
        assert client.get(path + '/' + suffix, headers=h).status_code == 403
    assert client.get(path, headers=headers(token, roles=['admin'])).status_code == 404
    access.roles.clear()
    assert client.get(path, headers=h).status_code == 404
    assert client.get('/api/v1/characters', headers=h).json()['total'] == 1
    access.roles[('service/table', campaign)] = 'gm'
    machine = headers(token, sub='service/table', token_use='service', roles=['service'], campaigns={campaign: 'gm'})
    assert client.get(path, headers=machine).json()['owner_sub'] == 'user/bob'
    assert client.get('/api/v1/characters', headers=machine).json()['total'] == 1
    assert client.get('/api/v1/characters/' + alice['id'].split('/')[-1], headers=machine).status_code == 404
    assert client.post('/api/v1/characters', headers=machine, json={'unexpected': 'private'}).status_code == 422


def test_validation_auth_body_limits_and_system_schema(api):
    client, token, store, access, snapshot = api
    assert client.get('/api/v1/characters').status_code == 401
    assert client.get('/api/v1/characters', headers={'Authorization': 'Bearer ' + token(scope=[])}).status_code == 403
    assert client.get('/api/v1/characters?limit=201', headers=headers(token)).status_code == 422
    assert client.get('/api/v1/systems', headers=headers(token)).json()['total'] == 1
    schema = client.get('/api/v1/systems/dnd5e-srd-5.2.1/schema', headers=headers(token)).json()
    assert schema['schema']['additionalProperties'] is False
    assert client.get('/api/v1/systems/unknown/schema', headers=headers(token)).status_code == 404
    char, value = create(client, token, snapshot)
    assert client.post('/api/v1/characters', headers=headers(token), json={**value, 'owner_sub': 'user/bob'}).status_code == 422
    oversized = client.post('/api/v1/characters', headers=headers(token), content=b'x' * (256 * 1024 + 1))
    assert oversized.status_code == 413 and oversized.headers['Cache-Control'] == 'no-store'
    failure = client.get('/api/v1/characters/invalid?lang=fr', headers=headers(token))
    assert failure.json()['error']['message'] == 'Échec de la requête'
    assert failure.json()['request_id'] == failure.headers['X-Request-ID']


def test_real_hub_wire_contract_fixed_token_no_forwarding_and_no_cache(identity, tmp_path):
    settings, token = identity
    service_token = tmp_path / 'membership-token'
    service_token.write_text('private-hub-credential')
    service_token.chmod(0o600)
    requests = []
    active = True

    def handler(request):
        requests.append(request)
        assert request.url.host == 'hub.jdr.yvenat.eu'
        assert request.url.path == '/api/v1/identity/check'
        assert request.headers['Authorization'] == 'Bearer private-hub-credential'
        return httpx.Response(200, json={'subject': request.url.params['subject'],
                     'campaign_ref': request.url.params['campaign_ref'], 'active': active, 'role': None})
    gateway = AccessGateway(replace(settings, hub_token_file=service_token), transport=httpx.MockTransport(handler))
    principal = {'sub': 'user/alice'}
    assert gateway.check(principal, None, str(uuid4())) == 'active'
    active = False
    assert gateway.check(principal, None, str(uuid4())) is None
    assert len(requests) == 2 and requests[0].url.params['campaign_ref'] == ''
    service_token.chmod(0o644)
    with pytest.raises(DependencyUnavailable):
        gateway.check(principal, None, str(uuid4()))
    assert len(requests) == 2


def test_unconfigured_dependencies_fail_closed(identity, progression_snapshot):
    settings, token = identity
    with TestClient(create_app(settings, rules_transport=CatalogTransport(progression_snapshot))) as client:
        value = {'name': 'Hero', 'universe_ref': None, 'expected_version': 0,
                 'operation_id': str(uuid4()), 'choices': valid_choices(progression_snapshot)}
        assert client.post('/api/v1/characters', headers=headers(token), json=value).status_code == 503


def test_cookie_mutations_require_origin_csrf_and_rolls_are_idempotent(api):
    from time import time
    from rpg_characters.core.sso import digest, csrf
    client, token, store, access, snapshot = api
    sso = client.app.state.sso
    cookie = 'opaque-browser-cookie'
    with sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie),
                   token(scope=['characters:read', 'characters:write', 'characters:state']), time() + 300))
    client.cookies.set(sso.settings.cookie, cookie)
    path = '/api/v1/systems/dnd5e-srd-5.2.1/ability-rolls'
    value = {'expected_version': 0, 'operation_id': str(uuid4())}
    assert client.post(path, json=value).status_code == 403
    assert client.post(path, json=value, headers={'Origin': sso.settings.ui_origin}).status_code == 403
    good = {'Origin': sso.settings.ui_origin, 'X-CSRF-Token': csrf(cookie)}
    assert client.post(path, json=value, headers={**good, 'Origin': 'https://evil.test'}).status_code == 403
    response = client.post(path, json=value, headers=good)
    assert response.status_code == 200, response.text
    assert len(response.json()['scores']) == 6
    assert client.post(path, json=value, headers=good).json() == response.json()
    access.active = False
    assert client.post(path, json=value, headers=good).status_code == 403
    deep = '[' * 100 + '0' + ']' * 100
    assert client.post('/api/v1/characters', content=deep, headers={**headers(token), 'Content-Type': 'application/json'}).status_code == 422


def test_simultaneous_creation_and_roll_receipts_return_one_result(api):
    from concurrent.futures import ThreadPoolExecutor
    client, token, store, access, snapshot = api
    value = {'name': 'Concurrent', 'universe_ref': None, 'expected_version': 0,
             'operation_id': str(uuid4()), 'choices': valid_choices(snapshot)}
    def create_once(_):
        return client.post('/api/v1/characters', headers=headers(token), json=value)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(create_once, range(2)))
    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json() == responses[1].json()
    roll = {'expected_version': 0, 'operation_id': str(uuid4())}
    def roll_once(_):
        return client.post('/api/v1/systems/dnd5e-srd-5.2.1/ability-rolls', headers=headers(token), json=roll)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(roll_once, range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    with Session(store.engine) as session:
        assert len(session.exec(select(Character)).all()) == 1
        assert len(session.exec(select(Revision)).all()) == 1


def test_choice_receipt_replays_after_state_initialization_with_fresh_permissions(api):
    client, token, store, access, snapshot = api
    char, value = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'choices': value['choices']}
    first = client.patch(path + '/choices', headers=headers(token), json=request)
    assert first.status_code == 200
    initialized = client.post(path + '/state', headers=headers(token), json={
        'kind': 'initialize', 'operation_id': str(uuid4()), 'expected_version': 2})
    assert initialized.status_code == 200
    replay = client.patch(path + '/choices', headers=headers(token), json=request)
    assert replay.status_code == 200 and replay.json() == first.json()
    current = client.get(path, headers=headers(token)).json()
    assert current['version'] == 3 and current['state'] == initialized.json()['state']
    assert client.patch(path + '/choices', headers=headers(token), json={
        **request, 'expected_version': 3, 'operation_id': str(uuid4())}).status_code == 422
    conflict = deepcopy(request)
    conflict['choices']['base_abilities']['strength'] += 1
    assert client.patch(path + '/choices', headers=headers(token), json=conflict).status_code == 409
    access.active = False
    assert client.patch(path + '/choices', headers=headers(token), json=request).status_code == 403


@pytest.mark.parametrize('media_type', [None, 'application/problem+json', 'application/vnd.rpg+json',
                                      'APPLICATION/JSON', 'application/json; charset=utf-8'])
def test_json_depth_limit_precedes_dependency_calls_for_every_media_type(api, media_type):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1] + '/state'
    raw = '{"kind":"initialize","expected_version":1,"operation_id":"' + str(uuid4()) + '\",\"unexpected\":' + '[' * 100 + '0' + ']' * 100 + '}'
    access.calls.clear()
    request_headers = headers(token)
    if media_type is not None:
        request_headers['Content-Type'] = media_type
    response = client.post(path, content=raw, headers=request_headers)
    assert response.status_code == 422
    assert access.calls == []
    assert response.headers['X-Request-ID'] == response.json()['request_id']


def test_choice_receipt_replays_after_level_up_without_undoing_progression(api):
    client, token, store, access, snapshot = api
    char, value = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'choices': value['choices']}
    first = client.patch(path + '/choices', headers=headers(token), json=request)
    assert first.status_code == 200
    advanced = client.post(path + '/level-up', headers=headers(token),
                           json=advance_request(snapshot, first.json(), 2))
    assert advanced.status_code == 200
    replay = client.patch(path + '/choices', headers=headers(token), json=request)
    assert replay.status_code == 200 and replay.json() == first.json()
    current = client.get(path, headers=headers(token)).json()
    assert current['version'] == 3 and current['derived']['total_level'] == 2


@pytest.mark.parametrize('enveloped', [False, True])
def test_codex_universe_wire_contract_and_destination_credential(identity, tmp_path, enveloped):
    settings, _ = identity
    token_file = tmp_path / 'codex-token'
    token_file.write_text('codex-only-credential')
    token_file.chmod(0o600)
    values = [{'id': 'universe/test', 'edition_id': 'dnd5e-srd-5.2.1'},
              {'id': 'universe/foreign', 'edition_id': 'dnd5e-srd-5.2.1'},
              {'id': 'universe/test', 'edition_id': 'foreign-edition'}]
    def handler(request):
        assert request.url.host == 'codex.jdr.yvenat.eu'
        assert request.url.path == '/api/v1/universes/test'
        assert request.headers['Authorization'] == 'Bearer codex-only-credential'
        assert request.headers['X-Request-ID']
        value = values.pop(0)
        return httpx.Response(200, json={'data': value} if enveloped else value)
    gateway = AccessGateway(replace(settings, codex_token_file=token_file), transport=httpx.MockTransport(handler))
    gateway.universe('codex:universe/test', 'dnd5e-srd-5.2.1', str(uuid4()))
    # Another id is an ambiguous answer (503); a well-formed other edition is an incompatibility.
    with pytest.raises(DependencyUnavailable):
        gateway.universe('codex:universe/test', 'dnd5e-srd-5.2.1', str(uuid4()))
    with pytest.raises(CampaignIncompatible):
        gateway.universe('codex:universe/test', 'dnd5e-srd-5.2.1', str(uuid4()))
