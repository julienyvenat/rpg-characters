"""Strict sheet input and pure single-class derived values. No creation approval."""
from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Column, JSON
from sqlmodel import SQLModel, Field as SQLField

from .mechanics import EDITION, VERSION, SHA256, validate_snapshot

ABILITIES = ('strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma')
# R-4: universe without a supported rules system. The sheet is free text, never mechanics.
TEXT_ADAPTER = 'text'
TEXT_SHEET_MAX = 20000
# YVE-505: a sheet computed from the `character_creation` facet of an edition's rules module (core/module_sheet.py).
MODULE_ADAPTER = 'module-'


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Abilities(StrictModel):
    strength: int = Field(ge=1, le=20)
    dexterity: int = Field(ge=1, le=20)
    constitution: int = Field(ge=1, le=20)
    intelligence: int = Field(ge=1, le=20)
    wisdom: int = Field(ge=1, le=20)
    charisma: int = Field(ge=1, le=20)


class InventorySlot(StrictModel):
    item_ref: str = Field(pattern=r'^equipment/[a-z0-9]+(?:[-_][a-z0-9]+)*$', max_length=128)
    quantity: int = Field(ge=1, le=1000000)
    equipped: bool = False


class DndSheet(StrictModel):
    abilities: Abilities
    class_ref: str = Field(pattern=r'^class/[a-z0-9]+(?:[-_][a-z0-9]+)*$', max_length=128)
    level: int = Field(ge=1, le=20)
    species_ref: str = Field(pattern=r'^species/[a-z0-9]+(?:[-_][a-z0-9]+)*$', max_length=128)
    size: Literal['small', 'medium'] = 'medium'
    background_ref: str = Field(pattern=r'^background/[a-z0-9]+(?:[-_][a-z0-9]+)*$', max_length=128)
    subclass_ref: str | None = Field(default=None, pattern=r'^subclass/[a-z0-9]+(?:[-_][a-z0-9]+)*$', max_length=128)
    feats: list[str] = Field(default_factory=list, max_length=40)
    proficiencies: list[str] = Field(default_factory=list, max_length=80)
    spells: list[str] = Field(default_factory=list, max_length=400)
    inventory: list[InventorySlot] = Field(default_factory=list, max_length=200)

    @model_validator(mode='after')
    def unique_choices(self):
        for choices in (self.feats, self.proficiencies, self.spells, [x.item_ref for x in self.inventory]):
            if len(choices) != len(set(choices)) or any(len(x) > 128 or not x.strip() for x in choices):
                raise ValueError('Duplicate or invalid choice')
        return self


class Character(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    owner_sub: str = SQLField(index=True)
    campaign_ref: str | None = SQLField(default=None, index=True)
    universe_ref: str | None = None
    edition_id: str = EDITION
    adapter_version: str = VERSION
    mechanics_sha256: str = SHA256
    name: str
    description: str = ''
    description_public: str = ''
    portrait_asset: str | None = None
    # R-5: ``characters:character/<uuid>`` of the sheet this one continues in a new campaign.
    continued_from: str | None = None
    version: int = 1
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))
    archived_at: datetime | None = None
    data: dict = SQLField(sa_column=Column(JSON, nullable=False))
    derived: dict = SQLField(sa_column=Column(JSON, nullable=False))
    state: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))


class UnsupportedMechanics(ValueError):
    pass


class TextSheet(StrictModel):
    """Stored ``data`` of a text-only sheet: no derived values, no state, no adapter."""
    text_sheet: str = Field(min_length=1, max_length=TEXT_SHEET_MAX)

    @model_validator(mode='after')
    def not_blank(self):
        if not self.text_sheet.strip():
            raise ValueError('Empty text sheet')
        return self


def sheet_mode(character):
    """'text' for an R-4 text-only sheet, 'rules' for every mechanics adapter (5e or rules module)."""
    return 'text' if getattr(character, 'adapter_version', None) == TEXT_ADAPTER else 'rules'


def module_sheet(character):
    """True for a sheet computed from a rules module (adapter version `module-…`), not by the 5e adapters."""
    return str(getattr(character, 'adapter_version', None) or '').startswith(MODULE_ADAPTER)


def text_only(character):
    """The 5e mechanics (state, rolls, progression) refuse a text-only sheet and a rules-module sheet with a stable 409
    code, after authorization."""
    from .history import VersionConflict
    if sheet_mode(character) == 'text':
        raise VersionConflict('Text-only sheet', 'text_only_sheet')
    if module_sheet(character):
        raise VersionConflict('Rules-module sheet', 'module_sheet')


