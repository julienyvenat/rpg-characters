"""Restore of an archived campaign sheet whose campaign is unusable (task 07 dead end).

Without an explicit owner opt-in (detach_if_campaign_invalid) nothing changes (409). With it,
and only on an explicit Hub/Codex proof, the sheet comes back detached in one transaction."""
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from sqlmodel import Session, select

from rpg_characters.core.access import AccessGateway, CampaignIncompatible, DependencyNotFound, DependencyUnavailable
from rpg_characters.core.character import Character
from rpg_characters.core.history import Revision
from rpg_characters.core.repository import RestoreReceipt
from test_api_characters import api, create, headers  # noqa: F401  (fixture)
from test_campaigns import member
from test_mcp_server import payload, tool
from test_restore07 import archive, archived_at, attached_archived, mutation, path_of
from test_skeleton import identity  # noqa: F401  (fixture)

OPT = {'detach_if_campaign_invalid': True}


def raiser(error):
    def call(*args, **kwargs):
        raise error
    return call


def invalidate(access, kind):
    """Make Hub/Codex answer, explicitly, that the campaign cannot take the sheet back."""
    if kind == 'excluded':
        access.roles.pop(('user/alice', 'campaign/first'))
    elif kind == 'absent':
        # Hub: owner not a member, and every campaign resource is a 404.
        access.roles.pop(('user/alice', 'campaign/first'))
        access.character_engagement = raiser(DependencyNotFound())
        access.character_assigned = raiser(DependencyNotFound())
    elif kind == 'incompatible':
        access.campaign = raiser(CampaignIncompatible('Incompatible campaign universe'))
    else:
        raise AssertionError(kind)


def snapshot_of(store, char):
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        revisions = session.exec(select(Revision).where(Revision.character_id == char['id'])).all()
        receipts = session.exec(select(RestoreReceipt)).all()
        return (row.version, row.archived_at, row.campaign_ref, row.universe_ref,
                row.portrait_asset, len(revisions), len(receipts))


def prepared(api, portrait=True):
    client, token, store, access, auth, char, path, version = attached_archived(api)
    if portrait:
        with Session(store.engine) as session:
            row = session.get(Character, char['id'])
            row.portrait_asset = 'media:asset/' + str(uuid4())
            session.add(row)
            session.commit()
    return client, token, store, access, auth, char, path, version


@pytest.mark.parametrize('kind', ['excluded', 'absent', 'incompatible'])
def test_invalid_campaign_needs_opt_in_then_detaches_in_one_transaction(api, kind):
    client, token, store, access, auth, char, path, version = prepared(api)
    invalidate(access, kind)
    before = snapshot_of(store, char)
    assert before[2:5][0] == 'campaign/first' and before[4] is not None
    body = mutation(version)
    # No opt-in (default, or explicit false): the dead end is still a refusal, nothing written.
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    assert client.post(path + '/restore', headers=auth, json={**body, 'detach_if_campaign_invalid': False}).status_code == 409
    assert snapshot_of(store, char) == before
    restored = client.post(path + '/restore', headers=auth, json={**body, **OPT})
    assert restored.status_code == 200, restored.text
    sheet = restored.json()
    assert sheet['campaign_ref'] is None and sheet['universe_ref'] is None
    assert sheet['portrait_asset'] is None and sheet['version'] == version + 1
    assert sheet['detached'] is True and sheet['previous_campaign_ref'] == 'campaign/first'
    assert sheet['previous_universe_ref'] == 'codex:universe/test'
    assert sheet['detach_reason'] == {'excluded': 'owner_not_member', 'absent': 'campaign_absent',
                                      'incompatible': 'campaign_incompatible'}[kind]
    after = snapshot_of(store, char)
    assert after[0] == version + 1 and after[1] is None and after[2:5] == (None, None, None)
    assert after[5] == before[5] + 1 and after[6] == 1  # exactly one revision and one receipt
    history = client.get(path + '/history', headers=auth).json()['items']
    assert [row['kind'] for row in history] == ['creation', 'campaign', 'archive', 'restore']
    last = history[-1]
    assert last['restored'] is True and last['detached'] is True and last['version'] == version + 1
    assert last['previous_campaign_ref'] == 'campaign/first' and last['campaign_ref'] is None
    with Session(store.engine) as session:
        receipt = session.exec(select(RestoreReceipt)).one()
        assert receipt.campaign_ref == 'campaign/first' and receipt.result == sheet
        assert receipt.request_sha256 == store._digest({'kind': 'restore', **body, **OPT})
        assert receipt.result_sha256 == store._digest(sheet)
    # The sheet is a normal private sheet now.
    assert client.get(path, headers=auth).json()['campaign_ref'] is None
    renamed = client.patch(path, headers=auth, json={'name': 'Free', **mutation(version + 1)})
    assert renamed.status_code == 200 and renamed.json()['name'] == 'Free'


