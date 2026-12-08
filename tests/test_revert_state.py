"""Garde-fous de table, lot 3 (GF-14) : « Annuler le dernier tour » remet l'état de jeu d'une fiche à une version passée."""
from uuid import uuid4

from test_api_characters import headers
from test_campaign_operations import CAMPAIGN, attached, game_api, gm, rest_body  # noqa: F401  (fixture)
from test_skeleton import identity  # noqa: F401  (fixture)


def operate(client, path, who, kind, version, **fields):
    return client.post(path + '/state', headers=who, json={
        'kind': kind, 'expected_version': version, 'operation_id': str(uuid4()), **fields})


def condition_of(snapshot):
    return next(ref for ref, entity in snapshot['data']['mechanics']['entities'].items() if entity['type'] == 'condition')


def played(game_api):
    """Fiche de campagne initialisée (version 3), puis un tour : dégâts, PV temporaires, état, épuisement (version 7)."""
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    init = operate(client, path, owner, 'initialize', 2)
    assert init.status_code == 200, init.text
    before = init.json()
    table = gm(token, 'service/table', 'service')
    for version, (kind, fields) in enumerate((('damage', {'amount': 4}), ('temporary_hp', {'amount': 5}),
                                              ('add_condition', {'ref': condition_of(snapshot)}),
                                              ('exhaustion', {'delta': 1})), start=3):
        response = operate(client, path, table, kind, version, **fields)
        assert response.status_code == 200, response.text
    return client, token, path, owner, table, before


def test_gm_and_table_revert_the_game_state_to_a_past_version(game_api):
    client, token, path, owner, table, before = played(game_api)
    after = client.get(path, headers=owner).json()
    assert after['version'] == 7 and after['state'] != before['state']
    body = {'kind': 'revert_state', 'target_version': 3, 'expected_version': 7, 'operation_id': str(uuid4())}
    reverted = client.post(path + '/state', headers=table, json=body)
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()['version'] == 8 and reverted.json()['state'] == before['state']
    assert client.post(path + '/state', headers=table, json=body).json() == reverted.json()  # même reçu au rejeu
    # Le journal reste valide : la fiche se relit et la partie continue (le MJ humain aussi peut revenir en arrière).
    assert client.get(path, headers=owner).json()['state'] == before['state']
    assert operate(client, path, table, 'damage', 8, amount=2).status_code == 200
    again = operate(client, path, gm(token), 'revert_state', 9, target_version=8)
    assert again.status_code == 200, again.text
    assert again.json()['state'] == before['state']


def test_a_player_never_reverts_a_sheet(game_api):
    client, token, path, owner, table, _ = played(game_api)
    for denied in (owner, headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})):
        response = operate(client, path, denied, 'revert_state', 7, target_version=3)
        assert response.status_code in (403, 404), response.text
    assert client.get(path, headers=owner).json()['version'] == 7


def test_revert_refuses_what_it_cannot_restore_exactly(game_api):
    client, token, path, owner, table, before = played(game_api)
    for target in (7, 8, 2, 0):  # pas dans le passé, ou avant l'initialisation de l'état
        assert operate(client, path, table, 'revert_state', 7, target_version=target).status_code == 422
    rest = client.post(path + '/rest', headers=gm(token), json=rest_body(7, 'long', hp=before['state']['hp_current'] - 4))
    assert rest.status_code == 200, rest.text
    # Un repos (reçu serveur) ne s'annule pas par ce chemin : rien n'est modifié.
    assert operate(client, path, table, 'revert_state', 8, target_version=3).status_code == 422
    assert client.get(path, headers=owner).json()['version'] == 8


def test_a_metadata_edit_during_the_turn_does_not_block_the_revert(game_api):
    client, token, path, owner, table, before = played(game_api)
    edit = client.patch(path, headers=owner, json={'description': 'Un nouveau carnet.', 'expected_version': 7,
                                                  'operation_id': str(uuid4())})
    assert edit.status_code == 200, edit.text
    reverted = operate(client, path, table, 'revert_state', 8, target_version=3)
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()['state'] == before['state']
    assert client.get(path, headers=owner).json()['description'] == 'Un nouveau carnet.'
