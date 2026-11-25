"""Restoring an archived sheet (task 07 follow-up): owner only, CAS, idempotent, fail closed."""
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from rpg_characters.core.access import CampaignIncompatible, DependencyUnavailable
from rpg_characters.core.character import Character
from rpg_characters.core.history import Revision
from rpg_characters.core.repository import RestoreReceipt
from test_api_characters import api, create, headers  # noqa: F401  (fixture)
from test_campaigns import member
from test_mcp_server import payload, tool
from test_skeleton import identity  # noqa: F401  (fixture)


def mutation(version):
    return {'expected_version': version, 'operation_id': str(uuid4())}


def path_of(char):
    return '/api/v1/characters/' + char['id'].split('/')[-1]


def archive(client, auth, path, version):
    response = client.request('DELETE', path, headers=auth, json=mutation(version))
    assert response.status_code == 200, response.text
    return response.json()['version']


def archived_at(store, char):
    with Session(store.engine) as session:
        return session.get(Character, char['id']).archived_at


def test_owner_restores_private_sheet_and_it_is_usable_again(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path, auth = path_of(char), headers(token)
    version = archive(client, auth, path, 1)
    assert client.get(path, headers=auth).status_code == 404
    body = mutation(version)
    restored = client.post(path + '/restore', headers=auth, json=body)
    assert restored.status_code == 200, restored.text
    sheet = restored.json()
    assert sheet['id'] == char['id'] and sheet['version'] == 3
    assert sheet == client.get(path, headers=auth).json()  # full private sheet, as for the owner
    assert 'data' in sheet and 'derived' in sheet
    assert archived_at(store, char) is None
    # Idempotent replay returns the same receipt, without a new revision.
    assert client.post(path + '/restore', headers=auth, json=body).json() == sheet
    # The sheet is writable again.
    renamed = client.patch(path, headers=auth, json={'name': 'Back', **mutation(3)})
    assert renamed.status_code == 200 and renamed.json()['name'] == 'Back'
    assert client.get('/api/v1/characters', headers=auth).json()['total'] == 1
    history = client.get(path + '/history', headers=auth).json()['items']
    assert [row['kind'] for row in history][:3] == ['creation', 'archive', 'restore']
    assert history[1]['archived'] is True and history[2]['restored'] is True
    assert [row['version'] for row in history] == sorted(row['version'] for row in history)
    with Session(store.engine) as session:
        assert session.exec(select(RestoreReceipt)).one().version == 3


def test_restore_refused_for_everyone_but_the_owner_and_leaks_nothing(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = path_of(char)
    attached = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(1)}).json()
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False
    version = archive(client, auth, path, attached['version'])
    access.roles['user/bob', 'campaign/first'] = 'player'
    access.roles['user/gm', 'campaign/first'] = 'gm'
    access.roles['user/admin', 'campaign/first'] = 'player'
    scopes = ['characters:read', 'characters:write', 'characters:state', 'characters:grant']

    def call(token_value, body=None):
        return client.post(path + '/restore', headers={'Authorization': 'Bearer ' + token_value},
                           json=body or mutation(version))
    bob = token(sub='user/bob', scope=scopes, campaigns={'campaign/first': 'player'})
    gm = token(sub='user/gm', scope=scopes, campaigns={'campaign/first': 'gm'})
    admin = token(sub='user/admin', roles=['admin', 'user'], scope=scopes, campaigns={})
    service = token(sub='service/gm-agents', token_use='service', roles=['service'], scope=scopes,
                    campaigns={'campaign/first': 'gm'})
    unknown = client.post('/api/v1/characters/' + str(uuid4()) + '/restore', headers=auth,
                          json=mutation(1))
    # A stranger sees exactly what an unknown id gives: no existence oracle.
    assert call(bob).status_code == unknown.status_code == 404
    assert call(gm).status_code == 404
    assert call(admin).status_code == 404
    assert call(service).status_code == 403
    assert call(token(scope=['characters:read'], campaigns={'campaign/first': 'player'})).status_code == 403
    assert client.post(path + '/restore', json=mutation(version)).status_code == 401
    assert archived_at(store, char) is not None
    # Nobody but the owner can even read it while archived (GM, player, public).
    for who in (bob, gm, admin, service):
        assert client.get(path, headers={'Authorization': 'Bearer ' + who}).status_code == 404
    access.active = False
    assert call(token(scope=scopes, campaigns={'campaign/first': 'player'})).status_code == 403
    access.active = True
    assert client.post(path + '/restore', headers=auth, json={**mutation(version), 'x': 1}).status_code == 422
    assert client.post(path + '/restore', headers=auth, json={}).status_code == 422
    assert call(token(scope=scopes, campaigns={'campaign/first': 'player'})).status_code == 200


