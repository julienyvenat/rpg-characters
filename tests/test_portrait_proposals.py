"""Direction artistique par univers, lot 5 (DAU-6, DAU-16) : le MJ propose au joueur son portrait refait au style de
l'univers ; seul le propriétaire le voit et choisit entre l'ancien et le nouveau."""
from dataclasses import replace
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_campaign_operations import CAMPAIGN, gm
from test_skeleton import identity  # noqa: F401

UNIVERSE = 'codex:universe/test'
OLD, NEW = str(uuid4()), str(uuid4())


class Media:
    """Faux media : le contrat de rpg-media (character-portrait-ownership.md), avec un job de restyle pilotable."""

    def __init__(self):
        self.calls, self.job, self.status, self.restyled = [], str(uuid4()), 'queued', NEW
        self.refuse = None

    def __call__(self, request):
        body = json.loads(request.content)
        path = request.url.path
        self.calls.append((path, body))
        assert request.headers['authorization'] == 'Bearer portrait-service-token'
        if path.endswith('/verify-character-portrait'):
            asset = path.split('/')[-2]
            return httpx.Response(200, json={'asset_ref': 'media:asset/' + asset, 'valid': True})
        if path.endswith('/character-portrait-file'):
            return httpx.Response(200, content=b'\x89PNG\r\n\x1a\n' + path.split('/')[-2].encode(),
                                  headers={'Content-Type': 'image/png'})
        if path.endswith('/restyle') and self.refuse:
            return httpx.Response(self.refuse, json={'error': {'code': 'validation_error'}})
        # Vue réelle d'un job media : toujours `priority` (et `regenerated_by` pour un job regénéré).
        job = {'id': 'job/' + self.job, 'status': self.status, 'error_code': None, 'regenerated_by': None,
               'asset_ids': ['asset/' + self.restyled] if self.status == 'done' else [],
               'priority': 'background' if path.endswith('/restyle') else 'normal'}
        return httpx.Response(202 if path.endswith(('/restyle', '/jobs')) else 200, json=job)