class DndAdapter:
    edition_id = EDITION
    version = VERSION

    @staticmethod
    def schema():
        return {'$schema': 'https://json-schema.org/draft/2020-12/schema', **DndSheet.model_json_schema()}

    def compute(self, value, snapshot):
        envelope = validate_snapshot(snapshot, EDITION, snapshot.get('lang', 'en'), version=VERSION)
        catalog = envelope['data']
        for capability in ('single_class_progression_1_20', 'ability_modifiers', 'armor_class',
                           'initiative', 'spell_attack_dc', 'hit_points_fixed', 'carrying_capacity'):
            if catalog['capabilities'].get(capability) is not True:
                raise UnsupportedMechanics(capability)
        sheet = DndSheet.model_validate(value)
        rules = catalog['mechanics']['rules']
        entities = catalog['mechanics']['entities']

        def entity(ref, typ):
            found = entities.get(ref)
            if not found or found['type'] != typ:
                raise ValueError('Unknown reference')
            return found['data']

        cls = entity(sheet.class_ref, 'class')
        species = entity(sheet.species_ref, 'species')
        entity(sheet.background_ref, 'background')
        if sheet.size not in species['size']:
            raise ValueError('Invalid species size')
        subclass_effect = {}
        if sheet.subclass_ref:
            subclass = entity(sheet.subclass_ref, 'subclass')
            if subclass['class_id'] != sheet.class_ref or sheet.level < 3:
                raise ValueError('Invalid subclass')
            subclass_effect = rules['subclass_effects'].get(sheet.subclass_ref)
            if subclass_effect is None:
                raise UnsupportedMechanics('arbitrary_subclass_effects')
        for ref in sheet.feats:
            feat = entity(ref, 'feat')
            if feat['prerequisite_level'] and sheet.level < feat['prerequisite_level']:
                raise ValueError('Feat level prerequisite')
            if ref not in rules['feat_effects']:
                raise UnsupportedMechanics('arbitrary_feat_effects')
        for ref in sheet.spells:
            entity(ref, 'spell')
        scores = sheet.abilities.model_dump()
        class_effect = rules['class_effects'].get(sheet.class_ref, {})
        if sheet.level >= class_effect.get('capstone_level', 21):
            for ability in class_effect['abilities']:
                scores[ability] = min(class_effect['maximum'], scores[ability] + class_effect['increase'])
        mods = {ability: rules['ability_modifiers'][str(score)] for ability, score in scores.items()}
        proficiency = rules['proficiency_by_level'][str(sheet.level)]
        row = next(row for row in cls['progression'] if row['level'] == sheet.level)
        worn = []
        shields = []
        weight = 0
        unknown_weight = False
        for slot in sheet.inventory:
            item = entity(slot.item_ref, 'equipment')
            item_weight = item.get('weight_lb')
            if item_weight is None:
                unknown_weight = True
            else:
                weight += item_weight * slot.quantity
            if slot.equipped and item['category'] == 'armor':
                category = item['armor_category']
                if category not in cls['armor_training']:
                    raise UnsupportedMechanics('armor_training_choice')
                (shields if category == 'shield' else worn).append(item)
        if len(worn) > 1 or len(shields) > 1:
            raise ValueError('Only one armor and shield may be equipped')
        shield_bonus = shields[0]['ac']['bonus'] if shields else 0
        if worn:
            armor = worn[0]['ac']
            dexterity = mods['dexterity']
            if armor['dex_max'] is not None:
                dexterity = min(dexterity, armor['dex_max'])
            ac = armor['base'] + (dexterity if armor['add_dex'] else 0) + shield_bonus
            if 'feat/defense' in sheet.feats:
                ac += rules['feat_effects']['feat/defense']['armor_bonus']
        else:
            modes = [rules['armor']['unarmored']]
            class_mode = sheet.class_ref.removeprefix('class/')
            if class_mode in rules['armor']:
                modes.append(rules['armor'][class_mode])
            if subclass_effect.get('armor_mode'):
                modes.append(rules['armor'][subclass_effect['armor_mode']])
            ac = max(mode['base'] + sum(mods[a] for a in mode['abilities']) + shield_bonus
                     for mode in modes if not shields or mode['shield'])
        species_effect = rules['species_effects'].get(sheet.species_ref, {})
        con = mods['constitution']
        hit_die = cls['hit_die']
        hp = max(1, hit_die + con) + (sheet.level - 1) * max(1, hit_die // 2 + 1 + con)
        hp += sheet.level * (species_effect.get('hp_per_level', 0) + subclass_effect.get('hp_per_level', 0))
        spell_ability = rules['spellcasting']['class_ability'].get(sheet.class_ref.removeprefix('class/'))
        spell_attack = proficiency + mods[spell_ability] if spell_ability else None
        carry = scores['strength'] * rules['carry']['pounds_per_strength'] * species_effect.get('carry_multiplier', 1)
        initiative = mods['dexterity'] + (proficiency if 'feat/alert' in sheet.feats else 0)
        return {'ability_scores': scores, 'ability_modifiers': mods, 'proficiency_bonus': proficiency,
                'armor_class': ac, 'initiative': initiative, 'hp_max': hp,
                'spell_attack': spell_attack, 'spell_save_dc': rules['spellcasting']['save_dc_base'] + spell_attack if spell_attack is not None else None,
                'carry_lb': carry, 'push_drag_lift_lb': carry * rules['carry']['push_drag_lift_multiplier'],
                'inventory_weight_lb': None if unknown_weight else weight,
                'class_resources': row['columns'], 'spell_slots': row['spell_slots'],
                'validation': {'complete_character_creation': False, 'scope': 'derived_values_only'},
                'provenance': {'edition_id': EDITION, 'version': VERSION, 'sha256': SHA256,
                               'source_hashes': catalog['source_hashes'], 'license': envelope['license'],
                               'attribution': envelope['attribution']}}
