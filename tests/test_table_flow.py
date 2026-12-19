"""FP-6/7/8 : propositions MJ confirmées par le joueur, informations d'histoire, jets de d20."""
from uuid import uuid4

from sqlmodel import Session, select

from rpg_characters.core.checks import CHECK_RULES_SHA256, SKILL_ABILITIES, check_rules_digest
from rpg_characters.core.history import Revision
from rpg_characters.core.state_history import ItemAudit
from rpg_characters.core.table_flow import Proposal, d20_total
from test_api_characters import headers
from test_campaign_operations import CAMPAIGN, attached, game_api, gm
from test_mcp_server import tool, payload
from test_skeleton import identity


def started(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    response = client.post(path + '/state', headers=owner, json={
        'kind': 'initialize', 'expected_version': 2, 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    return client, token, store, access, snapshot, char, path, owner


def propose(client, path, who, change, operation_id=None, message='Le gobelin te frappe.'):
    return client.post(path + '/proposals', headers=who, json={
        'operation_id': operation_id or str(uuid4()), 'change': change, 'message': message})


def decide(client, path, who, proposal, decision, version=None, operation_id=None):
    body = {'operation_id': operation_id or str(uuid4()), 'decision': decision}
    if version is not None:
        body['expected_version'] = version
    return client.post(path + '/proposals/' + proposal['id'].split('/')[-1] + '/decision', headers=who, json=body)


def sheet(client, path, who):
    return client.get(path, headers=who).json()


def test_gm_proposal_accepted_once_and_replayed_without_double_application(game_api):
    client, token, store, access, snapshot, char, path, owner = started(game_api)
    before = sheet(client, path, owner)
    operation = str(uuid4())
    created = propose(client, path, gm(token), {'kind': 'damage', 'amount': 3}, operation)
    assert created.status_code == 201, created.text
    proposal = created.json()
    assert proposal['status'] == 'pending' and proposal['proposer_source'] == 'human_gm'
    # Idempotent creation; a different payload under the same operation conflicts.
    assert propose(client, path, gm(token), {'kind': 'damage', 'amount': 3}, operation).json() == proposal
    assert propose(client, path, gm(token), {'kind': 'damage', 'amount': 4}, operation).status_code == 409
    assert sheet(client, path, owner)['version'] == before['version']
    listed = client.get(path + '/proposals', headers=owner, params={'status': 'pending'}).json()
    assert [item['id'] for item in listed['items']] == [proposal['id']]

    decision = str(uuid4())
    accepted = decide(client, path, owner, proposal, 'accept', before['version'], decision)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['status'] == 'applied'
    assert accepted.json()['applied_version'] == before['version'] + 1
    after = sheet(client, path, owner)
    assert after['state']['hp_current'] == before['state']['hp_current'] - 3
    # Same decision replayed: same answer, nothing applied twice.
    assert decide(client, path, owner, proposal, 'accept', before['version'], decision).json() == accepted.json()
    assert sheet(client, path, owner) == after
    # Any other decision on a closed proposal is refused.
    assert decide(client, path, owner, proposal, 'already_done').status_code == 409
    assert decide(client, path, owner, proposal, 'accept', after['version']).status_code == 409
    assert sheet(client, path, owner) == after
    with Session(store.engine) as session:
        rows = session.exec(select(Revision).where(Revision.character_id == char['id'])).all()
        assert [row.kind for row in rows][-1] == 'state:damage'
        assert rows[-1].actor_sub == 'user/alice'


def test_already_done_closes_without_applying_after_player_changed_sheet(game_api):
    client, token, store, access, snapshot, char, path, owner = started(game_api)
    proposal = propose(client, path, gm(token, 'service/table', 'service'), {'kind': 'heal', 'amount': 2}).json()
    assert proposal['proposer_source'] == 'agent'
    hurt = client.post(path + '/state', headers=owner, json={
        'kind': 'damage', 'amount': 5, 'expected_version': 3, 'operation_id': str(uuid4())})
    assert hurt.status_code == 200, hurt.text
    healed = client.post(path + '/state', headers=owner, json={
        'kind': 'heal', 'amount': 2, 'expected_version': 4, 'operation_id': str(uuid4())})
    assert healed.status_code == 200, healed.text
    before = sheet(client, path, owner)
    operation = str(uuid4())
    done = decide(client, path, owner, proposal, 'already_done', operation_id=operation)
    assert done.status_code == 200, done.text
    assert done.json()['status'] == 'already_done' and done.json()['applied_version'] is None
    assert decide(client, path, owner, proposal, 'already_done', operation_id=operation).json() == done.json()
    assert decide(client, path, owner, proposal, 'accept', before['version']).status_code == 409
    assert sheet(client, path, owner) == before


def test_stale_or_invalid_accept_keeps_proposal_pending(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    proposal = propose(client, path, gm(token), {'kind': 'damage', 'amount': 1}).json()
    # State not initialised yet: refused, nothing closed.
    assert decide(client, path, owner, proposal, 'accept', 2).status_code == 422
    client.post(path + '/state', headers=owner, json={
        'kind': 'initialize', 'expected_version': 2, 'operation_id': str(uuid4())})
    assert decide(client, path, owner, proposal, 'accept', 2).status_code == 409
    assert decide(client, path, owner, proposal, 'accept').status_code == 422  # version required
    with Session(store.engine) as session:
        assert session.get(Proposal, proposal['id']).status == 'pending'
    assert decide(client, path, owner, proposal, 'accept', 3).json()['status'] == 'applied'


def test_item_given_by_gm_reaches_inventory_only_after_confirmation(game_api):
    client, token, store, access, snapshot, char, path, owner = started(game_api)
    direct = client.post(path + '/state', headers=owner, json={
        'kind': 'add_item', 'ref': 'equipment/dagger', 'quantity': 1, 'expected_version': 3, 'operation_id': str(uuid4())})
    assert direct.status_code == 422
    assert propose(client, path, gm(token), {'kind': 'add_item', 'ref': 'equipment/unknown-thing', 'quantity': 1}).status_code == 201
    proposal = propose(client, path, gm(token), {'kind': 'add_item', 'ref': 'equipment/dagger', 'quantity': 2},
                       message='Tu trouves deux dagues.').json()
    assert not any(item['ref'] == 'equipment/dagger' and item['quantity'] >= 2
                   for item in sheet(client, path, owner)['state']['inventory'])
    accepted = decide(client, path, owner, proposal, 'accept', 3)
    assert accepted.status_code == 200, accepted.text
    items = {item['ref']: item['quantity'] for item in sheet(client, path, owner)['state']['inventory']}
    assert items['equipment/dagger'] >= 2
    # Campaign inventory stays audited (NAS task 16): the accepted proposal is the audit reason.
    with Session(store.engine) as session:
        audits = session.exec(select(ItemAudit).where(ItemAudit.character_id == char['id'])).all()
        assert [row.reason for row in audits] == [proposal['id']]
        assert audits[0].version == accepted.json()['applied_version'] and audits[0].service is None
    # The direct inventory routes still refuse the owner on a campaign sheet.
    assert client.post(path + '/inventory/operations', headers=owner, json={
        'kind': 'add_item', 'ref': 'equipment/dagger', 'quantity': 1, 'expected_version': 4,
        'operation_id': str(uuid4())}).status_code == 422


def test_proposal_permissions(game_api):
    client, token, store, access, snapshot, char, path, owner = started(game_api)
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    for who in (owner, carol):
        assert propose(client, path, who, {'kind': 'heal', 'amount': 1}).status_code in (403, 404)
    for change in ({'kind': 'initialize'}, {'kind': 'short_rest'}, {'kind': 'damage', 'amount': 0},
                   {'kind': 'damage', 'amount': 1, 'expected_version': 3}, {'kind': 'equip', 'ref': 'x', 'equipped': True}):
        assert propose(client, path, gm(token), change).status_code == 422, change
    proposal = propose(client, path, gm(token), {'kind': 'heal', 'amount': 1}).json()
    assert decide(client, path, gm(token), proposal, 'reject').status_code == 403
    assert decide(client, path, carol, proposal, 'reject').status_code in (403, 404)
    assert client.get(path + '/proposals', headers=carol).status_code == 403
    assert client.get(path + '/proposals', headers=gm(token)).json()['total'] == 1
    rejected = decide(client, path, owner, proposal, 'reject')
    assert rejected.json()['status'] == 'rejected'
    access.roles.pop(('user/bob', CAMPAIGN))
    assert propose(client, path, gm(token), {'kind': 'heal', 'amount': 1}).status_code in (403, 404)


def test_mcp_gm_proposes_and_player_decides(game_api):
    client, token, store, access, snapshot, char, path, owner = started(game_api)
    ident = path.split('/')[-1]
    machine = gm(token, 'service/table', 'service')
    made = tool(client, 'propose_change', {'ident': ident, 'operation_id': str(uuid4()),
                                           'change': {'kind': 'temporary_hp', 'amount': 4}}, machine)
    assert not made['isError'], made
    proposal = payload(made)
    listed = payload(tool(client, 'list_proposals', {'ident': ident, 'status': 'pending'}, owner))
    assert listed['total'] == 1
    decided = tool(client, 'decide_proposal', {'ident': ident, 'proposal': proposal['id'].split('/')[-1],
                                               'decision': 'accept', 'expected_version': 3,
                                               'operation_id': str(uuid4())}, owner)
    assert payload(decided)['status'] == 'applied'
    assert sheet(client, path, owner)['state']['hp_temporary'] == 4


def test_gm_notes_private_and_party(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    operation = str(uuid4())
    secret = {'operation_id': operation, 'title': 'Ton père', 'body': 'Il est vivant.', 'visibility': 'private'}
    created = client.post(path + '/notes', headers=gm(token), json=secret)
    assert created.status_code == 201, created.text
    assert client.post(path + '/notes', headers=gm(token), json=secret).json() == created.json()
    assert client.post(path + '/notes', headers=gm(token), json={**secret, 'body': 'Autre'}).status_code == 409
    shared = {'operation_id': str(uuid4()), 'title': 'La ville', 'body': 'Tout le monde connaît Brume.', 'visibility': 'party'}
    assert client.post(path + '/notes', headers=gm(token), json=shared).status_code == 201
    assert client.post(path + '/notes', headers=owner, json={**shared, 'operation_id': str(uuid4())}).status_code in (403, 404)
    mine = client.get(path + '/notes', headers=owner).json()
    assert [note['visibility'] for note in mine['items']] == ['private', 'party']
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    theirs = client.get(path + '/notes', headers=carol).json()
    assert [note['title'] for note in theirs['items']] == ['La ville'] and theirs['total'] == 1
    ident = path.split('/')[-1]
    made = tool(client, 'add_character_note', {'ident': ident, 'operation_id': str(uuid4()), 'title': 'Rêve',
                                               'body': 'Une tour noire.'}, gm(token, 'service/table', 'service'))
    assert payload(made)['visibility'] == 'private'
    assert payload(tool(client, 'list_character_notes', {'ident': ident}, owner))['total'] == 3


def expected_bonus(snapshot, char, check):
    rules = snapshot['data']['mechanics']['rules']
    progression = char['data']['progression']
    kind, _, name = check.partition('/')
    ability = SKILL_ABILITIES[name] if kind == 'skill' else name
    bonus = rules['ability_modifiers'][str(progression['abilities'][ability])]
    if kind == 'skill' and name in progression['skill_proficiencies']:
        bonus += rules['proficiency_by_level']['1']
    return bonus


def test_skill_modifier_and_both_dice_modes(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    skills = char['data']['progression']['skill_proficiencies']
    untrained = next(name for name in SKILL_ABILITIES if name not in skills)
    for check in ('skill/' + skills[0], 'skill/' + untrained, 'ability/wisdom'):
        body = client.get(path + '/check-bonus', headers=owner, params={'check': check}).json()
        assert body['bonus'] == expected_bonus(snapshot, char, check), (check, body)
    assert client.get(path + '/check-bonus', headers=owner, params={'check': 'skill/luck'}).json()['unavailable'] == 'unknown_check'

    check = 'skill/' + skills[0]
    modifier = expected_bonus(snapshot, char, check)
    manual = client.post(path + '/rolls', headers=owner, json={
        'operation_id': str(uuid4()), 'check': check, 'mode': 'manual', 'natural': 12})
    assert manual.status_code == 201, manual.text
    assert manual.json()['total'] == 12 + modifier and manual.json()['modifier'] == modifier
    operation = str(uuid4())
    auto = client.post(path + '/rolls', headers=owner, json={'operation_id': operation, 'check': check, 'mode': 'auto'})
    assert auto.status_code == 201, auto.text
    result = auto.json()
    assert 1 <= result['natural'] <= 20 and result['total'] == result['natural'] + modifier
    # A retry never rerolls; a different request under the same id conflicts.
    assert client.post(path + '/rolls', headers=owner, json={'operation_id': operation, 'check': check, 'mode': 'auto'}).json() == result
    assert client.post(path + '/rolls', headers=owner, json={'operation_id': operation, 'check': 'ability/wisdom', 'mode': 'auto'}).status_code == 409
    for bad in ({'mode': 'manual'}, {'mode': 'auto', 'natural': 4}, {'mode': 'manual', 'natural': 21}, {'mode': 'manual', 'natural': 0}):
        assert client.post(path + '/rolls', headers=owner, json={'operation_id': str(uuid4()), 'check': check, **bad}).status_code == 422, bad
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    assert client.post(path + '/rolls', headers=carol, json={'operation_id': str(uuid4()), 'check': check, 'mode': 'auto'}).status_code == 403
    gm_roll = client.post(path + '/rolls', headers=gm(token), json={'operation_id': str(uuid4()), 'check': check, 'mode': 'manual', 'natural': 20})
    assert gm_roll.json()['total'] == 20 + modifier and 'crit' not in gm_roll.json()
    mcp = tool(client, 'roll_check', {'ident': path.split('/')[-1], 'check': check, 'mode': 'manual', 'natural': 1,
                                      'operation_id': str(uuid4())}, owner)
    assert payload(mcp)['dice'] == [1] and payload(mcp)['total'] == 1 + modifier


def test_modifier_arithmetic_and_pinned_skill_table():
    # A check never crits (SRD 5.2.1): a natural 20 or 1 is just its total.
    assert d20_total(20, 5) == {'natural': 20, 'modifier': 5, 'total': 25}
    assert d20_total(1, -1) == {'natural': 1, 'modifier': -1, 'total': 0}
    assert len(SKILL_ABILITIES) == 18 and check_rules_digest() == CHECK_RULES_SHA256
    assert check_rules_digest({**SKILL_ABILITIES, 'stealth': 'wisdom'}) != CHECK_RULES_SHA256