def test_replay_is_idempotent_and_does_not_need_the_campaign_again(api):
    client, token, store, access, auth, char, path, version = prepared(api)
    invalidate(access, 'excluded')
    body = {**mutation(version), **OPT}
    first = client.post(path + '/restore', headers=auth, json=body)
    assert first.status_code == 200
    # Same receipt, even if Hub is now down: the sheet no longer depends on the campaign.
    access.available = True
    assert client.post(path + '/restore', headers=auth, json=body).json() == first.json()
    assert snapshot_of(store, char)[5:] == (4, 1)
    # Same operation_id with another content (flag dropped, other version): conflict.
    assert client.post(path + '/restore', headers=auth, json={**body, 'detach_if_campaign_invalid': False}).status_code == 409
    assert client.post(path + '/restore', headers=auth, json={**body, 'expected_version': version + 3}).status_code == 409
    assert snapshot_of(store, char)[5:] == (4, 1)


def test_opt_in_does_not_detach_a_valid_campaign_and_keeps_old_receipt_hash(api):
    client, token, store, access, auth, char, path, version = prepared(api)
    body = {**mutation(version), **OPT}
    restored = client.post(path + '/restore', headers=auth, json=body)
    assert restored.status_code == 200, restored.text
    assert restored.json()['campaign_ref'] == 'campaign/first' and 'detached' not in restored.json()
    assert restored.json()['portrait_asset'] is not None
    history = client.get(path + '/history', headers=auth).json()['items']
    assert history[-1]['restored'] is True and 'detached' not in history[-1]
    # Without the option, the hash is the one written before the option existed.
    client.request('DELETE', path, headers=auth, json=mutation(version + 1))
    plain = mutation(version + 2)
    assert client.post(path + '/restore', headers=auth, json=plain).status_code == 200
    with Session(store.engine) as session:
        receipt = session.get(RestoreReceipt, char['id'] + '/' + plain['operation_id'])
        assert receipt.request_sha256 == store._digest({'kind': 'restore', **plain})


