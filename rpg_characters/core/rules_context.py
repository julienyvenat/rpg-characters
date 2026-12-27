"""Sheet context for the rules engine (CDC moteur de règles, lot 9, RM-2 and RM-14 to RM-16).

rpg-rules resolves actions without memory: the table sends, with every request, the
creature extract of each character involved. This module builds that extract from
the server-owned sheet. Apart from the armour class (armor.py), it computes no game rule: identifiers come from the pinned
mechanics catalogue and from the rules engine's resolution catalogue, and the engine
derives the save DC, the attack bonus and the real cost itself. Fields the adapter
cannot map are listed in `unavailable` instead of being approximated.
"""
from copy import deepcopy
import hashlib
import json
from time import time
from uuid import UUID, uuid4

from sqlmodel import Session

from .mechanics import validate_snapshot
from .observability import current_request_id
from .rules import CachedRules, RulesError, encode

RESOLUTION_LIMIT = 2 * 1024 * 1024


def _valid_resolution(payload, edition):
    data = payload.get('data') if isinstance(payload, dict) else None
    if (not isinstance(data, dict) or data.get('edition_id') != edition or not isinstance(data.get('version'), str)
            or not isinstance(data.get('sha256'), str) or not isinstance(data.get('abilities'), list)
            or not isinstance(data.get('labels'), dict) or not payload.get('license') or not payload.get('attribution')):
        raise RulesError()
    return payload


def get_resolution(client, edition, *, request_id=None):
    """Resolution catalogue of the edition (abilities and their labels), cached like other rules reads."""
    try:
        rid = str(UUID(request_id or current_request_id()))
    except (ValueError, TypeError, AttributeError):
        rid = str(uuid4())
    key = hashlib.sha256(encode([client.settings.rules_origin, edition, 'en', 'resolution'])).hexdigest()
    with Session(client.engine) as session:
        cached = session.get(CachedRules, key)
        if cached and time() < cached.expires:
            raw = cached.payload.encode()
            if hashlib.sha256(raw).hexdigest() == cached.sha256:
                try:
                    return _valid_resolution(json.loads(raw), edition)
                except (ValueError, RulesError):
                    pass
    payload = _valid_resolution(client.transport.fetch(edition, 'en', 'resolution', None, None, rid), edition)
    raw = encode(payload, RESOLUTION_LIMIT)
    with Session(client.engine) as session:
        record = session.get(CachedRules, key) or CachedRules(key=key, edition_id=edition, lang='en', payload='', sha256='', expires=0)
        record.payload, record.sha256 = raw.decode(), hashlib.sha256(raw).hexdigest()
        record.expires = time() + client.settings.cache_ttl
        session.add(record)
        session.commit()
    return json.loads(raw)


def ability_ids(mechanics_abilities, resolution):
    """Sheet ability name → engine ability id, matched on the engine's English labels."""
    labels = resolution['data']['labels']
    by_label = {}
    for ident in resolution['data']['abilities']:
        # The catalogue is read in English: labels are projected strings (older shapes keep `{en, fr}`).
        label = labels.get(ident)
        label = label.get('en') if isinstance(label, dict) else label
        if isinstance(label, str):
            by_label[label.strip().lower()] = ident
    mapping = {name: by_label.get(name.replace('_', ' ').lower()) for name in mechanics_abilities}
    return mapping if all(mapping.values()) else None


def _item(slot, entities):
    ident = slot['ref'] + ('#' + slot['instance_id'] if slot.get('instance_id') else '')
    value = {'id': ident, 'quantity': slot['quantity']}
    codex = slot.get('codex_item') or {}
    rules_ref = slot['ref']
    if slot['ref'].startswith('codex:item/'):
        rules_ref = (codex.get('rules_ref') or '').removeprefix('rules:') or None
        if isinstance(codex.get('name'), str):
            value['name'] = codex['name'][:200]
    if rules_ref:
        value['ref'] = rules_ref
        value.setdefault('name', rules_ref.split('/')[-1].replace('-', ' ').replace('_', ' '))
        cost = (entities.get(rules_ref, {}).get('data') or {}).get('cost')
        if isinstance(cost, dict) and type(cost.get('cp')) is int:
            value['value_gp'] = cost['cp'] / 100
    return value


