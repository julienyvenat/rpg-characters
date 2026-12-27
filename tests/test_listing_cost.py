"""Coût d'une liste de personnages pour un compte présent dans beaucoup de campagnes.

En préprod, 200 fiches dans 84 campagnes prenaient 25 à 37 s : une vérification hub par fiche, et le catalogue de règles
relu et validé deux fois par fiche. Une vérification par campagne et un catalogue par version suffisent, avec les mêmes
règles d'accès."""
from threading import Lock
from time import sleep
from uuid import uuid4

import pytest
from sqlmodel import Session

from rpg_characters.core import combat, repository as module
from rpg_characters.core.access import DependencyUnavailable
from rpg_characters.core.character import Character
from test_api_characters import api, create, headers  # noqa: F401
from test_skeleton import identity  # noqa: F401


class Membership:
    """Rôle courant par campagne ; relève chaque vérification et le nombre de vérifications simultanées."""

    def __init__(self, roles):
        self.roles, self.calls, self.running, self.peak, self.lock = roles, [], 0, 0, Lock()

    def __call__(self, principal, campaign, request_id):
        with self.lock:
            self.calls.append((principal['sub'], campaign, request_id))
            self.running += 1
            self.peak = max(self.peak, self.running)
        sleep(0.01)
        with self.lock:
            self.running -= 1
        role = self.roles.get(campaign)
        if isinstance(role, Exception):
            raise role
        return role


@pytest.fixture
def crowd(api, monkeypatch):  # noqa: F811
    """30 fiches de la même personne, trois par campagne, et une hors campagne."""
    client, token, store, access, snapshot = api
    first, _ = create(client, token, snapshot)
    repository = client.app.state.characters
    refs = [f'campaign/c{n}' for n in range(10)]
    with Session(repository.engine) as session:
        source = session.get(Character, first['id'])
        values = {key: getattr(source, key) for key in type(source).model_fields}
        for ref in refs:
            for _ in range(3):
                session.add(Character(**values | {'id': 'character/' + str(uuid4()), 'campaign_ref': ref}))
        session.commit()

    def listing(roles, claims=None, **params):
        membership = Membership(roles)
        monkeypatch.setattr(repository.access, 'check', membership)
        auth = headers(token, campaigns=claims or {ref: 'player' for ref in refs})
        return client.get('/api/v1/characters', headers=auth, params={'limit': 200, **params}), membership
    return client, token, refs, listing, first


def test_one_check_per_campaign_a_few_at_a_time_under_the_request_id(crowd):
    _, _, refs, listing, _ = crowd
    response, membership = listing({ref: 'player' for ref in refs})
    assert response.status_code == 200 and response.json()['total'] == 31
    assert sorted(call[1] for call in membership.calls) == refs
    assert 1 < membership.peak <= module.MEMBERSHIP_CHECKS
    assert len({call[2] for call in membership.calls}) == 1


def test_a_left_campaign_or_a_changed_role_hides_only_its_sheets(crowd):
    _, _, refs, listing, first = crowd
    roles = {ref: 'player' for ref in refs} | {refs[0]: None, refs[1]: 'gm'}
    body = listing(roles)[0].json()
    assert body['total'] == 1 + 3 * 8
    assert {item['campaign_ref'] for item in body['items']} == {None, *refs[2:]}
    # Une campagne absente du jeton n'est ni montrée (hors fiches à soi) ni demandée au hub.
    response, membership = listing({ref: 'player' for ref in refs}, claims={refs[2]: 'player'})
    assert [call[1] for call in membership.calls] == [refs[2]]
    assert {item['campaign_ref'] for item in response.json()['items']} == {None, refs[2]}


def test_one_unavailable_check_refuses_the_whole_listing(crowd):
    _, _, refs, listing, _ = crowd
    response, _ = listing({ref: 'player' for ref in refs} | {refs[4]: DependencyUnavailable()})
    assert response.status_code == 503 and 'items' not in response.json()


def test_the_catalogue_is_read_once_and_each_sheet_is_unchanged(crowd, monkeypatch):
    client, token, refs, listing, first = crowd
    repository = client.app.state.characters
    reads, original, validations, validate = [], repository.combat_catalog, [], module.validate_snapshot
    monkeypatch.setattr(repository, 'combat_catalog', lambda character: reads.append(1) or original(character))
    monkeypatch.setattr(module, 'validate_snapshot', lambda *a, **k: validations.append(1) or validate(*a, **k))
    monkeypatch.setattr(combat, 'validate_snapshot', lambda *a, **k: validations.append(1) or validate(*a, **k))
    body = listing({ref: 'player' for ref in refs})[0].json()
    assert len(reads) == len(validations) == 1
    auth = headers(token, campaigns={ref: 'player' for ref in refs})
    for item in body['items'][:4]:
        assert item['combat']['initiative_bonus'] is not None
        assert client.get('/api/v1/characters/' + item['id'].split('/')[1], headers=auth).json() == item
