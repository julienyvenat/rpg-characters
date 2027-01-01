"""Bounded game counters over pinned progression; no combat effect execution."""
from copy import deepcopy
from typing import Literal, Annotated
from uuid import UUID

from pydantic import Field, StrictBool, TypeAdapter, model_validator, model_serializer

from .character import StrictModel, UnsupportedMechanics
from .history import Mutation
from .mechanics import GAME_VERSION
from .game_rules import active_resources, resource_recovery, validate_rest, heal_hit_die, exhaustion_effects

Count = Annotated[int, Field(ge=0, le=1000000)]
Positive = Annotated[int, Field(ge=1, le=1000000)]
Reference = Annotated[str, Field(min_length=1, max_length=128)]


class CodexItemSnapshot(StrictModel):
    id: str = Field(pattern=r'^item/[a-z0-9]+(?:[-_][a-z0-9]+)*$')
    universe_id: str = Field(pattern=r'^universe/[a-z0-9]+(?:[-_][a-z0-9]+)*$')
    category: str = Field(min_length=1, max_length=100)
    rules_ref: str | None = Field(default=None, pattern=r'^rules:(equipment|magic_item)/[a-z0-9]+(?:[-_][a-z0-9]+)*$')


class GameItem(StrictModel):
    ref: Reference
    quantity: Positive
    equipped: bool = False
    binding: Literal['free', 'quest', 'bound'] = 'free'
    instance_id: str | None = Field(default=None, max_length=36)
    codex_item: CodexItemSnapshot | None = None

    @model_validator(mode='after')
    def identity(self):
        if self.binding != 'free' and (self.instance_id is None or self.quantity != 1):
            raise ValueError('A marked item must have one instance')
        if self.instance_id is not None and self.quantity != 1:
            raise ValueError('An item instance has quantity one')
        if self.instance_id is not None and self.instance_id != str(UUID(self.instance_id)):
            raise ValueError('Invalid instance identifier')
        if self.ref.startswith('codex:item/'):
            if self.codex_item is None or self.codex_item.id != self.ref.removeprefix('codex:'):
                raise ValueError('Missing codex item snapshot')
        elif self.codex_item is not None:
            raise ValueError('Unexpected codex item snapshot')
        return self

    @model_serializer(mode='wrap')
    def compact_legacy(self, handler):
        value = handler(self)
        if value['binding'] == 'free':
            value.pop('binding')
        if value['instance_id'] is None:
            value.pop('instance_id')
        if value['codex_item'] is None:
            value.pop('codex_item')
        return value


class GameAbility(StrictModel):
    ref: Reference
    source: Literal['rules', 'codex']
    granted_by: str = Field(min_length=5, max_length=128)
    max_uses: int | None = Field(default=None, ge=1, le=1000)
    recharge: Literal['short_rest', 'long_rest', 'none'] | None = None
    spent: Count = 0

    @model_validator(mode='after')
    def valid_usage(self):
        if (self.max_uses is None) != (self.recharge is None):
            raise ValueError('Incomplete ability usage')
        return self


class SpentCounters(StrictModel):
    hp_damage: Count = 0
    hit_dice: dict[str, Count] = Field(default_factory=dict, max_length=4)
    spell_slots: list[Count] = Field(default_factory=lambda: [0]*9, min_length=9, max_length=9)
    pact_slots: Count = 0
    class_resources: dict[Reference, Count] = Field(default_factory=dict, max_length=128)

    @model_validator(mode='after')
    def known_dice(self):
        if not set(self.hit_dice) <= {'6', '8', '10', '12'}:
            raise ValueError('Unknown spent hit die pool')
        return self


