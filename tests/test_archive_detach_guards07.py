"""Hub engagement wire contract, fail-closed guards, ownership and visibility (task 07)."""
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest

from rpg_characters.core.access import AccessGateway, DependencyUnavailable
from test_api_characters import headers, create
from test_campaigns import member
from test_api_characters import api  # noqa: F401  (fixture)
from test_mcp_server import tool, payload
from test_skeleton import identity  # noqa: F401  (fixture)

CAMPAIGN = 'campaign/' + str(uuid4())
CHARACTER = 'character/' + str(uuid4())


def mutation(version):
    return {'expected_version': version, 'operation_id': str(uuid4())}


@pytest.fixture
def gateway(identity, tmp_path):
    settings, _ = identity
    token = tmp_path / 'hub-token'
    token.write_text('hub-service-credential')
    token.chmod(0o600)
    calls = []
    state = {'engagement': {'engaged': False}, 'members': None, 'status': 200}

    def handler(request):
        calls.append(request)
        assert request.method == 'GET'
        assert request.url.host == 'hub.jdr.yvenat.eu'
        assert request.headers['Authorization'] == 'Bearer hub-service-credential'
        if state['status'] != 200:
            return httpx.Response(state['status'], json={})
        if request.url.path.endswith('/character-engagement'):
            body = state['engagement']
            if isinstance(body, dict):
                body = {'campaign_ref': CAMPAIGN, 'character_ref': 'characters:' + CHARACTER, **body}
            return httpx.Response(200, json=body)
        assert request.url.path.endswith('/members')
        return httpx.Response(200, json=state['members'](request))
    gw = AccessGateway(replace(settings, hub_token_file=token), transport=httpx.MockTransport(handler))
    return gw, calls, state


def test_engagement_uses_exact_hub_contract(gateway):
    gw, calls, state = gateway
    assert gw.character_engagement(CAMPAIGN, CHARACTER, str(uuid4())) is False
    state['engagement'] = {'engaged': True}
    assert gw.character_engagement(CAMPAIGN, CHARACTER, str(uuid4())) is True
    request = calls[0]
    assert request.url.path == '/api/v1/campaigns/' + CAMPAIGN.split('/')[-1] + '/character-engagement'
    assert dict(request.url.params) == {'character_ref': 'characters:' + CHARACTER}


@pytest.mark.parametrize('body', [
    {'engaged': 'false'}, {'engaged': 0}, {'engaged': None},
    {'engaged': False, 'campaign_ref': 'campaign/' + str(uuid4())},
    {'engaged': False, 'character_ref': 'characters:character/' + str(uuid4())},
    [], 'engaged'])
def test_engagement_malformed_answer_fails_closed(gateway, body):
    gw, calls, state = gateway
    state['engagement'] = body
    with pytest.raises(DependencyUnavailable):
        gw.character_engagement(CAMPAIGN, CHARACTER, str(uuid4()))


@pytest.mark.parametrize('status', [401, 403, 404, 500, 503])
def test_engagement_hub_errors_and_missing_token_fail_closed(gateway, status, tmp_path):
    gw, calls, state = gateway
    state['status'] = status
    with pytest.raises(DependencyUnavailable):
        gw.character_engagement(CAMPAIGN, CHARACTER, str(uuid4()))
    state['status'] = 200
    open(gw.hub_token_file, 'w').write('x')
    gw.hub_token_file.chmod(0o644)  # unsafe mode: the token is refused
    with pytest.raises(DependencyUnavailable):
        gw.character_engagement(CAMPAIGN, CHARACTER, str(uuid4()))


def test_engagement_rejects_non_canonical_identifiers_before_any_call(gateway):
    gw, calls, state = gateway
    with pytest.raises(ValueError):
        gw.character_engagement('campaign/not-a-uuid', CHARACTER, str(uuid4()))
    with pytest.raises(ValueError):
        gw.character_engagement(CAMPAIGN, 'character/not-a-uuid', str(uuid4()))
    assert calls == []


def test_assignment_scan_paginates_and_rejects_inconsistent_pages(gateway):
    gw, calls, state = gateway
    ref = 'characters:' + CHARACTER
    roster = [{'user_id': 'user/u%d' % i, 'role': 'player', 'character_ref': None} for i in range(250)]

    def page(request):
        offset, limit = int(request.url.params['offset']), int(request.url.params['limit'])
        return {'items': roster[offset:offset + limit], 'total': len(roster), 'limit': limit, 'offset': offset}
    state['members'] = page
    assert gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4())) is False
    assert len(calls) == 2
    roster[240]['character_ref'] = ref
    assert gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4())) is True
    roster[240]['character_ref'] = 'characters:character/' + str(uuid4())
    assert gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4())) is False
    # total changing between pages, duplicates and short rosters are never trusted
    state['members'] = lambda request: {'items': roster[:200], 'total': 250 if request.url.params['offset'] == '0' else 251}
    with pytest.raises(DependencyUnavailable):
        gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4()))
    state['members'] = lambda request: {'items': [roster[0], roster[0]], 'total': 2}
    with pytest.raises(DependencyUnavailable):
        gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4()))
    state['members'] = lambda request: {'items': [], 'total': 3}
    with pytest.raises(DependencyUnavailable):
        gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4()))


