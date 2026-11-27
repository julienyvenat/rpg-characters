"""REST detach/archive guards and tombstone behavior for task 07."""
from uuid import uuid4
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select, create_engine
from sqlalchemy import inspect
from sqlalchemy.schema import CreateTable

from rpg_characters.core.character import Character
from rpg_characters.core.history import Revision
from rpg_characters.core.repository import ArchiveReceipt, DetachReceipt, CharacterRepository
from test_campaigns import member
from rpg_characters.api.app import create_app
from test_api_characters import api, create, headers, CurrentAccess, CatalogTransport
from test_creation_complete import valid_choices
from test_skeleton import identity


def mutation(version):
    return {'expected_version': version, 'operation_id': str(uuid4())}


def test_detach_guards_hub_and_clears_campaign_identity(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    attached = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(1)}).json()
    assert attached['version'] == 2
    flags = {'engaged': True, 'assigned': False}
    access.character_engagement = lambda *args: flags['engaged']
    access.character_assigned = lambda *args: flags['assigned']
    body = mutation(2)
    assert client.post(path + '/campaign/detach', headers=auth, json=body).status_code == 409
    flags['engaged'] = False
    flags['assigned'] = True
    assert client.post(path + '/campaign/detach', headers=auth, json=body).status_code == 409
    flags['assigned'] = False
    detached = client.post(path + '/campaign/detach', headers=auth, json=body)
    assert detached.status_code == 200, detached.text
    assert detached.json()['campaign_ref'] is None
    assert detached.json()['universe_ref'] is None
    assert detached.json()['version'] == 3
    assert client.post(path + '/campaign/detach', headers=auth, json=body).json() == detached.json()
    history = client.get(path + '/history', headers=auth).json()['items']
    assert history[-1]['kind'] == 'detach_campaign'
    assert history[-1]['previous_campaign_ref'] == 'campaign/first'
    assert client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/second', **mutation(3)}).status_code == 409
    with Session(store.engine) as session:
        assert session.exec(select(DetachReceipt)).one().version == 3
    access.roles.pop(('user/alice', 'campaign/first'))
    assert client.post(path + '/campaign/detach', headers=auth, json=body).status_code == 404


def test_archive_hides_sheet_but_preserves_history_and_receipt(api):
    client, token, store, access, snapshot = api
    char, creation = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    body = mutation(1)
    response = client.request('DELETE', path, headers=headers(token), json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {'id': char['id'], 'archived': True, 'version': 2}
    assert client.request('DELETE', path, headers=headers(token), json=body).json() == response.json()
    assert client.get(path, headers=headers(token)).status_code == 404
    assert client.get(path + '/export', headers=headers(token)).status_code == 404
    assert client.get(path + '/history', headers=headers(token)).status_code == 404
    assert client.get('/api/v1/characters', headers=headers(token)).json()['total'] == 0
    assert client.post('/api/v1/characters', headers=headers(token), json=creation).status_code == 404
    assert client.patch(path, headers=headers(token), json={'name': 'Return', **mutation(2)}).status_code == 404
    with Session(store.engine) as session:
        assert session.get(Character, char['id']).archived_at is not None
        assert [row.kind for row in session.exec(select(Revision).where(Revision.character_id == char['id']).order_by(Revision.version))] == ['creation', 'archive']
        assert session.exec(select(ArchiveReceipt)).one().version == 2
    access.active = False
    assert client.request('DELETE', path, headers=headers(token), json=body).status_code == 403


def test_archive_campaign_requires_unassigned_and_unengaged(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    attached = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(1)}).json()
    flags = {'engaged': True, 'assigned': False}
    access.character_engagement = lambda *args: flags['engaged']
    access.character_assigned = lambda *args: flags['assigned']
    body = mutation(attached['version'])
    assert client.request('DELETE', path, headers=auth, json=body).status_code == 409
    flags['engaged'] = False
    flags['assigned'] = True
    assert client.request('DELETE', path, headers=auth, json=body).status_code == 409
    flags['assigned'] = False
    assert client.request('DELETE', path, headers=auth, json=body).status_code == 200
    assert client.get(path, headers=auth).status_code == 404


