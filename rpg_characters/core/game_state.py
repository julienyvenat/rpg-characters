"""Bounded game counters over pinned progression; no combat effect execution."""
from copy import deepcopy
from typing import Literal, Annotated

from pydantic import Field, TypeAdapter, model_validator

from .character import StrictModel, UnsupportedMechanics
from .history import Mutation

Count = Annotated[int, Field(ge=0, le=1000000)]
Positive = Annotated[int, Field(ge=1, le=1000000)]
Reference = Annotated[str, Field(min_length=1, max_length=128)]


class GameItem(StrictModel):
    ref: Reference
    quantity: Positive
    equipped: bool = False


class GameState(StrictModel):
    schema_version: Literal['1'] = '1'
    hp_current: Count
    hp_temporary: Count = 0
    hit_dice: dict[str, Count] = Field(max_length=20)
    spell_slots: list[Count] = Field(min_length=9, max_length=9)
    pact_slots: Count = 0
    conditions: list[Reference] = Field(default_factory=list, max_length=50)
    exhaustion: Literal[0] = 0
    class_resources: dict = Field(default_factory=dict, max_length=0)
    inventory: list[GameItem] = Field(default_factory=list, max_length=200)

    @model_validator(mode='after')
    def distinct(self):
        if type(self.exhaustion) is not int:
            raise ValueError('Invalid exhaustion')
        for refs in (self.conditions, [item.ref for item in self.inventory]):
            if len(refs) != len(set(refs)):
                raise ValueError('Duplicate state reference')
        return self


class Initialize(Mutation):
    kind: Literal['initialize']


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


class EquipOperation(Mutation):
    kind: Literal['equip']
    ref: Reference
    equipped: bool


class UnsupportedOperation(Mutation):
    kind: Literal['short_rest', 'long_rest', 'spend_resource', 'spend_hit_die', 'exhaustion']


Operation = TypeAdapter(Annotated[Initialize | AmountOperation | SlotOperation | ConditionOperation |
                                  InventoryOperation | EquipOperation | UnsupportedOperation,
                                  Field(discriminator='kind')])


class StateAdapter:
    """Only operates on data rebuilt by ProgressionAdapter, never client maxima."""
    def __init__(self, progression_adapter, data, derived):
        self.adapter = progression_adapter
        self.data = data
        self.derived = derived
        self.rules = progression_adapter.rules
        self.entities = progression_adapter.entities

    def item(self, ref):
        base, _, variant = ref.partition('#')
        item = self.entities.get(base)
        if not item or item['type'] != 'equipment':
            raise ValueError('Unknown item')
        if '#' in ref and variant not in self.rules['creation']['equipment_variants'].get(base, {}).get('options', []):
            raise ValueError('Unknown item variant')
        return item['data']

    def initial(self):
        origin = self.data['creation']['equipment']['items']
        return self.validate({
            'hp_current': self.derived['hit_points'], 'hit_dice': deepcopy(self.derived['hit_dice']),
            'spell_slots': deepcopy(self.derived['spell_slots']),
            'pact_slots': (self.derived['pact_magic'] or {}).get('count', 0),
            'inventory': [dict(item, equipped=False) for item in origin],
        })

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
        for ref in state.conditions:
            if ref == 'condition/exhaustion':
                raise UnsupportedMechanics('exhaustion_rules')
            entity = self.entities.get(ref)
            if not entity or entity['type'] != 'condition':
                raise ValueError('Unknown condition')
        armors = shields = 0
        training = self.armor_training()
        for slot in state.inventory:
            item = self.item(slot.ref)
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
        return state.model_dump()

    def apply(self, value, request):
        state = self.validate(value)
        kind = request.kind
        if kind in ('short_rest', 'long_rest', 'spend_resource', 'spend_hit_die', 'exhaustion'):
            # 1.2.0 provides rest choice replacement, not recovery/preconditions.
            raise UnsupportedMechanics('game_state_recovery_or_resource_rules')
        if kind == 'damage':
            absorbed = min(request.amount, state['hp_temporary'])
            state['hp_temporary'] -= absorbed
            state['hp_current'] = max(0, state['hp_current'] - (request.amount - absorbed))
        elif kind == 'heal':
            state['hp_current'] = min(self.derived['hit_points'], state['hp_current'] + request.amount)
        elif kind == 'temporary_hp':
            state['hp_temporary'] = max(state['hp_temporary'], request.amount)
        elif kind == 'spend_slot':
            if request.pool == 'pact':
                if request.level != (self.derived['pact_magic'] or {}).get('level') or state['pact_slots'] < 1:
                    raise ValueError('Unavailable pact slot')
                state['pact_slots'] -= 1
            else:
                if state['spell_slots'][request.level - 1] < 1:
                    raise ValueError('Unavailable spell slot')
                state['spell_slots'][request.level - 1] -= 1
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
        elif kind in ('add_item', 'remove_item', 'equip'):
            self.item(request.ref)
            slot = next((item for item in state['inventory'] if item['ref'] == request.ref), None)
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
                    slot['equipped'] = request.equipped
                else:
                    if slot['quantity'] < request.quantity:
                        raise ValueError('Insufficient items')
                    slot['quantity'] -= request.quantity
                    if slot['quantity'] == 0:
                        state['inventory'].remove(slot)
        else:
            raise ValueError('Invalid state operation')
        return self.validate(state)