def test_not_archived_stale_and_conflicting_replays_are_409(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path, auth = path_of(char), headers(token)
    assert client.post(path + '/restore', headers=auth, json=mutation(1)).status_code == 409
    assert archived_at(store, char) is None
    version = archive(client, auth, path, 1)
    assert client.post(path + '/restore', headers=auth, json=mutation(version - 1)).status_code == 409
    assert client.post(path + '/restore', headers=auth, json=mutation(version + 1)).status_code == 409
    assert archived_at(store, char) is not None
    body = mutation(version)
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 200
    # Same operation_id, different content (version): conflict, never a silent replay.
    assert client.post(path + '/restore', headers=auth,
                       json={**body, 'expected_version': version + 5}).status_code == 409
    # Restoring again with a new operation: the sheet is no longer archived.
    assert client.post(path + '/restore', headers=auth, json=mutation(version + 1)).status_code == 409
    # An archive operation id cannot be reused as a restore (and vice versa).
    archive_body = mutation(version + 1)
    assert client.request('DELETE', path, headers=auth, json=archive_body).status_code == 200
    assert client.post(path + '/restore', headers=auth,
                       json={**archive_body, 'expected_version': version + 2}).status_code == 409
    assert client.request('DELETE', path, headers=auth, json=archive_body).status_code == 200


def test_archive_restore_archive_cycle_and_history_order(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path, auth = path_of(char), headers(token)
    version = 1
    for _ in range(2):
        version = archive(client, auth, path, version)
        restored = client.post(path + '/restore', headers=auth, json=mutation(version))
        assert restored.status_code == 200, restored.text
        version = restored.json()['version']
    version = archive(client, auth, path, version)
    assert version == 6 and archived_at(store, char) is not None
    with Session(store.engine) as session:
        rows = session.exec(select(Revision).where(Revision.character_id == char['id'])
                            .order_by(Revision.version)).all()
        assert [row.kind for row in rows] == ['creation', 'archive', 'restore', 'archive', 'restore', 'archive']
        assert [row.version for row in rows] == [1, 2, 3, 4, 5, 6]


def test_archived_sheet_is_closed_to_every_other_route(api):
    client, token, store, access, snapshot = api
    char, creation = create(client, token, snapshot)
    path, auth = path_of(char), headers(token)
    version = archive(client, auth, path, 1)
    other = '/api/v1/characters/' + str(uuid4())
    for method, suffix, body in [
            ('PATCH', '', {'name': 'x'}), ('PATCH', '/choices', {'choices': creation['choices']}),
            ('POST', '/level-up', {'change': {}}), ('POST', '/rollback', {'target_version': 1}),
            ('POST', '/state', {'kind': 'initialize'}),
            ('PATCH', '/portrait', {'asset_ref': 'media/x'}),
            ('PATCH', '/campaign', {'campaign_ref': 'campaign/first'}),
            ('POST', '/campaign/detach', {}), ('DELETE', '', {}),
            ('POST', '/inventory/operations', {'kind': 'equip'}),
            ('POST', '/inventory/transfers', {'kind': 'gift', 'recipient_id': 'character/' + str(uuid4()),
                                              'ref': 'equipment/rope', 'quantity': 1,
                                              'recipient_expected_version': 1})]:
        response = client.request(method, path + suffix, headers=auth,
                                  json={**body, **mutation(version)})
        assert response.status_code in (403, 404, 422) and response.status_code != 200, (method, suffix)
        if response.status_code != 422:
            assert response.status_code == 404, (method, suffix, response.status_code)
    for suffix in ('', '/export', '/history', '/inventory', '/abilities', '/check-bonus?check=initiative'):
        assert client.get(path + suffix, headers=auth).status_code == 404, suffix
    assert archived_at(store, char) is not None
    assert client.post(other + '/restore', headers=auth, json=mutation(1)).status_code == 404
    assert client.post(path + '/restore', headers=auth, json=mutation(version)).status_code == 200


def test_archived_listing_is_owner_only_and_never_counted_for_others(api):
    client, token, store, access, snapshot, auth = member(api)
    made = [create(client, token, snapshot) for _ in range(3)]
    mine = [char for char, _ in made]
    access.roles['user/bob', 'campaign/first'] = 'player'
    bob = headers(token, sub='user/bob', campaigns={'campaign/first': 'player'})
    bob_char = client.post('/api/v1/characters', headers=bob, json={
        'name': 'Bob', 'universe_ref': None, 'expected_version': 0, 'operation_id': str(uuid4()),
        'choices': made[0][1]['choices']}).json()
    for char in mine[:2]:
        archive(client, auth, path_of(char), 1)
    archive(client, bob, path_of(bob_char), 1)
    listing = client.get('/api/v1/characters?archived=only', headers=auth).json()
    assert listing['total'] == 2 and {item['id'] for item in listing['items']} == {c['id'] for c in mine[:2]}
    assert all(item['archived'] is True and item['version'] == 2 and item['archived_at']
               for item in listing['items'])
    assert 'data' not in listing['items'][0] and 'state' not in listing['items'][0]
    page = client.get('/api/v1/characters?archived=only&limit=1&offset=1', headers=auth).json()
    assert page['total'] == 2 and len(page['items']) == 1
    # Bob's own tombstone only; Alice's are not in his list nor in any total.
    assert [i['id'] for i in client.get('/api/v1/characters?archived=only', headers=bob).json()['items']] == [bob_char['id']]
    normal = client.get('/api/v1/characters', headers=auth).json()
    assert normal['total'] == 1 and {i['id'] for i in normal['items']}.isdisjoint(
        {c['id'] for c in mine[:2]})
    assert client.get('/api/v1/characters?archived=exclude', headers=auth).json() == normal
    # Admin, GM and services never see someone else's archived sheets.
    scopes = ['characters:read']
    admin = {'Authorization': 'Bearer ' + token(sub='user/admin', roles=['admin', 'user'], scope=scopes)}
    gm = {'Authorization': 'Bearer ' + token(sub='user/gm', scope=scopes, campaigns={'campaign/first': 'gm'})}
    access.roles['user/gm', 'campaign/first'] = 'gm'
    assert client.get('/api/v1/characters?archived=only', headers=admin).json()['total'] == 0
    assert client.get('/api/v1/characters?archived=only', headers=gm).json()['total'] == 0
    service = {'Authorization': 'Bearer ' + token(sub='service/gm-agents', token_use='service', roles=['service'], scope=scopes,
                                                 campaigns={'campaign/first': 'gm'})}
    assert client.get('/api/v1/characters?archived=only', headers=service).status_code == 403
    assert client.get('/api/v1/characters?archived=bogus', headers=auth).status_code == 422
    assert client.get('/api/v1/characters?archived=only',
                      headers={'Authorization': 'Bearer ' + token(scope=[])}).status_code == 403
    access.active = False
    assert client.get('/api/v1/characters?archived=only', headers=auth).status_code == 403
    access.active = True
    # Restoring removes the sheet from the archived list and puts it back in the normal one.
    assert client.post(path_of(mine[0]) + '/restore', headers=auth, json=mutation(2)).status_code == 200
    assert client.get('/api/v1/characters?archived=only', headers=auth).json()['total'] == 1
    assert client.get('/api/v1/characters', headers=auth).json()['total'] == 2


def attached_archived(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = path_of(char)
    attached = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(1)}).json()
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False
    version = archive(client, auth, path, attached['version'])
    return client, token, store, access, auth, char, path, version


def test_campaign_sheet_restores_only_while_membership_and_campaign_hold(api):
    client, token, store, access, auth, char, path, version = attached_archived(api)
    body = mutation(version)
    # Still attached to its campaign after archive (archive does not detach).
    assert client.get('/api/v1/characters?archived=only', headers=auth).json()['items'][0]['campaign_ref'] == 'campaign/first'
    # Owner no longer a Hub member: refused, the sheet stays archived and unreferenced.
    role = access.roles.pop(('user/alice', 'campaign/first'))
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    assert archived_at(store, char) is not None
    # Token claim outdated (membership claim missing): also refused.
    access.roles['user/alice', 'campaign/first'] = role
    stale = headers(token, campaigns={})
    assert client.post(path + '/restore', headers=stale, json=body).status_code == 409
    # Role in the token differs from the Hub's current role.
    access.roles['user/alice', 'campaign/first'] = 'gm'
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    access.roles['user/alice', 'campaign/first'] = role
    # Campaign gone or incompatible according to Hub/Codex: refused.
    original = access.campaign
    access.campaign = lambda *args, **kwargs: (_ for _ in ()).throw(LookupError('gone'))
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    access.campaign = lambda *args, **kwargs: (_ for _ in ()).throw(CampaignIncompatible('other universe'))
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    access.campaign = lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('ambiguous'))
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.campaign = lambda *args, **kwargs: (_ for _ in ()).throw(DependencyUnavailable())
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.campaign = original
    # Engaged in a session, or assigned to a member: refused.
    access.character_engagement = lambda *args: True
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: True
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    access.character_assigned = lambda *args: False
    # Hub unavailable: fail closed.
    access.available = False
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.available = True
    assert archived_at(store, char) is not None
    with Session(store.engine) as session:
        assert session.exec(select(RestoreReceipt)).first() is None
    restored = client.post(path + '/restore', headers=auth, json=body)
    assert restored.status_code == 200, restored.text
    assert restored.json()['campaign_ref'] == 'campaign/first'
    # A replay re-checks Hub too: once the owner is excluded it is refused, not served.
    assert client.post(path + '/restore', headers=auth, json=body).json() == restored.json()
    access.roles.pop(('user/alice', 'campaign/first'))
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409