@pytest.fixture
def game_api(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version=game_snapshot['data']['version'])
    access = CurrentAccess()
    with TestClient(create_app(settings, rules_transport=CatalogTransport(game_snapshot),
                               access_gateway=access)) as client:
        yield client, token, client.app.state.characters, access, game_snapshot


@pytest.mark.parametrize('asset', ['codex_item', 'codex_ability', 'marked_item'])
def test_archive_rejects_assets_that_prevent_detached_restore(game_api, asset):
    client, token, store, access, snapshot, owner = member(game_api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    initialized = client.post(path + '/state', headers=headers(token), json={
        'kind': 'initialize', **mutation(1)})
    assert initialized.status_code == 200, initialized.text
    attached = client.patch(path + '/campaign', headers=owner, json={
        'campaign_ref': 'campaign/first', **mutation(2)})
    assert attached.status_code == 200, attached.text
    gm = {'Authorization': 'Bearer ' + token(
        sub='user/gm', scope=['characters:read', 'characters:state', 'characters:grant'],
        campaigns={'campaign/first': 'gm'})}
    access.roles['user/gm', 'campaign/first'] = 'gm'
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False
    if asset == 'codex_ability':
        access.ability = lambda char, ref, catalog, req: {
            'ref': ref, 'source': 'codex', 'max_uses': 2, 'recharge': 'long_rest'}
        grant = client.post(path + '/abilities/operations', headers=gm, json={
            'kind': 'grant_ability', 'ref': 'codex:ability/night-sight',
            'reason': 'Quest', **mutation(3)})
    else:
        access.item = lambda char, ref, catalog, req: {
            'id': 'item/lantern', 'universe_id': 'universe/test',
            'category': 'other', 'rules_ref': None}
        grant = client.post(path + '/inventory/grants', headers=gm, json={
            'kind': 'grant_item', 'ref': 'codex:item/lantern' if asset == 'codex_item' else 'equipment/rope',
            'binding': 'quest' if asset == 'marked_item' else 'free',
            'instance_id': str(uuid4()) if asset == 'marked_item' else None,
            'quantity': 1, 'reason': 'Quest', **mutation(3)})
    assert grant.status_code == 200, grant.text
    attempt = client.request('DELETE', path, headers=owner, json=mutation(4))
    assert attempt.status_code == 409, attempt.text
    assert client.get(path, headers=owner).json()['version'] == 4
    with Session(store.engine) as session:
        assert session.get(Character, char['id']).archived_at is None
        kinds = [row.kind for row in session.exec(select(Revision).where(
            Revision.character_id == char['id']).order_by(Revision.version))]
        assert len(kinds) == 4 and kinds[0] == 'creation' and kinds[2] == 'campaign'
        assert 'archive' not in kinds


def test_created_in_campaign_cannot_move_to_another_campaign_after_detach(api):
    client, token, store, access, snapshot, auth = member(api)
    value = {'name': 'Campaign native', 'campaign_ref': 'campaign/first',
             'expected_version': 0, 'operation_id': str(uuid4()),
             'choices': valid_choices(snapshot)}
    created = client.post('/api/v1/characters', headers=auth, json=value)
    assert created.status_code == 201, created.text
    path = '/api/v1/characters/' + created.json()['id'].split('/')[-1]
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False
    detached = client.post(path + '/campaign/detach', headers=auth, json=mutation(1))
    assert detached.status_code == 200, detached.text
    assert client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/second', **mutation(2)}).status_code == 409
    assert client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(2)}).status_code == 200