class GameState(StrictModel):
    schema_version: Literal['1', '2', '3'] = '1'
    spent: SpentCounters | None = None
    hp_current: Count
    hp_temporary: Count = 0
    hit_dice: dict[str, Count] = Field(max_length=20)
    spell_slots: list[Count] = Field(min_length=9, max_length=9)
    pact_slots: Count = 0
    conditions: list[Reference] = Field(default_factory=list, max_length=50)
    exhaustion: Count = 0
    class_resources: dict[Reference, Count] = Field(default_factory=dict, max_length=128)
    inventory: list[GameItem] = Field(default_factory=list, max_length=200)
    abilities: list[GameAbility] = Field(default_factory=list, max_length=128)
    ability_debts: dict[Reference, Count] = Field(default_factory=dict, max_length=128)

    @model_serializer(mode='wrap')
    def preserve_legacy_format(self, handler):
        value = handler(self)
        if self.schema_version == '1':
            value.pop('spent', None)
        if self.schema_version in ('1', '2'):
            value.pop('abilities', None)
            value.pop('ability_debts', None)
        return value

    @model_validator(mode='after')
    def distinct(self):
        if (self.schema_version in ('2', '3')) != (self.spent is not None):
            raise ValueError('Invalid versioned spent counters')
        if type(self.exhaustion) is not int:
            raise ValueError('Invalid exhaustion')
        for refs in (self.conditions, [(item.ref, item.instance_id) for item in self.inventory],
                     [ability.ref for ability in self.abilities]):
            if len(refs) != len(set(refs)):
                raise ValueError('Duplicate state reference')
        if self.schema_version != '3' and (self.abilities or self.ability_debts):
            raise ValueError('Abilities require schema 3')
        if any(self.ability_debts.get(ability.ref, 0) != ability.spent for ability in self.abilities):
            raise ValueError('Ability debt mismatch')
        return self


class Initialize(Mutation):
    kind: Literal['initialize']
    # YVE-537: wear the starting armour and shield the class is trained in. Journaled with the request and replayed from
    # it, so sheets initialized before this field keep their state; absent from the stored request when not asked.
    wear_armor: StrictBool = False

    @model_serializer(mode='wrap')
    def _without_default(self, handler):
        value = handler(self)
        if not value.get('wear_armor'):
            value.pop('wear_armor', None)
        return value


class AmountOperation(Mutation):
    kind: Literal['damage', 'heal', 'temporary_hp']
    amount: Positive


class SlotOperation(Mutation):
    kind: Literal['spend_slot']
    pool: Literal['spellcasting', 'pact']
    level: int = Field(ge=1, le=9)


class ConditionOperation(Mutation):
    kind: Literal['add_condition', 'remove_condition']
    ref: Reference


class InventoryOperation(Mutation):
    kind: Literal['add_item', 'remove_item']
    ref: Reference
    quantity: Positive


class ConsumeItemOperation(Mutation):
    """Item consumed by a rules effect (`item.consume`, RM-16), only after the player's confirmation."""
    kind: Literal['consume_item']
    ref: Reference
    quantity: Positive = 1
    spell: str = Field(min_length=1, max_length=128)
    confirmed_by: Literal['player']


class EquipOperation(Mutation):
    kind: Literal['equip']
    ref: Reference
    equipped: bool
    instance_id: str | None = Field(default=None, max_length=36)

    @model_validator(mode='after')
    def valid_instance(self):
        if self.instance_id is not None and self.instance_id != str(UUID(self.instance_id)):
            raise ValueError('Invalid instance identifier')
        return self


class AbilityOperation(Mutation):
    kind: Literal['grant_ability', 'use_ability', 'remove_ability', 'restore_ability']
    ref: Reference
    amount: Positive = 1
    reason: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode='after')
    def fields(self):
        if self.kind in ('grant_ability', 'remove_ability', 'restore_ability') and self.amount != 1:
            raise ValueError('Invalid ability amount')
        if self.kind == 'restore_ability' and not self.reason:
            raise ValueError('Restoration reason required')
        return self


class ItemGrantOperation(Mutation):
    kind: Literal['grant_item', 'confiscate_item']
    ref: Reference
    quantity: Positive = 1
    binding: Literal['free', 'quest', 'bound'] = 'free'
    instance_id: str | None = Field(default=None, max_length=36)
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode='after')
    def identity(self):
        if self.binding != 'free' and (self.instance_id is None or self.quantity != 1):
            raise ValueError('Marked item requires a single instance')
        if self.instance_id is not None and self.quantity != 1:
            raise ValueError('Instance quantity must be one')
        if self.instance_id is not None and self.instance_id != str(UUID(self.instance_id)):
            raise ValueError('Invalid instance identifier')
        return self