def test_private_sheet_ignores_the_option(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    path, auth = path_of(char), headers(token)
    version = archive(client, auth, path, 1)
    restored = client.post(path + '/restore', headers=auth, json={**mutation(version), **OPT})
    assert restored.status_code == 200 and 'detached' not in restored.json()


def test_unavailable_hub_or_codex_never_detaches_even_with_opt_in(api):
    client, token, store, access, auth, char, path, version = prepared(api)
    before = snapshot_of(store, char)
    body = {**mutation(version), **OPT}
    # Total outage.
    access.available = False
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.available = True
    # Hub down only for the campaign membership read (global account check still answers).
    plain_check = access.check

    def campaign_check_down(principal, campaign, request_id):
        if campaign:
            raise DependencyUnavailable()
        return plain_check(principal, campaign, request_id)
    access.check = campaign_check_down
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    del access.check
    # Hub membership proof but the follow-up reads are down / malformed (not an explicit 404).
    access.roles.pop(('user/alice', 'campaign/first'))
    access.character_engagement = raiser(DependencyUnavailable())
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.character_engagement = lambda *args: False
    access.character_assigned = raiser(DependencyUnavailable())
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.character_assigned = lambda *args: False
    access.roles['user/alice', 'campaign/first'] = 'player'
    # Member, campaign read down (Codex or Hub): also 503, never an incompatibility.
    access.campaign = raiser(DependencyUnavailable())
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    # A 404 is only a proof of absence once the owner is proven not a member.
    del access.campaign
    access.character_engagement = raiser(DependencyNotFound())
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    access.campaign = raiser(ValueError('incompatible'))
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 503
    assert snapshot_of(store, char) == before


@pytest.mark.parametrize('kind', ['excluded', 'incompatible'])
def test_engaged_or_assigned_sheet_stays_refused_with_opt_in(api, kind):
    client, token, store, access, auth, char, path, version = prepared(api)
    invalidate(access, kind)
    before = snapshot_of(store, char)
    body = {**mutation(version), **OPT}
    access.character_engagement = lambda *args: True
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    access.character_engagement = lambda *args: False
    access.character_assigned = lambda *args: True
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    assert snapshot_of(store, char) == before
    access.character_assigned = lambda *args: False
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 200


@pytest.mark.parametrize('state', [
    {'inventory': [{'ref': 'codex:item/torch', 'quantity': 1}]},
    {'inventory': [{'ref': 'rules:equipment/rope', 'quantity': 1, 'instance_id': 'item/x'}]},
    {'abilities': [{'ref': 'codex:ability/spark', 'source': 'codex'}]}])
def test_campaign_assets_block_detached_restore_like_detach(api, state):
    client, token, store, access, auth, char, path, version = prepared(api)
    store._replay = lambda *args, **kwargs: None  # direct state injection, history replay is not under test
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        row.state = {'inventory': [], 'abilities': [], **state}
        session.add(row)
        session.commit()
    invalidate(access, 'excluded')
    before = snapshot_of(store, char)
    body = {**mutation(version), **OPT}
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    assert client.post(path + '/restore', headers=auth, json=mutation(version)).status_code == 409
    assert snapshot_of(store, char) == before
    # A rules-only inventory item (no instance) does not block, as for detach.
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        row.state = {'inventory': [{'ref': 'rules:equipment/rope', 'quantity': 1}], 'abilities': []}
        session.add(row)
        session.commit()
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 200


def test_only_the_human_owner_can_use_the_option(api):
    client, token, store, access, auth, char, path, version = prepared(api)
    invalidate(access, 'excluded')
    access.roles['user/bob', 'campaign/first'] = 'player'
    access.roles['user/gm', 'campaign/first'] = 'gm'
    scopes = ['characters:read', 'characters:write', 'characters:state', 'characters:grant']
    body = {**mutation(version), **OPT}

    def call(value):
        return client.post(path + '/restore', headers={'Authorization': 'Bearer ' + value}, json=body)
    assert call(token(sub='user/bob', scope=scopes, campaigns={'campaign/first': 'player'})).status_code == 404
    assert call(token(sub='user/gm', scope=scopes, campaigns={'campaign/first': 'gm'})).status_code == 404
    assert call(token(sub='user/admin', roles=['admin', 'user'], scope=scopes)).status_code == 404
    assert call(token(sub='service/gm-agents', token_use='service', roles=['service'], scope=scopes,
                      campaigns={'campaign/first': 'gm'})).status_code == 403
    assert call(token(scope=['characters:read'])).status_code == 403
    assert client.post(path + '/restore', json=body).status_code == 401
    assert client.post(path + '/restore', headers=auth, json={**body, 'detach_if_campaign_invalid': 'true'}).status_code == 422
    assert client.post(path + '/restore', headers=auth, json={**body, 'other': 1}).status_code == 422
    assert archived_at(store, char) is not None
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 200


def test_detached_sheet_can_rejoin_only_the_same_campaign(api):
    client, token, store, access, auth, char, path, version = prepared(api)
    original = access.campaign
    invalidate(access, 'incompatible')
    restored = client.post(path + '/restore', headers=auth, json={**mutation(version), **OPT})
    assert restored.status_code == 200, restored.text
    current = restored.json()['version']
    # Still incompatible: not attachable.
    assert client.patch(path + '/campaign', headers=auth,
                        json={'campaign_ref': 'campaign/first', **mutation(current)}).status_code == 422
    access.campaign = original
    # Another campaign: refused, one campaign per sheet (same rule as after a plain detach).
    other = client.patch(path + '/campaign', headers=auth,
                         json={'campaign_ref': 'campaign/second', **mutation(current)})
    assert other.status_code == 409
    # Valid again: attachable to the same campaign.
    again = client.patch(path + '/campaign', headers=auth,
                         json={'campaign_ref': 'campaign/first', **mutation(current)})
    assert again.status_code == 200, again.text
    assert again.json()['campaign_ref'] == 'campaign/first'


def test_mcp_restore_with_option_equals_rest(api):
    client, token, store, access, auth, char, path, version = prepared(api)
    ident = char['id'].split('/')[-1]
    invalidate(access, 'excluded')
    body = mutation(version)
    refused = tool(client, 'restore_character', {'ident': ident, 'body': body}, auth)
    assert refused['isError'] and refused['structuredContent']['error']['code'] == 'campaign_invalid'
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    done = payload(tool(client, 'restore_character', {'ident': ident, 'body': {**body, **OPT}}, auth))
    assert done['detached'] is True and done['campaign_ref'] is None
    assert done['previous_campaign_ref'] == 'campaign/first' and done['version'] == version + 1
    assert client.post(path + '/restore', headers=auth, json={**body, **OPT}).json() == done
    assert payload(tool(client, 'restore_character', {'ident': ident, 'body': {**body, **OPT}}, auth)) == done


@pytest.fixture
def gateway(identity, tmp_path):
    settings, _ = identity
    token = tmp_path / 'hub-token'
    token.write_text('hub-service-credential')
    token.chmod(0o600)
    state = {'status': 200}

    def handler(request):
        if state['status'] != 200:
            return httpx.Response(state['status'], json={})
        return httpx.Response(200, json={'campaign_ref': 'campaign/' + CAMPAIGN_ID,
                                         'character_ref': 'characters:character/' + CHARACTER_ID, 'engaged': False})
    return AccessGateway(replace(settings, hub_token_file=token), transport=httpx.MockTransport(handler)), state


CAMPAIGN_ID, CHARACTER_ID = str(uuid4()), str(uuid4())


@pytest.mark.parametrize('status,expected', [(404, DependencyNotFound), (401, None), (403, None),
                                             (429, None), (500, None), (503, None)])
def test_gateway_distinguishes_an_explicit_404_from_every_other_failure(gateway, status, expected):
    gw, state = gateway
    state['status'] = status
    with pytest.raises(DependencyUnavailable) as raised:
        gw.character_engagement('campaign/' + CAMPAIGN_ID, 'character/' + CHARACTER_ID, str(uuid4()))
    assert isinstance(raised.value, DependencyNotFound) == (expected is not None)
    with pytest.raises(DependencyUnavailable) as raised:
        gw.character_assigned('campaign/' + CAMPAIGN_ID, 'character/' + CHARACTER_ID, str(uuid4()))
    assert isinstance(raised.value, DependencyNotFound) == (expected is not None)


EDITION = 'dnd5e-srd-5.2.1'
HUB_OK = {'id': 'campaign/first', 'universe_ref': 'codex:universe/test', 'edition_id': EDITION}
CODEX_OK = {'data': {'id': 'universe/test', 'edition_id': EDITION}}


def stale_claims_do_not_prove_exclusion(api, claims):
    client, token, store, access, auth, char, path, version = prepared(api)
    assert access.roles['user/alice', 'campaign/first'] == 'player'  # Hub: still a member
    before = snapshot_of(store, char)
    assert before[1] is not None and before[2] == 'campaign/first'  # archived and attached
    stale = headers(token, campaigns=claims)
    body = {**mutation(version), **OPT}
    # A JWT issued before the membership / role change is stale, not proof of exclusion.
    assert client.post(path + '/restore', headers=stale, json=body).status_code == 409
    assert client.post(path + '/restore', headers=stale, json=mutation(version)).status_code == 409
    assert snapshot_of(store, char) == before
    # With a fresh claim the same request restores normally, attached (nothing was invalid).
    fresh = client.post(path + '/restore', headers=auth, json=body)
    assert fresh.status_code == 200 and fresh.json()['campaign_ref'] == 'campaign/first'
    assert 'detached' not in fresh.json()


def test_stale_token_claim_never_detaches_a_member_owner_with_opt_in(api):
    stale_claims_do_not_prove_exclusion(api, {})


def test_different_token_role_never_detaches_a_member_owner_with_opt_in(api):
    stale_claims_do_not_prove_exclusion(api, {'campaign/first': 'gm'})


@pytest.fixture
def real_reads(api, identity, tmp_path):
    """Route the fake access' campaign read through the real AccessGateway.campaign/universe."""
    client, token, store, access, auth, char, path, version = prepared(api)
    settings, _ = identity
    files = {}
    for name in ('hub', 'codex'):
        files[name] = tmp_path / (name + '-service-token')
        files[name].write_text(name + '-service-credential')
        files[name].chmod(0o600)
    answers = {'hub': dict(HUB_OK), 'codex': dict(CODEX_OK)}

    def handler(request):
        key = 'hub' if request.url.path == '/api/v1/campaigns/first' else 'codex'
        assert request.url.path in ('/api/v1/campaigns/first', '/api/v1/universes/test')
        return httpx.Response(200, json=answers[key])
    gw = AccessGateway(replace(settings, hub_token_file=files['hub'], codex_token_file=files['codex']),
                       transport=httpx.MockTransport(handler))
    gw.check = access.check
    access.campaign = gw.campaign
    access.universe = gw.universe
    return client, store, auth, char, path, version, answers


@pytest.mark.parametrize('side,body', [
    ('hub', {}), ('hub', 'text'), ('hub', [HUB_OK]),
    ('hub', {'universe_ref': 'codex:universe/test', 'edition_id': EDITION}),
    ('hub', {'id': 'campaign/first', 'edition_id': EDITION}),
    ('hub', {'id': 'campaign/first', 'universe_ref': 5, 'edition_id': EDITION}),
    ('hub', {'id': 'campaign/second', 'universe_ref': 'codex:universe/test', 'edition_id': EDITION}),
    ('hub', {'id': 'campaign/first', 'universe_ref': 'codex:universe/test'}),
    ('codex', {}), ('codex', 'text'), ('codex', {'data': 'text'}), ('codex', {'data': None}),
    ('codex', {'data': {'edition_id': EDITION}}),
    ('codex', {'data': {'id': 'universe/other', 'edition_id': EDITION}}),
    ('codex', {'data': {'id': 'universe/test'}}),
    ('codex', {'id': 'universe/other', 'edition_id': EDITION})])
def test_malformed_or_ambiguous_body_is_503_never_a_detach(real_reads, side, body):
    client, store, auth, char, path, version, answers = real_reads
    answers[side] = body
    before = snapshot_of(store, char)
    for extra in ({}, OPT):
        assert client.post(path + '/restore', headers=auth,
                           json={**mutation(version), **extra}).status_code == 503
    assert snapshot_of(store, char) == before


@pytest.mark.parametrize('side,change', [
    ('hub', {'edition_id': 'other-edition'}),
    ('hub', {'universe_ref': 'codex:universe/other'}),
    ('codex', {'data': {'id': 'universe/test', 'edition_id': 'other-edition'}})])
def test_real_incoherence_detaches_only_with_opt_in(real_reads, side, change):
    client, store, auth, char, path, version, answers = real_reads
    answers[side] = {**answers[side], **change}
    before = snapshot_of(store, char)
    body = mutation(version)
    assert client.post(path + '/restore', headers=auth, json=body).status_code == 409
    assert snapshot_of(store, char) == before
    restored = client.post(path + '/restore', headers=auth, json={**body, **OPT})
    assert restored.status_code == 200, restored.text
    assert restored.json()['detached'] is True and restored.json()['campaign_ref'] is None
    assert restored.json()['detach_reason'] == 'campaign_incompatible'


def test_well_formed_gateway_answers_pass_through(real_reads):
    client, store, auth, char, path, version, answers = real_reads
    restored = client.post(path + '/restore', headers=auth, json={**mutation(version), **OPT})
    assert restored.status_code == 200 and 'detached' not in restored.json()