def test_existing_sqlite_character_rows_gain_archive_column(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'prearchive.sqlite'))
    ddl = str(CreateTable(Character.__table__).compile(engine)).replace(
        '\tarchived_at DATETIME, \n', '')
    with engine.begin() as connection:
        connection.exec_driver_sql(ddl)
        connection.exec_driver_sql("""INSERT INTO character (
            id, owner_sub, campaign_ref, universe_ref, edition_id, adapter_version,
            mechanics_sha256, name, description, description_public, portrait_asset,
            version, created_at, updated_at, data, derived, state)
            VALUES ('character/old', 'user/alice', NULL, NULL, 'dnd5e-srd-5.2.1',
            '1.2.0', 'old', 'Old', '', '', NULL, 1,
            '2026-10-01 00:00:00', '2026-10-01 00:00:00', '{}', '{}', '{}')""")
    from test_api_characters import CurrentAccess
    CharacterRepository(engine, CurrentAccess())
    CharacterRepository(engine, CurrentAccess())
    assert 'archived_at' in {column['name'] for column in inspect(engine).get_columns('character')}
    with Session(engine) as session:
        old = session.get(Character, 'character/old')
        assert old.name == 'Old' and old.archived_at is None
    engine.dispose()


def test_quest_gift_replays_after_detach_and_donor_archive(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version=game_snapshot['data']['version'])
    access = CurrentAccess()
    campaign = 'campaign/' + str(uuid4())
    for user in ('alice', 'bob'):
        access.roles[('user/' + user, campaign)] = 'player'
    access.roles[('user/gm', campaign)] = 'gm'
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False
    with TestClient(create_app(settings, rules_transport=CatalogTransport(game_snapshot),
                               access_gateway=access)) as client:
        sheets = {}
        for name in ('alice', 'bob'):
            auth = headers(token, sub='user/' + name, campaigns={campaign: 'player'})
            created = client.post('/api/v1/characters', headers=auth, json={
                'name': name, 'campaign_ref': campaign, 'expected_version': 0,
                'operation_id': str(uuid4()), 'choices': valid_choices(game_snapshot)})
            assert created.status_code == 201, created.text
            path = '/api/v1/characters/' + created.json()['id'].split('/')[-1]
            initialized = client.post(path + '/state', headers=auth, json={
                'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
            assert initialized.status_code == 200, initialized.text
            sheets[name] = (created.json()['id'], path, auth)
        alice, a_path, a_auth = sheets['alice']
        bob, b_path, b_auth = sheets['bob']
        gm = {'Authorization': 'Bearer ' + token(sub='user/gm',
            scope=['characters:read', 'characters:state', 'characters:grant'],
            campaigns={campaign: 'gm'})}
        instance = str(uuid4())
        grant = client.post(a_path + '/inventory/grants', headers=gm, json={
            'kind': 'grant_item', 'ref': 'equipment/rope', 'quantity': 1,
            'binding': 'quest', 'instance_id': instance, 'reason': 'Quest',
            'expected_version': 2, 'operation_id': str(uuid4())})
        assert grant.status_code == 200, grant.text
        gift = {'kind': 'gift', 'recipient_id': bob, 'ref': 'equipment/rope',
                'quantity': 1, 'instance_id': instance, 'expected_version': 3,
                'recipient_expected_version': 2, 'operation_id': str(uuid4())}
        assert client.post(a_path + '/inventory/quest-gift-approvals',
                           headers=gm, json=gift).status_code == 200
        moved = client.post(a_path + '/inventory/transfers', headers=a_auth, json=gift)
        assert moved.status_code == 200, moved.text
        detached = client.post(a_path + '/campaign/detach', headers=a_auth,
            json=mutation(4))
        assert detached.status_code == 200, detached.text
        assert client.get(a_path, headers=a_auth).status_code == 200
        archived = client.request('DELETE', a_path, headers=a_auth,
            json=mutation(detached.json()['version']))
        assert archived.status_code == 200, archived.text
        assert client.get(b_path, headers=b_auth).status_code == 200
        assert client.get(b_path + '/inventory', headers=b_auth).status_code == 200


def test_listing_filters_archived_rows_in_sql_before_permission_and_pagination(api):
    """page() must exclude tombstones itself; permission() would hide them too, so
    also assert it is never even consulted for an archived row."""
    client, token, store, access, snapshot = api
    ids = [create(client, token, snapshot)[0]['id'] for _ in range(4)]
    for archived in (ids[0], ids[2]):
        path = '/api/v1/characters/' + archived.split('/')[-1]
        assert client.request('DELETE', path, headers=headers(token), json=mutation(1)).status_code == 200
    kept = sorted(ids[1:2] + ids[3:4])
    seen = []
    original = store.permission
    store.permission = lambda row, principal, request_id: (seen.append(row.id), original(row, principal, request_id))[1]
    try:
        first = client.get('/api/v1/characters?limit=1&offset=0', headers=headers(token)).json()
        second = client.get('/api/v1/characters?limit=1&offset=1', headers=headers(token)).json()
        beyond = client.get('/api/v1/characters?limit=1&offset=2', headers=headers(token)).json()
    finally:
        store.permission = original
    assert first['total'] == second['total'] == beyond['total'] == 2
    assert [first['items'][0]['id'], second['items'][0]['id']] == kept
    assert beyond['items'] == []
    assert not {ids[0], ids[2]} & set(seen)


def test_core_history_ownership_guard_refuses_archived_sheet(api):
    """_owned() is shared by get/list/rollback/level-up/choices; call it directly so
    no route-level check can mask a missing tombstone guard."""
    import pytest
    from rpg_characters.core.history import Rollback
    from rpg_characters.core.progression_history import LevelUp
    from rpg_characters.core.repository import UpdateChoices
    client, token, store, access, snapshot = api
    char, creation = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    assert client.request('DELETE', path, headers=headers(token), json=mutation(1)).status_code == 200
    principal = {'sub': 'user/alice', 'token_use': 'user', 'scope': ['characters:read', 'characters:write'],
                 'campaigns': {}}
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        assert row.archived_at is not None and row.owner_sub == 'user/alice'
    calls = [
        lambda: store.get(principal, char['id']),
        lambda: store.list(principal, char['id']),
        lambda: store.rollback(principal, char['id'], Rollback(target_version=1, **mutation(2)), None),
        lambda: store.level_up(principal, char['id'], LevelUp(change={}, **mutation(2)), None),
        lambda: store.update_choices(principal, char['id'],
            UpdateChoices(choices=creation["choices"], **mutation(2)), None),
    ]
    for call in calls:
        with pytest.raises(LookupError):
            call()


def test_postgres_archive_migration_statement_and_idempotence_without_server():
    """No PostgreSQL server is available here: check the generated SQL against the model
    type and that the migration issues only idempotent statements (IF NOT EXISTS)."""
    from sqlalchemy.dialects import postgresql
    from rpg_characters.core.schema import optional_character_archive, postgres_archive_statement
    dialect = postgresql.dialect()

    class Engine:
        pass
    fake = Engine()
    fake.dialect = dialect
    statement = postgres_archive_statement(fake, Character.__table__)
    assert statement == 'ALTER TABLE character ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP WITH TIME ZONE'
    model_ddl = str(CreateTable(Character.__table__).compile(dialect=dialect))
    assert '\tarchived_at TIMESTAMP WITH TIME ZONE,' in model_ddl

    executed = []

    class Connection:
        def exec_driver_sql(self, sql):
            executed.append(sql)

    class Begin:
        def __enter__(self):
            return Connection()

        def __exit__(self, *args):
            return False
    fake.begin = Begin
    optional_character_archive(fake)
    optional_character_archive(fake)
    assert executed == ["SET LOCAL lock_timeout = '10s'", statement] * 2


def test_postgres_continuation_migration_is_idempotent_sql():
    """Same check as the archive migration, for the nullable R-5 continued_from link."""
    from sqlalchemy.dialects import postgresql
    from rpg_characters.core.schema import optional_character_continuation
    dialect = postgresql.dialect()
    model_ddl = str(CreateTable(Character.__table__).compile(dialect=dialect))
    assert '\tcontinued_from VARCHAR,' in model_ddl

    class Engine:
        pass
    fake = Engine()
    fake.dialect = dialect
    executed = []

    class Connection:
        def exec_driver_sql(self, sql):
            executed.append(sql)

    class Begin:
        def __enter__(self):
            return Connection()

        def __exit__(self, *args):
            return False
    fake.begin = Begin
    optional_character_continuation(fake)
    optional_character_continuation(fake)
    statement = 'ALTER TABLE character ADD COLUMN IF NOT EXISTS continued_from VARCHAR'
    assert executed == ["SET LOCAL lock_timeout = '10s'", statement] * 2
