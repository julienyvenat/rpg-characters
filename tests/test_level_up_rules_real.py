"""Assistant de montée de niveau face au vrai moteur rpg-rules (REST en processus), lot 2 du CDC XP.

Ignoré sans rpg-rules voisin portant les outils `level-up/options` et `level-up/check` (cas de la CI) :
`PYTHONPATH=../rpg-rules` le lance en local.
"""
from dataclasses import replace
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

pytest.importorskip('rpg_rules.core.level_up')
from rpg_rules.api.app import create_app as rules_app
from rpg_rules.core.database import DEFAULT_DATA, build_database

from rpg_characters.api.app import create_app
from rpg_characters.core.experience import ExperienceRules
from test_api_characters import CatalogTransport, create
from test_campaign_operations import CAMPAIGN, gm
from test_creation_complete import valid_choices
from test_experience import ProgressionAccess, award, player
from test_level_up_assistant import apply, assistant, finish, step
from test_skeleton import identity  # noqa: F401 (fixture)


@pytest.fixture(scope='module')
def engine(tmp_path_factory):
    path = tmp_path_factory.mktemp('rules') / 'rules.sqlite'
    build_database(DEFAULT_DATA, path)
    with TestClient(rules_app(db_path=path, rebuild=False)) as client:
        yield client


def test_real_engine_guides_and_checks_a_level_up(identity, game_snapshot, engine):
    settings, token = identity
    access = ProgressionAccess()

    def forward(request):
        response = engine.request(request.method, request.url.path, params=dict(request.url.params),
                                  content=request.content, headers={'Content-Type': 'application/json'})
        return httpx.Response(response.status_code, content=response.content,
                              headers={'Content-Type': 'application/json'})
    rules = ExperienceRules(settings, transport=httpx.MockTransport(forward))
    access.roles['user/alice', CAMPAIGN] = 'player'
    access.roles['user/bob', CAMPAIGN] = 'gm'
    access.settings['hit_points'] = 'roll'
    app = create_app(replace(settings, mechanics_version='1.3.1'), rules_transport=CatalogTransport(game_snapshot),
                     access_gateway=access, experience_rules=rules)
    with TestClient(app) as client:
        char, _ = create(client, lambda **c: token(**{'sub': 'user/alice', **c}), game_snapshot,
                         choices=valid_choices(game_snapshot))
        path = '/api/v1/characters/' + char['id'].split('/')[-1]
        assert client.patch(path + '/campaign', headers=player(token), json={
            'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())}).status_code == 200
        award(client, gm(token), source='manual', amount=2700, reason='Grande quête')
        view = assistant(client, player(token), path).json()
        assert 'gains' in view, view
        assert [f['name'] for f in view['gains']['features']] == ['Fougue', 'Sens tactique']
        refused = step(client, player(token), path, 'features', {'weapon_mastery': ['equipment/longsword']})
        assert refused.status_code == 422  # étape non atteinte : les PV d'abord
        step(client, player(token), path, 'hit_points')
        refused = step(client, player(token), path, 'features', {'weapon_mastery': ['equipment/longsword']})
        assert refused.json()['error']['details'][0]['message'] == "Nombre d'options choisies incorrect."
        for level in (2, 3, 4):
            view = finish(client, player(token), path, {'subclass': {'subclass_ref': 'subclass/champion'}})
            done = apply(client, player(token), path, view)
            assert done.status_code == 200, done.text
        final = done.json()['data']['progression']
        assert final['subclasses'] == {'class/fighter': 'subclass/champion'} and len(final['class_levels']) == 4
        assert set(final['hit_point_rolls']) == {'1', '2', '3'}
