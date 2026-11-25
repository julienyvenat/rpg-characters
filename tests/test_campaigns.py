"""Campaign binding: ownership, strict policy, durable audit and concurrency."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlmodel import Session, create_engine, SQLModel

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from rpg_characters.core.repository import CharacterRepository, CampaignReceipt
from rpg_characters.core.history import Revision
from test_api_characters import api, headers, create, CatalogTransport, CurrentAccess
from test_skeleton import identity
from test_mcp_server import tool, payload


def request(version, campaign='campaign/first'):
    return {'campaign_ref': campaign, 'expected_version': version, 'operation_id': str(uuid4())}


def member(api):
    client, token, store, access, snapshot = api
    for campaign in ('campaign/first', 'campaign/second'):
        access.roles['user/alice', campaign] = 'player'
    auth = headers(token, campaigns={'campaign/first': 'player', 'campaign/second': 'player'})
    return client, token, store, access, snapshot, auth


def test_create_requires_campaign_for_universe_and_derives_canonical_universe(api):
    client, token, store, access, snapshot, auth = member(api)
    char, value = create(client, token, snapshot)
    assert char['campaign_ref'] is None and char['universe_ref'] is None
    forbidden = client.post('/api/v1/characters', headers=auth, json={**value,
        'operation_id': str(uuid4()), 'universe_ref': 'codex:universe/test'})
    assert forbidden.status_code == 422
    campaign = {**value, 'campaign_ref': 'campaign/first', 'operation_id': str(uuid4())}
    response = client.post('/api/v1/characters', headers=auth, json=campaign)
    assert response.status_code == 201, response.text
    assert response.json()['campaign_ref'] == 'campaign/first'
    assert response.json()['universe_ref'] == 'codex:universe/test'
    assert client.post('/api/v1/characters', headers=auth, json=campaign).json() == response.json()
    assert client.post('/api/v1/characters', headers=auth, json={**campaign,
        'operation_id': str(uuid4()), 'universe_ref': 'codex:universe/foreign'}).status_code == 422
    access.roles.clear()
    assert client.post('/api/v1/characters', headers=auth, json=campaign).status_code == 404
    assert client.post('/api/v1/characters', headers=headers(token, roles=['admin']), json=campaign).status_code == 404


def test_attach_atomic_retry_audit_progression_state_and_restart(api, identity):
    client, token, store, access, snapshot, auth = member(api)
    char, value = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    init = client.post(path + '/state', headers=headers(token), json={
        'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
    assert init.status_code == 200, init.text
    current = init.json()
    with Session(store.engine) as session:
        sheet = session.get(Character, char['id'])
        sheet.portrait_asset = 'media:asset/' + str(uuid4())
        session.add(sheet)
        session.commit()
    body = request(2)
    response = client.patch(path + '/campaign', headers=auth, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['version'] == 3 and result['campaign_ref'] == 'campaign/first'
    assert result['universe_ref'] == 'codex:universe/test'
    assert result['portrait_asset'] is None
    for key in ('data', 'derived', 'state', 'adapter_version', 'mechanics_sha256'):
        assert result[key] == current[key]
    assert result['combat']['character_version'] == 3
    assert client.patch(path + '/campaign', headers=auth, json=body).json() == result
    assert payload(tool(client, 'set_character_campaign', {'ident': char['id'].split('/')[-1], 'body': body}, auth)) == result
    for changed in ({**body, 'expected_version': 1}, request(3), request(3, 'campaign/second')):
        assert client.patch(path + '/campaign', headers=auth, json=changed).status_code == 409
    history = client.get(path + '/history', headers=auth).json()['items']
    assert history[-1]['kind'] == 'campaign' and history[-1]['campaign_ref'] == 'campaign/first'
    assert history[-1]['previous_universe_ref'] is None
    # The revision shares the established mechanical payload, preserving state replay.
    damage = client.post(path + '/state', headers=auth, json={
        'kind': 'damage', 'amount': 1, 'expected_version': 3, 'operation_id': str(uuid4())})
    assert damage.status_code == 200, damage.text
    reopened = create_app(identity[0], rules_transport=CatalogTransport(snapshot), access_gateway=access)
    with TestClient(reopened) as again:
        assert again.patch(path + '/campaign', headers=auth, json=body).json() == result
        assert again.get(path, headers=auth).json()['version'] == 4
    access.roles.clear()
    assert client.patch(path + '/campaign', headers=auth, json=body).status_code == 404


def test_binding_owner_strict_schema_dependency_and_concurrency(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1] + '/campaign'
    body = request(1)
    for extra in ('owner_sub', 'universe_ref', 'edition_id', 'combat'):
        assert client.patch(path, headers=auth, json={**body, extra: 'forged'}).status_code == 422
    assert client.patch(path, headers=headers(token, sub='user/bob', campaigns={'campaign/first': 'gm'}), json=body).status_code == 404
    assert client.patch(path, headers={'Authorization': 'Bearer ' + token(scope=['characters:read'])}, json=body).status_code == 403
    access.available = False
    assert client.patch(path, headers=auth, json=body).status_code == 503
    assert client.get(path.removesuffix('/campaign'), headers=headers(token)).json()['version'] == 1
    access.available = True
    def attach(_):
        return client.patch(path, headers=auth, json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(attach, range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    with Session(store.engine) as session:
        from sqlmodel import select
        assert len(session.exec(select(CampaignReceipt)).all()) == 1
        assert len(session.exec(select(Revision)).all()) == 2


def test_existing_database_nullable_universe_migration_preserves_rows(tmp_path, progression_snapshot):
    engine = create_engine('sqlite:///' + str(tmp_path / 'old.sqlite'))
    with engine.begin() as connection:
        # Historical schema has a non-null universe; no database file is read.
        from sqlalchemy.schema import CreateTable
        ddl = str(CreateTable(Character.__table__).compile(engine)).replace('universe_ref VARCHAR,', 'universe_ref VARCHAR NOT NULL,')
        connection.exec_driver_sql(ddl)
        connection.exec_driver_sql('CREATE INDEX custom_character_name ON character (name)')
    old = Character(id='character/legacy', owner_sub='user/alice', universe_ref='codex:universe/legacy',
                    name='Preserved legacy', data={}, derived={}, state={})
    with Session(engine) as session:
        session.add(old)
        session.commit()
    SQLModel.metadata.create_all(engine, tables=[Revision.__table__])
    with Session(engine) as session:
        session.add(Revision(id='character-event/legacy', character_id='character/legacy', version=1,
            actor_sub='user/alice', operation_id=str(uuid4()), kind='creation', request_sha256='0'*64,
            snapshot={}, snapshot_sha256='0'*64))
        session.commit()
    store = CharacterRepository(engine, CurrentAccess())
    with Session(engine) as session:
        restored = session.get(Character, 'character/legacy')
        assert restored.name == 'Preserved legacy' and restored.universe_ref == 'codex:universe/legacy'
        assert session.get(Revision, 'character-event/legacy') is not None
        session.add(Character(id='character/draft', owner_sub='user/alice', name='No universe',
                              data={}, derived={}, state={}, universe_ref=None))
        session.commit()
    assert next(column for column in inspect(engine).get_columns('character') if column['name'] == 'universe_ref')['nullable']
    assert 'custom_character_name' in {index['name'] for index in inspect(engine).get_indexes('character')}
    # A repeated startup is idempotent.
    CharacterRepository(engine, CurrentAccess())
    engine.dispose()


def test_campaign_gateway_uses_service_audiences_and_exact_context(identity, tmp_path):
    import httpx
    import pytest
    from dataclasses import replace
    from rpg_characters.core.access import AccessGateway, DependencyUnavailable
    settings, _ = identity
    hub_file, codex_file = tmp_path / 'hub.private', tmp_path / 'codex.private'
    for file, value in ((hub_file, 'characters-only-hub'), (codex_file, 'characters-only-codex')):
        file.write_text(value)
        file.chmod(0o600)
    seen = []
    denied = False
    def wire(request):
        seen.append((request.url.host, request.url.path))
        if request.url.host == 'hub.jdr.yvenat.eu':
            assert request.headers['Authorization'] == 'Bearer characters-only-hub'
            if request.url.path.endswith('/identity/check'):
                assert request.url.params['subject'] == 'user/alice'
                assert request.url.params['campaign_ref'] == 'campaign/first'
                return httpx.Response(200, json={'subject': 'user/alice', 'campaign_ref': 'campaign/first',
                                                'active': True, 'role': 'player'})
            assert request.url.path == '/api/v1/campaigns/first'
            return httpx.Response(200, json={'id': 'campaign/first', 'universe_ref': 'codex:universe/test',
                                            'edition_id': 'dnd5e-srd-5.2.1'})
        assert request.url.host == 'codex.jdr.yvenat.eu'
        assert request.headers['Authorization'] == 'Bearer characters-only-codex'
        assert request.url.path == '/api/v1/universes/test'
        assert request.url.params['campaign_ref'] == 'campaign/first'
        return httpx.Response(404 if denied else 200, json={'id': 'universe/test', 'edition_id': 'dnd5e-srd-5.2.1'})
    gateway = AccessGateway(replace(settings, hub_token_file=hub_file, codex_token_file=codex_file),
                            transport=httpx.MockTransport(wire))
    actor = {'sub': 'user/alice', 'token_use': 'user', 'campaigns': {'campaign/first': 'player'}}
    assert gateway.campaign(actor, 'campaign/first', 'dnd5e-srd-5.2.1', str(uuid4())) == 'codex:universe/test'
    assert len(seen) == 3
    with pytest.raises(ValueError):
        gateway.campaign(actor, 'campaign/first', 'dnd5e-srd-5.2.1', str(uuid4()), universe_ref='codex:universe/foreign')
    with pytest.raises(ValueError):
        gateway.campaign(actor, 'campaign/first', 'other-edition', str(uuid4()))
    denied = True
    with pytest.raises(DependencyUnavailable):
        gateway.campaign(actor, 'campaign/first', 'dnd5e-srd-5.2.1', str(uuid4()))


def test_progressed_draft_attaches_without_reset_and_initializes_state(api):
    from test_progression_history import advance_request
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    advanced = client.post(path + '/level-up', headers=headers(token), json=advance_request(snapshot, char, 2))
    assert advanced.status_code == 200, advanced.text
    attached = client.patch(path + '/campaign', headers=auth, json=request(2))
    assert attached.status_code == 200, attached.text
    for key in ('data', 'derived', 'state', 'adapter_version', 'mechanics_sha256'):
        assert attached.json()[key] == advanced.json()[key]
    initialized = client.post(path + '/state', headers=auth, json={
        'kind': 'initialize', 'expected_version': 3, 'operation_id': str(uuid4())})
    assert initialized.status_code == 200, initialized.text
    assert initialized.json()['derived']['total_level'] == 2


def test_legacy_universe_must_match_target_campaign(api):
    from test_creation_complete import valid_choices
    client, token, store, access, snapshot, auth = member(api)
    actor = {'sub': 'user/alice', 'token_use': 'user', 'scope': ['characters:write']}
    # This lower-level constructor represents pre-policy persisted sheets;
    # new HTTP creation cannot produce this outside-campaign universe state.
    for universe, expected in (('codex:universe/test', 200), ('codex:universe/foreign', 422)):
        ident = store.create(actor, valid_choices(snapshot), snapshot, name='Legacy origin', universe_ref=universe)
        path = '/api/v1/characters/' + ident.split('/')[-1]
        response = client.patch(path + '/campaign', headers=auth, json=request(1))
        assert response.status_code == expected, response.text
        current = client.get(path, headers=auth).json()
        assert current['universe_ref'] == universe
        assert current['version'] == (2 if expected == 200 else 1)


def test_target_dependency_lost_during_replay_cannot_attach(api, monkeypatch):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    original = store._replay
    def replay_then_dependency_lost(*args, **kwargs):
        result = original(*args, **kwargs)
        access.available = False
        return result
    monkeypatch.setattr(store, '_replay', replay_then_dependency_lost)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    response = client.patch(path + '/campaign', headers=auth, json=request(1))
    assert response.status_code == 503
    access.available = True
    current = client.get(path, headers=headers(token)).json()
    assert current['campaign_ref'] is None and current['version'] == 1


def test_target_exclusion_during_creation_calculation_prevents_insert(api, monkeypatch):
    client, token, store, access, snapshot, auth = member(api)
    _, value = create(client, token, snapshot)
    original = store._adapter
    def adapter_with_exclusion(*args, **kwargs):
        adapter = original(*args, **kwargs)
        compute = adapter.create
        def compute_then_exclude(choices):
            result = compute(choices)
            access.roles.pop(('user/alice', 'campaign/first'), None)
            return result
        adapter.create = compute_then_exclude
        return adapter
    monkeypatch.setattr(store, '_adapter', adapter_with_exclusion)
    response = client.post('/api/v1/characters', headers=auth, json={
        **value, 'campaign_ref': 'campaign/first', 'operation_id': str(uuid4())})
    assert response.status_code == 404
    assert client.get('/api/v1/characters', headers=headers(token)).json()['total'] == 1
