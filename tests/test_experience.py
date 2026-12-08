"""XP et montée de niveau, lots 0 et 1 (CDC XP-2 à XP-8) : attribution, partage, absents, jalons, journal.

Le barème vient du moteur de règles (faux ci-dessous, mêmes nombres que le SRD 5.2.1 ; le contrat réel est
vérifié par rpg-rules tests/test_experience.py). Aucun seuil n'est codé dans rpg-characters."""
from dataclasses import replace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from rpg_characters.api.app import create_app
from rpg_characters.core.access import DependencyUnavailable
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_campaign_operations import CAMPAIGN, gm
from test_mcp_server import payload, tool
from test_skeleton import identity

SESSION = 'session/6b1d2c56-6c0a-4c4b-9f7e-2a4c6f8a9d10'
LEVELS = [(1, 0), (2, 300), (3, 900), (4, 2700), (5, 6500)]
CR_XP = {'1/4': 50, '1': 200}


class FakeExperienceRules:
    def __init__(self):
        self.calls = []

    def progression(self, edition, request_id):
        return {'data': {'edition_id': edition, 'levels': [{'level': level, 'xp': xp, 'proficiency_bonus': 2}
                                                           for level, xp in LEVELS]}}

    def encounter(self, edition, body, request_id):
        self.calls.append(body)
        lines = [{'monster': None, 'name': None, 'cr': c['cr'], 'count': c.get('count', 1),
                  'xp_each': CR_XP[c['cr']], 'xp': CR_XP[c['cr']] * c.get('count', 1)} for c in body.get('creatures', [])]
        total = sum(line['xp'] for line in lines) + body.get('bonus_xp', 0)
        return {'data': {'edition_id': edition, 'lines': lines, 'bonus_xp': body.get('bonus_xp', 0), 'total': total,
                         'recipients': body['recipients'], 'share': total // body['recipients']}}


class ProgressionAccess(CurrentAccess):
    def __init__(self):
        super().__init__()
        self.settings = {'mode': 'xp', 'absents_included': True, 'hit_points': 'average', 'gm_type': 'human'}
        self.present = {}

    def campaign_progression(self, campaign_ref, request_id):
        if not self.available:
            raise DependencyUnavailable()
        return dict(self.settings)

    def session_attendance(self, session_ref, campaign_ref, request_id):
        return self.present[session_ref]


@pytest.fixture
def party(identity, game_snapshot):
    settings, token = identity
    access = ProgressionAccess()
    rules = FakeExperienceRules()
    app = create_app(replace(settings, mechanics_version='1.3.1'), rules_transport=CatalogTransport(game_snapshot),
                     access_gateway=access, experience_rules=rules)
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('service/gm-agents', 'gm'), ('user/carol', 'player')):
        access.roles[sub, CAMPAIGN] = role
    with TestClient(app) as client:
        ids = []
        for sub in ('user/alice', 'user/carol'):
            char, _ = create(client, lambda **c: token(**{'sub': sub, **c}), game_snapshot)
            path = '/api/v1/characters/' + char['id'].split('/')[-1]
            response = client.patch(path + '/campaign', headers=player(token, sub), json={
                'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())})
            assert response.status_code == 200, response.text
            ids.append(char['id'])
        yield client, token, access, rules, ids


def player(token, sub='user/alice'):
    return headers(token, sub=sub, campaigns={CAMPAIGN: 'player'})


def agent(token):
    return gm(token, 'service/gm-agents', 'service')


BASE = '/api/v1/campaigns/' + CAMPAIGN.split('/')[1]


def award(client, who, **body):
    return client.post(BASE + '/xp-awards', headers=who, json={'operation_id': str(uuid4()), **body})


def milestone(client, who, **body):
    return client.post(BASE + '/milestones', headers=who, json={'operation_id': str(uuid4()), **body})


def overview(client, who, lang='fr'):
    response = client.get(BASE + '/progression', headers=who, params={'lang': lang})
    assert response.status_code == 200, response.text
    return response.json()


def by_id(view):
    return {row['id']: row for row in view['characters']}


def test_encounter_xp_is_computed_by_the_engine_and_shared_with_absents_by_default(party):
    client, token, access, rules, (alice, carol) = party
    access.present[SESSION] = ['characters:' + alice]  # Carol n'est pas venue.
    operation = str(uuid4())
    body = {'operation_id': operation, 'source': 'encounter', 'reason': 'Trois gobelins vaincus', 'session_ref': SESSION,
            'creatures': [{'cr': '1/4', 'count': 3}, {'cr': '1'}]}
    response = client.post(BASE + '/xp-awards', headers=gm(token), json=body)
    assert response.status_code == 201, response.text
    entry = response.json()
    assert rules.calls[-1] == {'creatures': [{'cr': '1/4', 'count': 3, 'in_lair': False}, {'cr': '1', 'count': 1, 'in_lair': False}],
                               'bonus_xp': 0, 'recipients': 2}
    assert (entry['status'], entry['total'], entry['share'], entry['actor_source']) == ('applied', 350, 175, 'human_gm')
    assert {r['character_id']: (r['xp'], r['present']) for r in entry['recipients']} == {alice: (175, True), carol: (175, False)}
    # Rejouer la même opération ne double rien ; d'autres paramètres sous le même identifiant sont refusés.
    assert client.post(BASE + '/xp-awards', headers=gm(token), json=body).json() == entry
    assert client.post(BASE + '/xp-awards', headers=gm(token), json={**body, 'reason': 'Autre'}).status_code == 409
    view = overview(client, player(token, 'user/carol'))
    assert by_id(view)[carol]['xp'] == 175 and by_id(view)[alice]['xp'] == 175
    assert view['progression']['mode'] == 'xp'
    # Quête : XP ajoutée à la main, partagée aussi ; le seuil du niveau 2 (300) est franchi.
    quest = award(client, gm(token), source='manual', amount=300, reason='Quête du phare')
    assert quest.status_code == 201, quest.text
    assert rules.calls[-1] == {'creatures': [], 'bonus_xp': 300, 'recipients': 2}
    row = by_id(overview(client, player(token)))[alice]
    assert (row['xp'], row['level'], row['pending_level'], row['can_level_up'], row['next_level_xp']) == (325, 1, 2, True, 300)
    assert row['notice'] == 'Tu peux monter de niveau'
    assert by_id(overview(client, player(token), 'en'))[alice]['notice'] == 'You can level up'


def test_absents_are_excluded_when_the_gm_disabled_them(party):
    client, token, access, rules, (alice, carol) = party
    access.settings['absents_included'] = False
    access.present[SESSION] = ['characters:' + alice]
    entry = award(client, agent(token), source='encounter', session_ref=SESSION, reason='Embuscade',
                  creatures=[{'cr': '1', 'count': 2}]).json()
    assert entry['actor_source'] == 'agent' and entry['share'] == 400 and rules.calls[-1]['recipients'] == 1
    assert [r['character_id'] for r in entry['recipients']] == [alice]
    rows = by_id(overview(client, gm(token)))
    assert rows[alice]['xp'] == 400 and rows[carol]['xp'] == 0 and rows[alice]['pending_level'] == 2
    # Liste explicite des présents (MJ IA) : même règle.
    entry = award(client, agent(token), source='manual', amount=100, reason='Énigme',
                  present_character_ids=[carol]).json()
    assert [r['character_id'] for r in entry['recipients']] == [carol]


def test_players_cannot_award_and_mode_must_match(party):
    client, token, access, rules, (alice, carol) = party
    assert award(client, player(token), source='manual', amount=50, reason='Triche').status_code == 403
    assert milestone(client, player(token), title='Fin du chapitre 1').status_code == 403
    assert award(client, gm(token), source='manual', amount=0, reason='Rien').status_code == 422
    assert award(client, gm(token), source='encounter', reason='Vide').status_code == 422
    assert milestone(client, gm(token), title='Jalon en mode XP').status_code == 409
    access.settings['mode'] = 'milestones'
    refused = award(client, gm(token), source='manual', amount=50, reason='XP en mode jalons')
    assert refused.status_code == 409 and refused.json()['error']['code'] == 'progression_mode'
    assert overview(client, player(token))['awards'] == []


def test_validated_milestone_lets_everyone_level_up_and_the_ai_gm_only_proposes(party):
    client, token, access, rules, (alice, carol) = party
    access.settings['mode'] = 'milestones'
    proposed = milestone(client, agent(token), title='Le Phare des Brumes', reason='Chapitre terminé',
                         milestone_ref='codex:scenario/phare#fin-chapitre-1')
    assert proposed.status_code == 201, proposed.text
    entry = proposed.json()
    assert entry['status'] == 'proposed' and entry['recipients'] == []
    # Un joueur ne voit pas la proposition ; il ne peut pas la valider.
    assert overview(client, player(token))['awards'] == []
    path = BASE + '/awards/' + entry['id'].split('/')[-1] + '/decision'
    decision = {'operation_id': str(uuid4()), 'decision': 'validate'}
    assert client.post(path, headers=player(token), json=decision).status_code == 403
    assert client.post(path, headers=agent(token), json=decision).status_code == 403
    validated = client.post(path, headers=gm(token), json=decision)
    assert validated.status_code == 200, validated.text
    assert validated.json()['status'] == 'applied' and validated.json()['decided_by'] == 'user/bob'
    assert client.post(path, headers=gm(token), json=decision).json() == validated.json()
    assert client.post(path, headers=gm(token), json={**decision, 'operation_id': str(uuid4())}).status_code == 409
    view = overview(client, player(token, 'user/carol'))
    assert all(row['can_level_up'] and row['pending_level'] == 2 for row in view['characters'])
    assert [a['title'] for a in view['awards']] == ['Le Phare des Brumes']
    # Le MJ humain ajoute un jalon : un niveau de plus en attente pour tous.
    milestone(client, gm(token), title='Objectif atteint')
    assert {row['pending_level'] for row in overview(client, player(token))['characters']} == {3}
    # MJ IA seul (campagne sans MJ humain) : il valide lui-même.
    access.settings['gm_type'] = 'ai'
    assert milestone(client, agent(token), title='Boss vaincu').json()['status'] == 'applied'


def test_gm_cancels_an_award_and_the_journal_keeps_it(party):
    client, token, access, rules, (alice, carol) = party
    entry = award(client, gm(token), source='manual', amount=700, reason='Erreur de saisie').json()
    assert by_id(overview(client, player(token)))[alice]['pending_level'] == 2
    path = BASE + '/awards/' + entry['id'].split('/')[-1] + '/cancel'
    assert client.post(path, headers=agent(token), json={'operation_id': str(uuid4())}).status_code == 403
    cancelled = client.post(path, headers=gm(token), json={'operation_id': str(uuid4())})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['status'] == 'cancelled'
    rows = by_id(overview(client, player(token)))
    assert rows[alice]['xp'] == 0 and rows[alice]['pending_level'] is None and not rows[alice]['can_level_up']
    assert [a['status'] for a in overview(client, player(token))['awards']] == ['cancelled']


def test_outsiders_and_hub_outage(party):
    client, token, access, rules, (alice, carol) = party
    outsider = headers(token, sub='user/eve', campaigns={CAMPAIGN: 'player'})
    assert client.get(BASE + '/progression', headers=outsider).status_code == 404
    access.available = False
    assert client.get(BASE + '/progression', headers=player(token)).status_code == 503


def test_character_progression_and_mcp_tools(party):
    client, token, access, rules, (alice, carol) = party
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    sheet = client.get('/api/v1/characters/' + alice.split('/')[-1] + '/progression', headers=player(token))
    assert sheet.status_code == 200, sheet.text
    assert sheet.json()['xp'] == 300 and sheet.json()['can_level_up'] is True
    result = tool(client, 'get_campaign_progression', {'campaign': CAMPAIGN.split('/')[1]}, player(token))
    assert not result['isError'] and payload(result)['characters'][0]['xp'] == 300
    result = tool(client, 'award_xp', {'campaign': CAMPAIGN.split('/')[1], 'operation_id': str(uuid4()),
                                       'source': 'encounter', 'reason': 'Combat', 'creatures': [{'cr': '1'}]}, agent(token))
    assert not result['isError'] and payload(result)['share'] == 100


def test_sheet_shows_xp_and_tells_the_player_to_level_up(party):
    from test_frontend import login
    client, token, access, rules, (alice, carol) = party
    web = '/characters/' + alice.split('/')[-1] + '?lang=fr'
    login(client, token, campaigns={CAMPAIGN: 'player'})
    assert 'data-field="level-up"' not in client.get(web).text
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    html = client.get(web).text
    assert 'XP 300 / 300' in html and 'Tu peux monter de niveau · Niveau 2' in html


def test_hub_and_rules_wire_contracts(identity, tmp_path):
    """Les vrais clients : progression et présence lues au hub, barème lu et calculé par rpg-rules."""
    import httpx
    from rpg_characters.core.access import AccessGateway
    from rpg_characters.core.experience import ExperienceRules
    settings, _ = identity
    secret = tmp_path / 'hub-token'
    secret.write_text('private-hub-credential')
    secret.chmod(0o600)
    campaign = 'campaign/0d6f1c2e-0b7a-4c5e-9d1f-1a2b3c4d5e6f'
    body = {'id': campaign, 'gm_type': 'ai', 'progression': {'mode': 'milestones', 'absents_included': False, 'hit_points': 'roll'}}

    def hub(request):
        assert request.headers['Authorization'] == 'Bearer private-hub-credential'
        if request.url.path.endswith('/attendance'):
            return httpx.Response(200, json={'session_ref': SESSION, 'campaign_ref': campaign, 'state': 'closed',
                                             'character_refs': ['characters:character/a']})
        assert request.url.path == '/api/v1/campaigns/' + campaign.split('/')[1]
        return httpx.Response(200, json=body)
    gateway = AccessGateway(replace(settings, hub_token_file=secret), transport=httpx.MockTransport(hub))
    assert gateway.campaign_progression(campaign, str(uuid4())) == {
        'mode': 'milestones', 'absents_included': False, 'hit_points': 'roll', 'gm_type': 'ai'}
    assert gateway.session_attendance(SESSION, campaign, str(uuid4())) == ['characters:character/a']
    with pytest.raises(ValueError):
        gateway.session_attendance(SESSION, 'campaign/' + str(uuid4()), str(uuid4()))
    body['progression'] = {'mode': 'roleplay'}
    with pytest.raises(DependencyUnavailable):
        gateway.campaign_progression(campaign, str(uuid4()))

    def rules(request):
        if request.method == 'POST':
            assert request.url.path == '/api/v1/editions/dnd5e-srd-5.2.1/encounter-xp'
            return httpx.Response(200, json={'data': {'total': 100, 'share': 50}})
        if request.url.path.endswith('/progression-rules'):
            return httpx.Response(200, json={'data': {'levels': [{'level': 1, 'xp': 0}]}})
        return httpx.Response(422, json={})
    client = ExperienceRules(settings, transport=httpx.MockTransport(rules))
    assert client.encounter('dnd5e-srd-5.2.1', {'bonus_xp': 100, 'recipients': 2}, str(uuid4()))['data']['share'] == 50
    assert client.progression('dnd5e-srd-5.2.1', str(uuid4()))['data']['levels'][0]['xp'] == 0
    with pytest.raises(ValueError):
        client._call('GET', '/other', str(uuid4()))


def set_level(client, character_id, level):
    from sqlmodel import Session
    from rpg_characters.core.character import Character
    with Session(client.app.state.characters.engine) as session:
        character = session.get(Character, character_id)
        character.derived = {**character.derived, 'total_level': level}
        session.add(character)
        session.commit()


def test_a_higher_level_character_starts_from_its_level_threshold(party):
    client, token, access, rules, (alice, carol) = party
    set_level(client, alice, 3)
    row = by_id(overview(client, player(token)))[alice]
    assert (row['level'], row['xp'], row['next_level_xp'], row['can_level_up']) == (3, 900, 2700, False)
    award(client, gm(token), source='manual', amount=3600, reason='Grande quête')  # 1800 chacun
    row = by_id(overview(client, player(token)))[alice]
    assert (row['xp'], row['pending_level'], row['can_level_up']) == (2700, 4, True)
    # Le personnage monte (niveau 4) : plus rien en attente, l'XP reste.
    set_level(client, alice, 4)
    row = by_id(overview(client, player(token)))[alice]
    assert (row['xp'], row['can_level_up'], row['next_level_xp']) == (2700, False, 6500)


def test_concurrent_awards_are_all_counted(party):
    from concurrent.futures import ThreadPoolExecutor
    client, token, access, rules, (alice, carol) = party
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(lambda _: award(client, gm(token), source='manual', amount=20, reason='Pièce').status_code,
                              range(8)))
    assert codes == [201] * 8
    assert {row['xp'] for row in overview(client, gm(token))['characters']} == {80}


def test_rejected_and_cancelled_proposals_and_milestone_absents(party):
    client, token, access, rules, (alice, carol) = party
    access.settings.update(mode='milestones', absents_included=False)
    access.present[SESSION] = ['characters:' + alice]
    path = lambda entry, action: BASE + '/awards/' + entry['id'].split('/')[-1] + '/' + action  # noqa: E731
    rejected = milestone(client, agent(token), title='Faux jalon').json()
    response = client.post(path(rejected, 'decision'), headers=gm(token), json={'operation_id': str(uuid4()), 'decision': 'reject'})
    assert response.json()['status'] == 'rejected'
    assert all(row['pending_level'] is None for row in overview(client, gm(token))['characters'])
    proposed = milestone(client, agent(token), title='Vrai jalon', session_ref=SESSION).json()
    validated = client.post(path(proposed, 'decision'), headers=gm(token), json={'operation_id': str(uuid4()), 'decision': 'validate'})
    assert [r['character_id'] for r in validated.json()['recipients']] == [alice]  # Carol absente, exclue
    cancel = {'operation_id': str(uuid4())}
    cancelled = client.post(path(proposed, 'cancel'), headers=gm(token), json=cancel)
    assert cancelled.status_code == 200, cancelled.text
    assert client.post(path(proposed, 'cancel'), headers=gm(token), json=cancel).json()['status'] == 'cancelled'
    assert by_id(overview(client, gm(token)))[alice]['pending_level'] is None
    # Le joueur voit le journal sans les identifiants du MJ ni la liste des présents.
    seen = overview(client, player(token))['awards']
    assert [a['status'] for a in seen] == ['cancelled'] and not {'actor_sub', 'decided_by', 'present'} & set(seen[0])


def test_foreign_gm_and_other_services_cannot_award(party):
    client, token, access, rules, (alice, carol) = party
    foreign = headers(token, sub='user/mallory', token_use='user', roles=['user'], campaigns={CAMPAIGN: 'gm'})
    assert award(client, foreign, source='manual', amount=10, reason='x').status_code == 404
    access.roles['service/table', CAMPAIGN] = 'gm'
    table = gm(token, 'service/table', 'service')
    assert award(client, table, source='manual', amount=10, reason='x').status_code == 403
    assert client.get(BASE + '/progression', headers=table).status_code == 200


def test_gm_page_validates_proposals_and_players_only_read(party):
    from test_frontend import Forms, login, post
    client, token, access, rules, (alice, carol) = party
    access.settings['mode'] = 'milestones'
    milestone(client, agent(token), title='Le Phare des Brumes')
    page = '/campaigns/' + CAMPAIGN.split('/')[1] + '/progression?lang=fr'
    login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    html = client.get(page).text
    assert 'Proposé par le MJ IA' in html and 'Jalons du scénario' in html
    form = next(f for f in Forms(html).forms if f['values'].get('decision') == ['validate'])
    response = post(client, form['action'], {k: v[0] for k, v in form['values'].items()})
    assert response.status_code == 303, response.text
    html = client.get(page).text
    assert 'Attribué' in html and html.count('data-field="level-up"') == 2
    form = next(f for f in Forms(html).forms if f['values'].get('action') == ['milestone'])
    values = {k: v[0] for k, v in form['values'].items()} | {'title': 'Objectif atteint', 'reason': 'Lanterne'}
    assert post(client, form['action'], values).status_code == 303
    assert {row['pending_level'] for row in overview(client, gm(token))['characters']} == {3}
    login(client, token, campaigns={CAMPAIGN: 'player'})
    html = client.get(page).text
    assert 'Objectif atteint' in html and 'name="decision"' not in html and 'name="action"' not in html
    sheet = client.get('/characters/' + alice.split('/')[-1] + '?lang=fr').text
    assert '/progression?lang=fr">Progression du groupe' in sheet