class TransferLeg(Mutation):
    kind: Literal['gift_out', 'gift_in', 'force_out', 'force_in']
    peer_character: str = Field(pattern=r'^character/[0-9a-f-]{36}$')
    ref: Reference
    quantity: Positive = 1
    binding: Literal['free', 'quest', 'bound'] = 'free'
    instance_id: str | None = Field(default=None, max_length=36)
    codex_item: CodexItemSnapshot | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=500)
    reverses_operation_id: str | None = Field(default=None, min_length=36, max_length=36)
    approval_sha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')

    @model_validator(mode='after')
    def identity(self):
        if self.binding != 'free' and (self.instance_id is None or self.quantity != 1):
            raise ValueError('Marked item requires one instance')
        if self.instance_id is not None and self.quantity != 1:
            raise ValueError('An instance cannot be stacked')
        if self.instance_id is not None and self.instance_id != str(UUID(self.instance_id)):
            raise ValueError('Invalid instance identifier')
        if self.kind.startswith('force_') and not self.reason:
            raise ValueError('Forced transfer requires reason')
        return self


class StateAdapter:
    """Only operates on data rebuilt by ProgressionAdapter, never client maxima."""
    def __init__(self, progression_adapter, data, derived):
        self.adapter = progression_adapter
        self.data = data
        self.derived = derived
        self.rules = progression_adapter.rules
        self.entities = progression_adapter.entities
        self.catalog = progression_adapter.catalog
        self.game = self.rules.get('game_state')

    def item(self, ref, slot=None):
        if ref.startswith('codex:item/'):
            if not isinstance(slot, dict):
                raise ValueError('Missing codex item snapshot')
            snapshot = CodexItemSnapshot.model_validate(slot.get('codex_item'))
            if snapshot.id != ref.removeprefix('codex:'):
                raise ValueError('Invalid codex item snapshot')
            if snapshot.rules_ref and snapshot.rules_ref.startswith('rules:equipment/'):
                return self.item(snapshot.rules_ref.removeprefix('rules:'))
            return {'category': 'other'}
        base, _, variant = ref.removeprefix('rules:').partition('#')
        item = self.entities.get(base)
        if not item or item['type'] != 'equipment':
            raise ValueError('Unknown item')
        if '#' in ref and variant not in self.rules['creation']['equipment_variants'].get(base, {}).get('options', []):
            raise ValueError('Unknown item variant')
        return item['data']

    def initial(self, wear_armor=False):
        origin = self.data['creation']['equipment']['items']
        state = {
            'hp_current': self.derived['hit_points'], 'hit_dice': deepcopy(self.derived['hit_dice']),
            'spell_slots': deepcopy(self.derived['spell_slots']),
            'pact_slots': (self.derived['pact_magic'] or {}).get('count', 0),
            'inventory': [dict(item, equipped=False) for item in origin],
            'class_resources': self.resources(),
        }
        # Asked at initialize (YVE-537): the starting armour and shield the class is trained in are worn, so the sheet
        # starts with the armour class its owner expects; `equip` still takes them off.
        training, worn = self.armor_training(), set()
        for slot in state['inventory'] if wear_armor else []:
            item = self.item(slot['ref'], slot)
            if item['category'] == 'armor' and item['armor_category'] in training:
                kind = 'shield' if item['armor_category'] == 'shield' else 'armor'
                if kind not in worn:
                    slot['equipped'] = True
                    worn.add(kind)
        if self.catalog.get('version') == GAME_VERSION:
            state.update(schema_version='2', spent=SpentCounters(
                hit_dice={die: 0 for die in self.derived['hit_dice']},
                class_resources={ref: 0 for ref in state['class_resources']}).model_dump())
        return self.validate(state)

    def resources(self):
        if self.game is None:
            return {}
        return active_resources(self.catalog,
                                {ref: cls['level'] for ref, cls in self.derived['classes'].items()},
                                self.data['progression']['abilities'])

    def armor_training(self):
        progression = self.data['progression']
        main = progression['class_levels'][0]
        training = set(self.entities[main]['data']['armor_training'])
        for ref in set(progression['class_levels']) - {main}:
            training.update(self.rules['progression']['classes'][ref]['multiclass_grants']['armor_training'])
        for ref, cls in progression['classes'].items():
            rule = self.rules['creation']['classes'][ref]
            for key, grants in rule.get('choice_grants', {}).items():
                for selected in cls['choices'].get(key, []):
                    training.update(grants.get(selected, {}).get('armor_training', []))
        return training

    def validate(self, value):
        state = GameState.model_validate(value)
        if (state.hp_current > self.derived['hit_points']
                or set(state.hit_dice) != set(self.derived['hit_dice'])
                or any(count > self.derived['hit_dice'][die] for die, count in state.hit_dice.items())
                or any(count > maximum for count, maximum in zip(state.spell_slots, self.derived['spell_slots']))
                or state.pact_slots > (self.derived['pact_magic'] or {}).get('count', 0)):
            raise ValueError('State exceeds derived maximum')
        maxima = self.resources()
        if set(state.class_resources) != set(maxima) or any(state.class_resources[ref] > count for ref, count in maxima.items()):
            raise ValueError('Invalid resource counters')
        if self.game is None:
            if state.exhaustion != 0:
                raise UnsupportedMechanics('exhaustion_rules')
        else:
            effect = exhaustion_effects(self.catalog, state.exhaustion)
            if effect['dead'] and state.hp_current != 0:
                raise ValueError('Dead character has hit points')
        if state.schema_version in ('2', '3'):
            if self.game is None:
                raise UnsupportedMechanics('spent_counter_rules')
            spent = state.spent
            if spent.hp_damage > self.derived['hit_points']:
                raise ValueError('Hit points cannot carry hidden negative damage')
            if not set(spent.class_resources) <= set(self.game['resources']):
                raise ValueError('Unknown spent resource')
            expected = self.remaining(state.model_dump())
            for key in ('hp_current', 'hit_dice', 'spell_slots', 'pact_slots', 'class_resources'):
                if getattr(state, key) != expected[key]:
                    raise ValueError('Remaining counters do not match spent counters')
            if effect['dead'] and spent.hp_damage < self.derived['hit_points']:
                raise ValueError('Missing death hit point deficit')
        for ref in state.conditions:
            if ref == 'condition/exhaustion':
                raise UnsupportedMechanics('exhaustion_rules')
            entity = self.entities.get(ref)
            if not entity or entity['type'] != 'condition':
                raise ValueError('Unknown condition')
        armors = shields = 0
        training = self.armor_training()
        for slot in state.inventory:
            item = self.item(slot.ref, slot.model_dump(mode='json'))
            if slot.equipped and item['category'] == 'armor':
                category = item['armor_category']
                if category not in training:
                    raise ValueError('Missing armor training')
                if category == 'shield':
                    shields += 1
                else:
                    armors += 1
        if armors > 1 or shields > 1:
            raise ValueError('Only one armor and shield may be equipped')
        return state.model_dump(mode='json')

    def remaining(self, state):
        """Debt survives missing/shrunken pools; only audited recovery clears it."""
        if state['schema_version'] not in ('2', '3'):
            return state
        spent = state['spent']
        state['hp_current'] = max(0, self.derived['hit_points'] - spent['hp_damage'])
        state['hit_dice'] = {die: max(0, maximum-spent['hit_dice'].get(die, 0))
                             for die, maximum in self.derived['hit_dice'].items()}
        state['spell_slots'] = [max(0, maximum-debt) for maximum, debt in
                                zip(self.derived['spell_slots'], spent['spell_slots'])]
        state['pact_slots'] = max(0, (self.derived['pact_magic'] or {}).get('count', 0)-spent['pact_slots'])
        state['class_resources'] = {ref: max(0, maximum-spent['class_resources'].get(ref, 0))
                                    for ref, maximum in self.resources().items()}
        return state

    def resource_preconditions(self, state, rule, evidence):
        contextual = set(rule['preconditions']) - {'not_heavy_armor'}
        context = None
        if contextual:
            if not isinstance(evidence, dict) or set(evidence) != {'resource_context'}:
                raise UnsupportedMechanics('resource_action_context')
            context = evidence['resource_context']
            if not isinstance(context, dict) or set(context) != {'turn_ref', 'action_type', 'spell_ref'}:
                raise UnsupportedMechanics('resource_action_context')
            if context['action_type'] not in (None, 'magic', 'other'):
                raise ValueError('Unknown action context')
            for key in ('turn_ref', 'spell_ref'):
                if context[key] is not None and (type(context[key]) is not str or not 1 <= len(context[key]) <= 128):
                    raise ValueError('Invalid resource context reference')
        for condition in rule['preconditions']:
            if condition == 'not_heavy_armor':
                if any(item['equipped'] and self.item(item['ref']).get('armor_category') == 'heavy'
                       for item in state['inventory']):
                    raise ValueError('Heavy armor prevents this resource use')
            elif condition == 'once_per_turn':
                turn = context['turn_ref']
                if not turn or not turn.startswith('turn/'):
                    raise UnsupportedMechanics('resource_turn_context')
                try:
                    if str(UUID(turn[5:])) != turn[5:]:
                        raise ValueError('Invalid turn reference')
                except ValueError as exc:
                    raise ValueError('Invalid turn reference') from exc
            elif condition == 'not_magic_action':
                if context['action_type'] != 'other':
                    raise UnsupportedMechanics('resource_action_context')
            elif condition == 'hunters_mark_only':
                if context['spell_ref'] != 'spell/hunters-mark':
                    raise ValueError('Invalid Favored Enemy spell')
            elif condition == 'selected_arcanum_only':
                spell_level = rule['feature_id'].rsplit('_', 1)[-1]
                cls = self.data['progression']['classes'][rule['class_ref']]
                if context['spell_ref'] not in cls.get('arcanum', {}).get(spell_level, []):
                    raise ValueError('Invalid selected Arcanum spell')
            else:
                raise UnsupportedMechanics('resource_action_context')

    def reconcile(self, value, previous):
        """Preserve spent resources and damage while adopting validated maxima."""
        state = previous.validate(value)
        if state['schema_version'] in ('2', '3'):
            # HP are a real bounded counter, unlike discrete resource uses.
            # Keep current HP across level changes; never hide negative HP or
            # heal merely because a maximum grows or an old level is restored.
            current_hp = min(state['hp_current'], self.derived['hit_points'])
            state['spent']['hp_damage'] = self.derived['hit_points'] - current_hp
            state = self.remaining(state)
        else:
            state['hp_current'] = max(0, self.derived['hit_points'] -
                                      (previous.derived['hit_points'] - state['hp_current']))
            state['hit_dice'] = {
                die: max(0, maximum - (previous.derived['hit_dice'].get(die, 0) - state['hit_dice'].get(die, 0)))
                for die, maximum in self.derived['hit_dice'].items()
            }
            state['spell_slots'] = [max(0, maximum - (old_maximum - current))
                                    for maximum, old_maximum, current in
                                    zip(self.derived['spell_slots'], previous.derived['spell_slots'], state['spell_slots'])]
            state['pact_slots'] = max(0, (self.derived['pact_magic'] or {}).get('count', 0) -
                                      ((previous.derived['pact_magic'] or {}).get('count', 0) - state['pact_slots']))
            # Inventory, conditions and temporary HP are live state, never copied
            # back from an older sheet revision. Newly invalid equipment is removed
            # from the worn configuration without changing its owned quantity.
            old_resources = previous.resources()
            state['class_resources'] = {
                ref: max(0, maximum - (old_resources.get(ref, 0) - state['class_resources'].get(ref, 0)))
                for ref, maximum in self.resources().items()
            }
        if self.game and exhaustion_effects(self.catalog, state['exhaustion'])['dead']:
            state['hp_current'] = 0
            if state['schema_version'] in ('2', '3'):
                state['spent']['hp_damage'] = self.derived['hit_points']
        training = self.armor_training()
        for item in state['inventory']:
            data = self.item(item['ref'], item)
            if item['equipped'] and data['category'] == 'armor' and data['armor_category'] not in training:
                item['equipped'] = False
        return self.validate(state)

    def apply(self, value, request, *, evidence=None):
        state = self.validate(value)
        kind = request.kind
        spent = state.get('spent')
        special = kind in ('short_rest', 'long_rest', 'spend_resource', 'spend_hit_die', 'exhaustion')
        if special and self.game is None:
            raise UnsupportedMechanics('game_state_recovery_or_resource_rules')
        if self.game and exhaustion_effects(self.catalog, state['exhaustion'])['dead']:
            if kind in ('heal', 'temporary_hp', 'short_rest', 'long_rest', 'spend_hit_die', 'exhaustion'):
                raise UnsupportedMechanics('resurrection_effect')
        if kind == 'spend_resource':
            rule = self.game['resources'].get(request.ref)
            if rule is None or request.ref not in state['class_resources']:
                raise ValueError('Unknown resource')
            self.resource_preconditions(state, rule, evidence)
            if rule['cost']['kind'] == 'fixed' and request.amount != rule['cost']['minimum']:
                raise ValueError('Invalid resource cost')
            if state['class_resources'][request.ref] < request.amount:
                raise ValueError('Insufficient resource')
            state['class_resources'][request.ref] -= request.amount
            if spent is not None:
                spent['class_resources'][request.ref] = spent['class_resources'].get(request.ref, 0) + request.amount
        elif kind == 'exhaustion':
            if request.delta == 0:
                raise ValueError('Empty exhaustion change')
            state['exhaustion'] += request.delta
            effect = exhaustion_effects(self.catalog, state['exhaustion'])
            if effect['dead']:
                state['hp_current'] = 0
                if spent is not None:
                    spent['hp_damage'] = self.derived['hit_points']
        elif kind == 'spend_hit_die':
            if not isinstance(evidence, dict) or set(evidence) != {'server_roll', 'rest_operation_id'}:
                raise UnsupportedMechanics('hit_die_server_evidence')
            if evidence['rest_operation_id'] != request.rest_operation_id or str(request.die) not in state['hit_dice']:
                raise ValueError('Invalid hit die source')
            if state['hit_dice'][str(request.die)] < 1:
                raise ValueError('Unavailable hit die')
            state['hp_current'] = heal_hit_die(self.catalog, request.die, evidence['server_roll'],
                                             self.data['progression']['abilities']['constitution'],
                                             state['hp_current'], self.derived['hit_points'])
            state['hit_dice'][str(request.die)] -= 1
            if spent is not None:
                die = str(request.die)
                spent['hit_dice'][die] = spent['hit_dice'].get(die, 0) + 1
                spent['hp_damage'] = self.derived['hit_points'] - state['hp_current']
        elif kind in ('short_rest', 'long_rest'):
            if not isinstance(evidence, dict) or set(evidence) != {'rest_id', 'trusted'}:
                raise UnsupportedMechanics('rest_server_evidence')
            rest_kind = 'short' if kind == 'short_rest' else 'long'
            validate_rest(self.catalog, rest_kind, evidence['trusted'])
            recovery = self.game['rests'][rest_kind]['recovery']
            if recovery['hp'] == 'maximum':
                state['hp_current'] = self.derived['hit_points']
                if spent is not None:
                    spent['hp_damage'] = 0
            if recovery['hit_dice'] == 'all':
                state['hit_dice'] = deepcopy(self.derived['hit_dice'])
                if spent is not None:
                    for die in self.derived['hit_dice']:
                        spent['hit_dice'][die] = 0
            if recovery['hp_temp'] == 'expire':
                state['hp_temporary'] = 0
            if recovery['spell_slots'] == 'all':
                state['spell_slots'] = deepcopy(self.derived['spell_slots'])
                if spent is not None:
                    for index, maximum in enumerate(self.derived['spell_slots']):
                        if maximum > 0:
                            spent['spell_slots'][index] = 0
            if recovery['pact_slots'] == 'all':
                state['pact_slots'] = (self.derived['pact_magic'] or {}).get('count', 0)
                if spent is not None and state['pact_slots'] > 0:
                    spent['pact_slots'] = 0
            reduction = recovery['exhaustion']
            for override in self.game['exhaustion']['short_rest_overrides']:
                if rest_kind == 'short' and self.derived['classes'].get(override['class_ref'], {}).get('level', 0) >= override['minimum_class_level']:
                    reduction = max(reduction, override['reduction'])
            state['exhaustion'] = max(0, state['exhaustion'] - reduction)
            maxima = self.resources()
            for ref, current in state['class_resources'].items():
                rule = self.game['resources'][ref]
                level = self.derived['classes'][rule['class_ref']]['level']
                recovered = resource_recovery(self.catalog, ref, level, rest_kind, current, maxima[ref])
                state['class_resources'][ref] = recovered
                if spent is not None:
                    recharge = rule['recharge'].get(rest_kind)
                    if recharge and level >= recharge.get('minimum_class_level', 1):
                        spent['class_resources'][ref] = (0 if recharge['amount'] == 'all' else
                            max(0, spent['class_resources'].get(ref, 0) - recharge['amount']))
            for ability in state.get('abilities', []):
                if ability['recharge'] == kind or (kind == 'long_rest' and ability['recharge'] == 'short_rest'):
                    ability['spent'] = 0
                    state['ability_debts'][ability['ref']] = 0
        elif kind in ('grant_ability', 'use_ability', 'remove_ability', 'restore_ability'):
            ability = next((row for row in state.get('abilities', []) if row['ref'] == request.ref), None)
            if kind == 'grant_ability':
                if ability is not None:
                    raise ValueError('Ability already granted')
                if not isinstance(evidence, dict) or set(evidence) != {'ability'}:
                    raise ValueError('Missing ability source')
                granted = GameAbility.model_validate(evidence['ability']).model_dump()
                if granted['ref'] != request.ref:
                    raise ValueError('Wrong ability source')
                state['schema_version'] = '3'
                state.setdefault('ability_debts', {})
                granted['spent'] = state['ability_debts'].get(request.ref, 0)
                state['ability_debts'][request.ref] = granted['spent']
                state.setdefault('abilities', []).append(granted)
                state['abilities'].sort(key=lambda row: row['ref'])
            elif ability is None:
                raise ValueError('Ability not granted')
            elif kind == 'use_ability':
                if ability['max_uses'] is not None and ability['spent'] + request.amount > ability['max_uses']:
                    raise ValueError('Insufficient ability uses')
                if ability['max_uses'] is not None:
                    ability['spent'] += request.amount
                    state['ability_debts'][request.ref] = ability['spent']
            elif kind == 'remove_ability':
                state['abilities'].remove(ability)
            else:
                ability['spent'] = 0
                state['ability_debts'][request.ref] = 0
        elif kind == 'damage':
            absorbed = min(request.amount, state['hp_temporary'])
            state['hp_temporary'] -= absorbed
            old_hp = state['hp_current']
            state['hp_current'] = max(0, state['hp_current'] - (request.amount - absorbed))
            if spent is not None:
                spent['hp_damage'] += old_hp - state['hp_current']
        elif kind == 'heal':
            state['hp_current'] = min(self.derived['hit_points'], state['hp_current'] + request.amount)
            if spent is not None:
                spent['hp_damage'] = self.derived['hit_points'] - state['hp_current']
        elif kind == 'temporary_hp':
            state['hp_temporary'] = max(state['hp_temporary'], request.amount)
        elif kind == 'spend_slot':
            if request.pool == 'pact':
                if request.level != (self.derived['pact_magic'] or {}).get('level') or state['pact_slots'] < 1:
                    raise ValueError('Unavailable pact slot')
                state['pact_slots'] -= 1
                if spent is not None:
                    spent['pact_slots'] += 1
            else:
                if state['spell_slots'][request.level - 1] < 1:
                    raise ValueError('Unavailable spell slot')
                state['spell_slots'][request.level - 1] -= 1
                if spent is not None:
                    spent['spell_slots'][request.level - 1] += 1
        elif kind in ('add_condition', 'remove_condition'):
            if kind == 'add_condition':
                if request.ref in state['conditions']:
                    raise ValueError('Condition already present')
                state['conditions'].append(request.ref)
                state['conditions'].sort()
            else:
                if request.ref not in state['conditions']:
                    raise ValueError('Condition not present')
                state['conditions'].remove(request.ref)
        elif kind in ('grant_item', 'confiscate_item', 'gift_out', 'gift_in', 'force_out', 'force_in'):
            snapshot = None
            if request.ref.startswith('codex:item/'):
                if kind == 'grant_item':
                    if not isinstance(evidence, dict) or set(evidence) != {'codex_item'}:
                        raise ValueError('Missing codex item evidence')
                    snapshot = CodexItemSnapshot.model_validate(evidence['codex_item']).model_dump()
                elif kind in ('gift_in', 'force_in'):
                    snapshot = request.codex_item.model_dump() if request.codex_item else None
            else:
                self.item(request.ref)
            instance = str(request.instance_id) if request.instance_id is not None else None
            slot = next((row for row in state['inventory'] if row['ref'] == request.ref
                         and row.get('instance_id') == instance), None)
            outgoing = kind in ('confiscate_item', 'gift_out', 'force_out')
            if outgoing:
                if slot is None or slot.get('binding', 'free') != request.binding or slot['quantity'] < request.quantity:
                    raise ValueError('Item not available')
                slot['quantity'] -= request.quantity
                slot['equipped'] = False
                if slot['quantity'] == 0:
                    state['inventory'].remove(slot)
            else:
                if instance is not None and slot is not None:
                    raise ValueError('Instance already held')
                if slot is not None:
                    if slot.get('binding', 'free') != request.binding:
                        raise ValueError('Item binding mismatch')
                    if request.ref.startswith('codex:item/') and slot.get('codex_item') != snapshot:
                        raise ValueError('Codex item snapshot changed')
                    slot['quantity'] += request.quantity
                else:
                    item = {'ref': request.ref, 'quantity': request.quantity, 'equipped': False}
                    if request.binding != 'free':
                        item['binding'] = request.binding
                    if instance is not None:
                        item['instance_id'] = instance
                    if request.ref.startswith('codex:item/'):
                        if snapshot is None or snapshot['id'] != request.ref.removeprefix('codex:'):
                            raise ValueError('Invalid codex item evidence')
                        item['codex_item'] = snapshot
                    state['inventory'].append(item)
                state['inventory'].sort(key=lambda row: (row['ref'], row.get('instance_id') or ''))
            if state['schema_version'] == '2':
                state['schema_version'] = '3'
                state['abilities'] = []
                state['ability_debts'] = {}
        elif kind == 'consume_item':
            slot = next((item for item in state['inventory'] if item['ref'] == request.ref
                         and item.get('instance_id') is None and item.get('binding', 'free') == 'free'), None)
            if slot is None or slot['quantity'] < request.quantity:
                raise ValueError('Item not available')
            slot['quantity'] -= request.quantity
            if slot['quantity'] == 0:
                state['inventory'].remove(slot)
        elif kind in ('add_item', 'remove_item', 'equip'):
            if kind != 'equip':
                self.item(request.ref)
            slot = next((item for item in state['inventory'] if item['ref'] == request.ref
                         and item.get('instance_id') == (request.instance_id if kind == 'equip' else None)
                         and (kind == 'equip' or item.get('binding', 'free') == 'free')), None)
            if kind == 'add_item':
                if slot:
                    slot['quantity'] += request.quantity
                else:
                    state['inventory'].append({'ref': request.ref, 'quantity': request.quantity, 'equipped': False})
                state['inventory'].sort(key=lambda item: item['ref'])
            else:
                if slot is None:
                    raise ValueError('Item not present')
                if kind == 'equip':
                    self.item(request.ref, slot)
                    slot['equipped'] = request.equipped
                else:
                    if slot['quantity'] < request.quantity:
                        raise ValueError('Insufficient items')
                    slot['quantity'] -= request.quantity
                    if slot['quantity'] == 0:
                        state['inventory'].remove(slot)
        else:
            raise ValueError('Invalid state operation')
        return self.validate(self.remaining(state))


class ResourceOperation(Mutation):
    kind: Literal['spend_resource']
    ref: Reference
    amount: Positive = 1


class ExhaustionOperation(Mutation):
    kind: Literal['exhaustion']
    delta: int = Field(ge=-6, le=6)


class RestOperation(Mutation):
    kind: Literal['short_rest', 'long_rest']


class RevertStateOperation(Mutation):
    """Game state back to a past version (« Annuler le dernier tour », GF-14) : MJ ou table seulement."""
    kind: Literal['revert_state']
    target_version: int = Field(ge=1)


class HitDieOperation(Mutation):
    kind: Literal['spend_hit_die']
    die: int = Field(ge=6, le=12)
    rest_operation_id: str = Field(min_length=36, max_length=36)


Operation = TypeAdapter(Annotated[Initialize | AmountOperation | SlotOperation | ConditionOperation |
                                  InventoryOperation | ConsumeItemOperation | EquipOperation | AbilityOperation | ItemGrantOperation |
                                  TransferLeg | ResourceOperation |
                                  ExhaustionOperation | RestOperation | HitDieOperation | RevertStateOperation,
                                  Field(discriminator='kind')])