def rules_context(character, snapshot, resolution):
    """Creature extract of the contract (docs/resolution-contract.md, « Lancer un sort »)."""
    envelope = validate_snapshot(snapshot, character.edition_id, snapshot.get('lang', 'en'),
                                 version=character.adapter_version)
    catalog = envelope['data']
    rules, entities = catalog['mechanics']['rules'], catalog['mechanics']['entities']
    value = {
        'schema_version': '1', 'character_id': character.id, 'character_version': character.version,
        'edition_id': character.edition_id,
        'catalog': {'mechanics': {key: catalog[key] for key in ('version', 'sha256')},
                    'resolution': {key: resolution['data'][key] for key in ('version', 'sha256')}},
        'creature': {'kind': 'character', 'name': character.name}, 'unavailable': {},
        'sources': {'license': envelope['license'], 'attribution': envelope['attribution']},
    }
    creature, unavailable = value['creature'], value['unavailable']
    data, derived, state = character.data, character.derived or {}, character.state or {}
    if 'progression' not in data:
        unavailable['creature'] = 'unsupported_character_adapter'
        return value
    progression = data['progression']
    mapping = ability_ids(rules['abilities'], resolution)
    if mapping is None:
        unavailable['abilities'] = 'ability_labels_mismatch'
    else:
        creature['abilities'] = {mapping[name]: progression['abilities'][name] for name in rules['abilities']}
        first = progression['class_levels'][0]
        # Same reading as checks.py: saving throw proficiencies come from the starting class.
        creature['save_proficiencies'] = [mapping[name] for name in entities[first]['data']['saving_throws'] if name in mapping]
    if type(derived.get('proficiency_bonus')) is int:
        creature['proficiency_bonus'] = derived['proficiency_bonus']
    else:
        unavailable['proficiency_bonus'] = 'missing_progression_summary'
    creature['skill_proficiencies'] = sorted(progression.get('skill_proficiencies', []))
    creature['skill_expertise'] = sorted(progression.get('expertise', []))
    if type(derived.get('total_level')) is int:
        creature['level'] = derived['total_level']
    # Species, for the carrying capacity (CDC Butin, BU-10: a Goliath counts one size larger).
    if isinstance(progression.get('species_ref'), str):
        creature['species'] = progression['species_ref']
    # Darkvision of the species, as the engine's catalogue gives it (CDC Murs, portes, vision et éclairage, MV-15).
    darkvision = ((resolution['data'].get('light') or {}).get('species_darkvision_ft') or {}).get(progression.get('species_ref'))
    if type(darkvision) is int:
        creature['darkvision_ft'] = darkvision
    # Passive Perception (SRD glossary: 10 + the Perception check bonus), for secret doors (MV-23).
    from .checks import check_bonus
    try:
        perception = check_bonus(character, snapshot, 'skill/perception', envelope=envelope)['bonus']
    except (ValueError, KeyError):
        perception = None
    if type(perception) is int:
        creature['passive_perception'] = 10 + perception
    creature['classes'] = [{'class': ref, 'level': progression['class_levels'].count(ref)}
                           for ref in sorted(set(progression['class_levels']))]
    maxima, remaining = derived.get('spell_slots') or [0] * 9, state.get('spell_slots') or [0] * 9
    creature['spell_slots'] = {str(level + 1): remaining[level] for level in range(9) if maxima[level] > 0}
    pact = derived.get('pact_magic')
    if pact:
        creature['pact_slots'] = {'remaining': state.get('pact_slots', 0), 'level': pact['level']}
    creature['invocations'] = sorted('invocation/' + instance['ref'] for cls in progression['classes'].values()
                                     for instance in cls.get('invocations', []))
    from .progression_transition import _prepared_spells
    creature['prepared_spells'] = _prepared_spells(progression)
    if state:
        creature['inventory'] = [_item(slot, entities) for slot in state.get('inventory', [])]
        if type(derived.get('hit_points')) is int and derived['hit_points'] >= 1:
            creature['hit_points'] = {'current': state['hp_current'], 'max': derived['hit_points'],
                                      'temp': state.get('hp_temporary', 0)}
    else:
        unavailable['state'] = 'game_state_not_initialized'
    # Armour class: what an attack roll against this character has to beat (YVE-325).
    from .armor import armor_class
    armor, reason = armor_class(progression, state, rules, entities)
    if armor is None:
        unavailable['armor_class'] = reason
    else:
        creature['armor_class'] = armor
    # Conditions, concentration, free hands and position are held by the table (RM-2).
    return deepcopy(value)


def inventory_weight(character, snapshot):
    """Weight in pounds of the sheet's own inventory, from the pinned catalogue (CDC Butin, BU-10); unknown weights
    count for nothing."""
    entities = snapshot['data']['mechanics']['entities']
    total = 0
    for slot in (character.state or {}).get('inventory', []):
        ref = slot['ref']
        if ref.startswith('codex:item/'):
            ref = ((slot.get('codex_item') or {}).get('rules_ref') or '').removeprefix('rules:')
        weight = (entities.get(ref, {}).get('data') or {}).get('weight_lb')
        if isinstance(weight, (int, float)):
            total += weight * slot['quantity']
    return round(total, 2)


def inventory_slot(state, item_id):
    """Inventory slot designated by a context item id (`ref` or `ref#instance`)."""
    ref, _, instance = item_id.partition('#')
    return next((slot for slot in state.get('inventory', [])
                 if slot['ref'] == ref and (slot.get('instance_id') or '') == instance), None)