@pytest.fixture
def proposals(identity, game_snapshot, tmp_path):  # noqa: F811
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, mechanics_version='1.3.1', media_origin='http://localhost',
                       media_token_file=token_file, portrait_generation_enabled=True)
    access, media = CurrentAccess(), Media()
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('user/carol', 'player')):
        access.roles[sub, CAMPAIGN] = role
    app = create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=access,
                     media_transport=httpx.MockTransport(media))
    with TestClient(app) as client:
        char, _ = create(client, token, game_snapshot)
        path = '/api/v1/characters/' + char['id'].split('/')[-1]
        owner = headers(token, campaigns={CAMPAIGN: 'player'})
        joined = client.patch(path + '/campaign', headers=owner, json={
            'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())})
        assert joined.status_code == 200 and joined.json()['universe_ref'] == UNIVERSE, joined.text
        portrait = client.patch(path + '/portrait', headers=owner, json={
            'asset_ref': 'media:asset/' + OLD, 'expected_version': 2, 'operation_id': str(uuid4())})
        assert portrait.status_code == 200, portrait.text
        yield client, token, media, access, path, owner


def propose(client, path, who, operation_id=None):
    return client.post(path + '/portrait-proposals', headers=who, json={'operation_id': operation_id or str(uuid4())})


def decide(client, path, who, proposal_id, decision, version=None, operation_id=None):
    body = {'operation_id': operation_id or str(uuid4()), 'decision': decision}
    if version is not None:
        body['expected_version'] = version
    return client.post(path + '/proposals/' + proposal_id.split('/')[-1] + '/decision', headers=who, json=body)


def card(client, path, who):
    return client.get(path + '/portrait-proposal', headers=who)


def sheet(client, path, who):
    return client.get(path, headers=who).json()


def test_portrait_jobs_carry_the_universe_of_the_character(proposals):
    """DAU-6 : un portrait généré pour un personnage rattaché à un univers demande la fiche de cet univers."""
    client, token, media, access, path, owner = proposals
    created = client.post(path + '/portrait-jobs', headers=owner, json={'prompt': 'Une gardienne de phare'})
    assert created.status_code == 202, created.text
    assert media.calls[-1][1]['universe_ref'] == UNIVERSE and media.calls[-1][1]['campaign_ref'] == CAMPAIGN


def test_gm_proposes_and_only_the_owner_sees_and_takes_the_new_portrait(proposals):
    client, token, media, access, path, owner = proposals
    made = propose(client, path, gm(token))
    assert made.status_code == 201, made.text
    restyle = next(body for url, body in media.calls if url.endswith('/character-portraits/restyle'))
    assert restyle == {'owner_sub': 'user/alice', 'campaign_ref': CAMPAIGN, 'universe_ref': UNIVERSE,
                       'asset_ref': 'media:asset/' + OLD}
    # Le MJ voit seulement qu'une proposition de portrait est en attente, jamais le nouveau portrait.
    assert made.json()['change'] == {'kind': 'portrait'} and made.json()['status'] == 'pending'
    listed = client.get(path + '/proposals', headers=gm(token)).json()['items']
    assert [item['change'] for item in listed] == [{'kind': 'portrait'}]
    assert NEW not in client.get(path + '/proposals', headers=gm(token)).text
    # Job encore en cours : pas de carte.
    assert card(client, path, owner).json() == {'proposal': None}
    media.status = 'done'
    shown = card(client, path, owner).json()['proposal']
    assert shown['change'] == {'kind': 'portrait', 'previous_asset': 'media:asset/' + OLD,
                               'job_ref': 'job/' + media.job, 'asset': 'media:asset/' + NEW}
    image = client.get(path + '/portrait-proposal/image', headers=owner)
    assert image.status_code == 200 and image.content.endswith(NEW.encode())
    assert image.headers['cache-control'] == 'no-store'
    # Ni le MJ ni un autre joueur ne lisent la carte, l'image ou ne répondent.
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    for who in (gm(token), carol):
        assert card(client, path, who).status_code in (403, 404)
        assert client.get(path + '/portrait-proposal/image', headers=who).status_code in (403, 404)
        assert decide(client, path, who, shown['id'], 'accept', 3).status_code in (403, 404)
        assert decide(client, path, who, shown['id'], 'reject').status_code in (403, 404)
    assert client.get(path + '/proposals', headers=carol).status_code == 403
    assert decide(client, path, owner, shown['id'], 'already_done').status_code == 422
    operation = str(uuid4())
    taken = decide(client, path, owner, shown['id'], 'accept', 3, operation)
    assert taken.status_code == 200, taken.text
    assert taken.json()['status'] == 'applied' and taken.json()['applied_version'] == 4
    after = sheet(client, path, owner)
    assert after['portrait_asset'] == 'media:asset/' + NEW and after['version'] == 4
    verified = [url for url, _ in media.calls if url.endswith('/verify-character-portrait')]
    assert verified[-1] == '/api/v1/assets/' + NEW + '/verify-character-portrait'
    # Double clic : la même décision rejouée ne réécrit rien ; une autre décision est refusée.
    assert decide(client, path, owner, shown['id'], 'accept', 3, operation).json() == taken.json()
    assert decide(client, path, owner, shown['id'], 'reject').status_code == 409
    assert sheet(client, path, owner)['version'] == 4
    assert card(client, path, owner).json() == {'proposal': None}
    assert client.get(path + '/proposals', headers=gm(token)).json()['items'][0]['status'] == 'applied'


def test_keeping_the_old_portrait_or_not_answering_changes_nothing(proposals):
    client, token, media, access, path, owner = proposals
    media.status = 'done'
    made = propose(client, path, gm(token)).json()
    before = sheet(client, path, owner)
    assert before['portrait_asset'] == 'media:asset/' + OLD and before['version'] == 3
    assert card(client, path, owner).json()['proposal']['id'] == made['id']
    kept = decide(client, path, owner, made['id'], 'reject')
    assert kept.status_code == 200 and kept.json()['status'] == 'rejected'
    assert sheet(client, path, owner) == before
    assert card(client, path, owner).json() == {'proposal': None}


def test_a_new_proposal_replaces_the_pending_one_and_the_old_card_is_refused(proposals):
    client, token, media, access, path, owner = proposals
    media.status = 'done'
    first = propose(client, path, gm(token)).json()
    operation = str(uuid4())
    media.job, media.restyled = str(uuid4()), str(uuid4())
    second = propose(client, path, gm(token), operation)
    assert second.status_code == 201
    assert propose(client, path, gm(token), operation).json() == second.json()  # double clic du MJ
    statuses = {item['id']: item['status'] for item in client.get(path + '/proposals', headers=gm(token)).json()['items']}
    assert statuses == {first['id']: 'rejected', second.json()['id']: 'pending'}
    # Le joueur répond à la carte retirée entre-temps : refus, rien n'est écrit.
    assert decide(client, path, owner, first['id'], 'accept', 3).status_code == 409
    assert sheet(client, path, owner)['portrait_asset'] == 'media:asset/' + OLD
    assert card(client, path, owner).json()['proposal']['change']['asset'] == 'media:asset/' + media.restyled


def test_portrait_changed_meanwhile_is_never_overwritten(proposals):
    client, token, media, access, path, owner = proposals
    media.status = 'done'
    made = propose(client, path, gm(token)).json()
    other = str(uuid4())
    changed = client.patch(path + '/portrait', headers=owner, json={
        'asset_ref': 'media:asset/' + other, 'expected_version': 3, 'operation_id': str(uuid4())})
    assert changed.status_code == 200
    closed = decide(client, path, owner, made['id'], 'accept', 4)
    assert closed.status_code == 200 and closed.json()['status'] == 'already_done'
    after = sheet(client, path, owner)
    assert after['portrait_asset'] == 'media:asset/' + other and after['version'] == 4


def test_nothing_to_propose_and_refusals(proposals):
    client, token, media, access, path, owner = proposals
    # Fiche inchangée depuis le portrait : media rend le portrait actuel, rien à proposer.
    media.status, media.restyled = 'done', OLD
    assert propose(client, path, gm(token)).status_code == 409
    # Univers sans fiche de style lisible.
    media.refuse = 422
    assert propose(client, path, gm(token)).status_code == 422
    media.refuse = 404  # portrait sans demande d'origine chez media : refus, pas panne
    assert propose(client, path, gm(token)).status_code == 422
    media.refuse = 503
    assert propose(client, path, gm(token)).status_code == 503
    media.refuse = None
    # Le propriétaire, un autre joueur, un MJ exclu ne proposent pas.
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    for who in (owner, carol):
        assert propose(client, path, who).status_code in (403, 404)
    access.roles.pop(('user/bob', CAMPAIGN))
    assert propose(client, path, gm(token)).status_code in (403, 404)
    assert client.get(path + '/proposals', headers=gm(token)).status_code in (403, 404)


def test_failed_job_closes_the_proposal_without_a_card(proposals):
    client, token, media, access, path, owner = proposals
    made = propose(client, path, gm(token)).json()
    media.status = 'failed'
    assert card(client, path, owner).json() == {'proposal': None}
    assert client.get(path + '/proposals', headers=gm(token)).json()['items'][0] == made | {
        'status': 'failed', 'decided_at': client.get(path + '/proposals', headers=gm(token)).json()['items'][0]['decided_at']}


def test_gm_proposes_to_every_player_of_the_campaign(proposals, game_snapshot):
    client, token, media, access, path, owner = proposals
    media.status = 'done'
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    # Un second personnage sans portrait n'est pas concerné.
    other, _ = create(client, token, game_snapshot)
    operation = str(uuid4())
    url = '/api/v1/campaigns/' + CAMPAIGN.split('/')[-1] + '/portrait-proposals'
    for who in (owner, carol):
        assert client.post(url, headers=who, json={'operation_id': operation}).status_code in (403, 404)
    done = client.post(url, headers=gm(token), json={'operation_id': operation})
    assert done.status_code == 200, done.text
    assert len(done.json()['proposed']) == 1 and done.json()['skipped'] == []
    # Rejouer la même demande ne crée pas une seconde proposition.
    assert client.post(url, headers=gm(token), json={'operation_id': operation}).json() == done.json()
    assert card(client, path, owner).json()['proposal']['id'] == done.json()['proposed'][0]
    assert client.post('/api/v1/campaigns/Bad%20Slug/portrait-proposals', headers=gm(token),
                       json={'operation_id': operation}).status_code == 422


def test_card_disappears_once_the_character_left_the_campaign(proposals):
    client, token, media, access, path, owner = proposals
    media.status = 'done'
    propose(client, path, gm(token))
    assert card(client, path, owner).json()['proposal'] is not None
    # La fiche passe dans une autre campagne (détachement puis nouveau rattachement, simulé en base).
    store = client.app.state.characters
    with Session(store.engine) as session:
        row = session.get(Character, 'character/' + path.rsplit('/', 1)[1])
        row.campaign_ref = 'campaign/second'
        session.add(row)
        session.commit()
    access.roles['user/alice', 'campaign/second'] = 'player'
    moved = headers(token, campaigns={'campaign/second': 'player'})
    assert card(client, path, moved).json() == {'proposal': None}
    assert client.get(path + '/portrait-proposal/image', headers=moved).status_code == 404