def test_assignment_scan_rejects_member_without_character_ref(gateway):
    gw, _, state = gateway
    state['members'] = lambda request: {'items': [{'user_id': 'user/alice', 'role': 'player'}],
                                        'total': 1, 'limit': 200, 'offset': 0}
    with pytest.raises(DependencyUnavailable):
        gw.character_assigned(CAMPAIGN, CHARACTER, str(uuid4()))


def attach(client, auth, char, path):
    response = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(char['version'])})
    assert response.status_code == 200, response.text
    return response.json()


def free(access):
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: False


def test_hub_unreachable_refuses_detach_and_archive_without_state_change(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    attached = attach(client, auth, char, path)

    def down(*args):
        raise DependencyUnavailable()
    for name in ('character_engagement', 'character_assigned'):
        free(access)
        setattr(access, name, down)
        assert client.post(path + '/campaign/detach', headers=auth, json=mutation(2)).status_code == 503
        assert client.request('DELETE', path, headers=auth, json=mutation(2)).status_code == 503
    free(access)
    current = client.get(path, headers=auth).json()
    assert current['version'] == attached['version'] == 2 and current['campaign_ref'] == 'campaign/first'
    # the same operations succeed as soon as Hub answers
    assert client.post(path + '/campaign/detach', headers=auth, json=mutation(2)).status_code == 200


def test_membership_check_unavailable_refuses_archive_of_private_sheet(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    access.available = False
    assert client.request('DELETE', path, headers=headers(token), json=mutation(1)).status_code == 503
    access.available = True
    assert client.get(path, headers=headers(token)).status_code == 200


def test_only_the_owner_can_detach_or_archive(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    attach(client, auth, char, path)
    free(access)
    access.roles[('user/bob', 'campaign/first')] = 'player'
    access.roles[('user/gm', 'campaign/first')] = 'gm'
    others = {
        'player': headers(token, sub='user/bob', campaigns={'campaign/first': 'player'}),
        'gm': headers(token, sub='user/gm', campaigns={'campaign/first': 'gm'}),
        'service': {'Authorization': 'Bearer ' + token(sub='service/gm-agents', token_use='service',
            roles=['service'], scope=['characters:read', 'characters:write', 'characters:state'],
            campaigns={'campaign/first': 'gm'})},
        'admin': headers(token, sub='user/root', roles=['admin']),
    }
    access.roles[('service/gm-agents', 'campaign/first')] = 'gm'
    for name, other in others.items():
        detach = client.post(path + '/campaign/detach', headers=other, json=mutation(2))
        archive = client.request('DELETE', path, headers=other, json=mutation(2))
        assert detach.status_code in (403, 404), (name, detach.text)
        assert archive.status_code in (403, 404), (name, archive.text)
    assert client.get(path, headers=auth).json()['campaign_ref'] == 'campaign/first'
    assert client.get(path, headers=auth).json()['version'] == 2
    # no credentials at all, or a read-only token, never mutate
    assert client.request('DELETE', path, json=mutation(2)).status_code == 401
    read_only = {'Authorization': 'Bearer ' + token(scope=['characters:read'], campaigns={'campaign/first': 'player'})}
    assert client.request('DELETE', path, headers=read_only, json=mutation(2)).status_code == 403
    assert client.post(path + '/campaign/detach', headers=read_only, json=mutation(2)).status_code == 403


def test_stale_version_and_conflicting_replay_are_409_and_leave_one_receipt(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    attach(client, auth, char, path)
    free(access)
    assert client.post(path + '/campaign/detach', headers=auth, json=mutation(1)).status_code == 409
    assert client.request('DELETE', path, headers=auth, json=mutation(1)).status_code == 409
    body = mutation(2)
    first = client.post(path + '/campaign/detach', headers=auth, json=body)
    assert first.status_code == 200
    # same operation id with another version, or reused by another command: conflict
    assert client.post(path + '/campaign/detach', headers=auth,
                       json={**body, 'expected_version': 3}).status_code == 409
    assert client.request('DELETE', path, headers=auth, json=body).status_code == 409
    # a sheet that is no longer attached cannot be detached again with a new operation
    assert client.post(path + '/campaign/detach', headers=auth, json=mutation(3)).status_code == 409
    # extra or missing fields are rejected
    assert client.post(path + '/campaign/detach', headers=auth,
                       json={**mutation(3), 'owner_sub': 'user/bob'}).status_code == 422
    assert client.request('DELETE', path, headers=auth, json={}).status_code == 422
    assert client.get(path, headers=auth).json()['version'] == 3


def test_detach_then_reattach_and_new_campaign_guard(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    attach(client, auth, char, path)
    free(access)
    assert client.post(path + '/campaign/detach', headers=auth, json=mutation(2)).status_code == 200
    private = client.get(path, headers=auth).json()
    assert private['campaign_ref'] is None and private['universe_ref'] is None
    # a detached sheet is private again: another member no longer sees it
    bob = headers(token, sub='user/bob', campaigns={'campaign/first': 'player'})
    access.roles[('user/bob', 'campaign/first')] = 'player'
    assert client.get(path, headers=bob).status_code == 404
    back = client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(3)})
    assert back.status_code == 200, back.text
    assert back.json()['campaign_ref'] == 'campaign/first' and back.json()['version'] == 4
    kinds = [row['kind'] for row in client.get(path + '/history', headers=auth).json()['items']]
    assert kinds[-3:] == ['campaign', 'detach_campaign', 'campaign']


def test_archived_sheet_is_invisible_to_every_reader_and_listing(api):
    client, token, store, access, snapshot, auth = member(api)
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    path = '/api/v1/characters/' + ident
    attach(client, auth, char, path)
    free(access)
    access.roles[('user/bob', 'campaign/first')] = 'player'
    access.roles[('user/gm', 'campaign/first')] = 'gm'
    bob = headers(token, sub='user/bob', campaigns={'campaign/first': 'player'})
    gm = headers(token, sub='user/gm', campaigns={'campaign/first': 'gm'})
    listing = '/api/v1/characters?campaign_ref=campaign/first'
    # before: the owner and the GM read it in full, a teammate gets the public view
    assert client.get(path, headers=gm).status_code == 200
    assert client.get(path, headers=bob).status_code == 200
    assert client.get(listing, headers=bob).json()['total'] == 1
    assert client.request('DELETE', path, headers=auth, json=mutation(2)).status_code == 200
    for reader in (auth, bob, gm):
        for suffix in ('', '/export', '/history', '/inventory', '/abilities'):
            assert client.get(path + suffix, headers=reader).status_code in (403, 404), suffix
        assert client.get(listing, headers=reader).json() == {
            'items': [], 'total': 0, 'limit': 50, 'offset': 0}
    assert client.get('/api/v1/characters', headers=auth).json()['total'] == 0
    # writes of every kind, including MCP, are refused
    state = {'kind': 'initialize', 'expected_version': 3, 'operation_id': str(uuid4())}
    assert client.post(path + '/state', headers=auth, json=state).status_code == 404
    assert client.patch(path + '/campaign', headers=auth,
        json={'campaign_ref': 'campaign/first', **mutation(3)}).status_code == 404
    assert client.post(path + '/campaign/detach', headers=auth, json=mutation(3)).status_code == 404
    result = tool(client, 'get_character', {'ident': ident}, auth)
    assert result.get('isError') is True
    # a second archive with a new operation is 404, and the row is still there for audit
    assert client.request('DELETE', path, headers=auth, json=mutation(3)).status_code == 404


def test_mcp_detach_and_archive_equal_rest_and_share_receipts(api):
    client, token, store, access, snapshot, auth = member(api)
    free(access)
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    path = '/api/v1/characters/' + ident
    attach(client, auth, char, path)
    body = mutation(2)
    via_mcp = payload(tool(client, 'detach_character_campaign', {'ident': ident, 'body': body}, auth))
    assert via_mcp['campaign_ref'] is None and via_mcp['version'] == 3
    assert client.post(path + '/campaign/detach', headers=auth, json=body).json() == via_mcp
    archive = mutation(3)
    archived = payload(tool(client, 'archive_character', {'ident': ident, 'body': archive}, auth))
    assert archived == {'id': char['id'], 'archived': True, 'version': 4}
    assert client.request('DELETE', path, headers=auth, json=archive).json() == archived
    refused = tool(client, 'archive_character', {'ident': ident, 'body': mutation(4)}, auth)
    assert refused.get('isError') is True


def test_openapi_documents_detach_and_archive(api):
    client, *_ = api
    spec = client.get('/api/openapi.json').json()
    assert 'post' in spec['paths']['/api/v1/characters/{ident}/campaign/detach']
    assert 'delete' in spec['paths']['/api/v1/characters/{ident}']
    assert 'requestBody' in spec['paths']['/api/v1/characters/{ident}']['delete']