def test_restored_campaign_sheet_is_visible_to_the_right_roles_again(api):
    client, token, store, access, auth, char, path, version = attached_archived(api)
    access.roles['user/bob', 'campaign/first'] = 'player'
    access.roles['user/gm', 'campaign/first'] = 'gm'
    bob = headers(token, sub='user/bob', campaigns={'campaign/first': 'player'})
    gm = headers(token, sub='user/gm', campaigns={'campaign/first': 'gm'})
    assert client.get(path, headers=bob).status_code == 404
    assert client.get(path, headers=gm).status_code == 404
    assert client.post(path + '/restore', headers=auth, json=mutation(version)).status_code == 200
    assert 'data' in client.get(path, headers=gm).json()
    seen = client.get(path, headers=bob).json()
    assert 'data' not in seen and seen['id'] == char['id']
    assert client.get('/api/v1/characters?campaign_ref=campaign/first', headers=bob).json()['total'] == 1
    assert client.get('/api/v1/characters?archived=only', headers=auth).json()['total'] == 0
    # And archivable again.
    assert client.request('DELETE', path, headers=auth, json=mutation(4)).status_code == 200


def test_mcp_restore_and_archived_listing_equal_rest(api):
    client, token, store, access, snapshot = api
    from rpg_characters.mcp.server import TOOLS
    assert 'restore_character' in TOOLS
    char, _ = create(client, token, snapshot)
    ident, path, auth = char['id'].split('/')[-1], path_of(char), headers(token)
    version = archive(client, auth, path, 1)
    listed = payload(tool(client, 'list_characters', {'archived': 'only'}, auth))
    assert listed == client.get('/api/v1/characters?archived=only', headers=auth).json()
    assert listed['items'][0]['id'] == char['id']
    assert payload(tool(client, 'list_characters', {}, auth))['total'] == 0
    body = mutation(version)
    restored = payload(tool(client, 'restore_character', {'ident': ident, 'body': body}, auth))
    assert restored['version'] == version + 1
    # The REST replay of the same operation returns the identical receipt.
    assert client.post(path + '/restore', headers=auth, json=body).json() == restored
    # Not archived anymore: MCP reports the same conflict as REST.
    again = tool(client, 'restore_character', {'ident': ident, 'body': mutation(version + 1)}, auth)
    assert again['isError'] and again['structuredContent']['error']['code'] == 'character_not_archived'
    # Stranger and non-owner roles: same refusal as REST.
    version = archive(client, auth, path, version + 1)
    bob = headers(token, sub='user/bob')
    denied = tool(client, 'restore_character', {'ident': ident, 'body': mutation(version)}, bob)
    assert denied['isError'] and denied['structuredContent']['error']['code'] == 'not_found'
    assert archived_at(store, char) is not None
    assert tool(client, 'list_characters', {'archived': 'only'}, bob)['structuredContent']['total'] == 0
