"""Model of the character sheet PDF (CDC Exports PDF, lot 0): the REST sheet, translated, as plain data.

Only values the caller already received from the repository go in: the route reads the sheet with the same
permission as `GET /api/v1/characters/{id}/export` (owner or campaign GM), so the PDF never shows more than the
sheet. Display shaping reuses `frontend_sheet`, like the mobile sheet; no rule is computed here.
"""
import re
import unicodedata

from . import frontend_sheet as sheet_view
from rpg_characters.core.character import ABILITIES
from .frontend_forms import label

TEXT = {
    'en': {'lang': 'en', 'colon': ': ', 'level': 'Level', 'ac': 'Armour class', 'initiative': 'Initiative',
           'speed': 'Speed', 'ft': 'ft', 'hp': 'Hit points', 'hp_temp': 'Temporary HP', 'proficiency': 'Proficiency',
           'hit_dice': 'Hit dice', 'saves': 'Saving throws', 'skills': 'Skills', 'attacks': 'Attacks',
           'attack_name': 'Name', 'attack_bonus': 'Bonus', 'damage': 'Damage', 'notes': 'Notes',
           'spell_attack': 'Spell attack', 'range': 'range', 'equipped': 'equipped', 'equipment': 'Equipment',
           'equipped_slots': 'Equipped', 'bag': 'Bag', 'purse': 'Purse', 'nothing': '—', 'spells': 'Spells',
           'slots': 'Spell slots', 'pact': 'Pact magic', 'cantrips': 'Cantrips', 'spell_level': 'Level',
           'spellbook': 'Spellbook', 'resources': 'Class resources', 'features': 'Class features',
           'feats': 'Feats', 'species': 'Species', 'background': 'Background', 'size': 'size',
           'languages': 'Languages', 'tools': 'Tools', 'armor': 'Armour training', 'weapons': 'Weapons',
           'conditions': 'Conditions', 'exhaustion': 'Exhaustion', 'story': 'Story', 'description': 'Description',
           'public_description': 'Public description', 'text_sheet': 'Sheet', 'file': 'sheet', 'unnamed': 'character',
           'file_light': 'light-ink', 'worn_armor': 'Armour'},
    'fr': {'lang': 'fr', 'colon': ' : ', 'level': 'Niveau', 'ac': 'Classe d’armure', 'initiative': 'Initiative',
           'speed': 'Vitesse', 'ft': 'pi', 'hp': 'Points de vie', 'hp_temp': 'PV temporaires', 'proficiency': 'Maîtrise',
           'hit_dice': 'Dés de vie', 'saves': 'Jets de sauvegarde', 'skills': 'Compétences', 'attacks': 'Attaques',
           'attack_name': 'Nom', 'attack_bonus': 'Bonus', 'damage': 'Dégâts', 'notes': 'Notes',
           'spell_attack': 'Attaque de sort', 'range': 'portée', 'equipped': 'équipé', 'equipment': 'Équipement',
           'equipped_slots': 'Équipé', 'bag': 'Sac', 'purse': 'Bourse', 'nothing': '—', 'spells': 'Sorts',
           'slots': 'Emplacements de sorts', 'pact': 'Magie de pacte', 'cantrips': 'Sorts mineurs',
           'spell_level': 'Niveau', 'spellbook': 'Grimoire', 'resources': 'Ressources de classe',
           'features': 'Capacités de classe', 'feats': 'Dons', 'species': 'Espèce', 'background': 'Historique',
           'size': 'taille', 'languages': 'Langues', 'tools': 'Outils', 'armor': 'Armures maîtrisées',
           'weapons': 'Armes', 'conditions': 'États', 'exhaustion': 'Épuisement', 'story': 'Histoire',
           'description': 'Description', 'public_description': 'Description publique', 'text_sheet': 'Fiche',
           'file': 'fiche', 'unnamed': 'personnage', 'file_light': 'encre-legere', 'worn_armor': 'Armure'},
}
SIZES = {'fr': {'tiny': 'très petite', 'small': 'petite', 'medium': 'moyenne', 'large': 'grande', 'huge': 'très grande',
                'gargantuan': 'gigantesque'}}
TRAINING = {'fr': {'light': 'légères', 'medium': 'intermédiaires', 'heavy': 'lourdes', 'shield': 'boucliers',
                   'simple': 'armes courantes', 'martial': 'armes de guerre'}}
DAMAGE = {'fr': {'acid': 'acide', 'bludgeoning': 'contondant', 'cold': 'froid', 'fire': 'feu', 'force': 'force',
                 'lightning': 'foudre', 'necrotic': 'nécrotique', 'piercing': 'perforant', 'poison': 'poison',
                 'psychic': 'psychique', 'radiant': 'radiant', 'slashing': 'tranchant', 'thunder': 'tonnerre'}}


def words(value):
    """Readable form of a catalogue key without a label (`common_sign_language` → `Common sign language`)."""
    return str(value).replace('_', ' ').replace('-', ' ').strip().capitalize()


def training(value, lang):
    """Armour and weapon training keys have no catalogue label: translated here, like sizes and damage types."""
    return TRAINING.get(lang, {}).get(value, words(value)).capitalize()


def tool_label(ref, labels):
    base, _, variant = ref.partition('#')
    return label(base, labels) + (' (' + words(variant).lower() + ')' if variant else '')


NOTEBOOK_TEXT = {
    'en': {'lang': 'en', 'title': 'Notebook', 'file': 'notebook', 'empty': 'The notebook is empty.',
           'note': 'Notes', 'npc': 'People', 'place': 'Places', 'quest': 'Quests', 'item': 'Items',
           'document': 'Documents', 'gm': 'Handed over by the GM', 'automatic': 'Added automatically',
           'shared': 'Shared with another player', 'private': 'Private', 'group': 'Shared with the group',
           'player': 'Shared with one player', 'untitled': 'Untitled', 'updated': 'Updated', 'count': 'entries'},
    'fr': {'lang': 'fr', 'title': 'Carnet', 'file': 'carnet', 'empty': 'Le carnet est vide.',
           'note': 'Notes', 'npc': 'Personnages', 'place': 'Lieux', 'quest': 'Quêtes', 'item': 'Objets',
           'document': 'Documents', 'gm': 'Remis par le MJ', 'automatic': 'Ajouté automatiquement',
           'shared': 'Partagé par un autre joueur', 'private': 'Privé', 'group': 'Partagé avec le groupe',
           'player': 'Partagé avec un joueur', 'untitled': 'Sans titre', 'updated': 'Mis à jour', 'count': 'entrées'},
}
KIND_ORDER = ('note', 'npc', 'place', 'quest', 'item', 'document')


def notebook_model(book, *, lang):
    """The player's whole notebook as translated sections for `core.pdf.notebook.render_notebook`. `book` is what
    `Notebook.export` read for this player: the model adds nothing and filters nothing, so the PDF never shows
    more than the notebook screen. Oldest entry first inside a section, so a story reads in order."""
    t = NOTEBOOK_TEXT[lang]
    sections = []
    for kind in KIND_ORDER:
        entries = sorted((item for item in book['items'] if item['kind'] == kind), key=lambda item: item['created_at'])
        if entries:
            sections.append({'title': t[kind], 'entries': [{
                'title': item['title'] or t['untitled'], 'content': item['content'],
                'meta': ' · '.join((t['shared'] if not item['mine'] else t['private'] if item['visibility'] == 'private'
                                    else t[item['visibility']],
                                    *([t['gm']] if item['source'] == 'gm' else [t['automatic']] if item['source'] == 'automatic' else []),
                                    t['updated'] + ' ' + item['updated_at'][:10]))} for item in entries]})
    name = book['character_name']
    return {'lang': lang, 't': t, 'name': name, 'sections': sections, 'total': len(book['items']),
            'footer': ' · '.join((name, 'JDR 4.0'))}


def filename(name, lang, ink, document='sheet'):
    """ASCII file name for Content-Disposition: `ysolde-brumecendre-fiche[-encre-legere].pdf` (`-carnet` for the
    notebook)."""
    ascii_name = unicodedata.normalize('NFKD', name or '').encode('ascii', 'ignore').decode()
    t = TEXT[lang]
    slug = re.sub(r'[^a-z0-9]+', '-', ascii_name.lower()).strip('-')[:60] or t['unnamed']
    return slug + '-' + (NOTEBOOK_TEXT[lang] if document == 'notebook' else t)['file'] + ('-' + t['file_light'] if ink == 'light' else '') + '.pdf'


def sheet_model(character, *, lang, labels, entities, bonuses, roll, portrait, attribution, module=None):
    """Everything the sheet shows, as translated rows for `core.pdf.sheet.render_sheet`."""
    t = TEXT[lang]
    shown = sheet_view.display(module, lang)
    data = character.get('data') or {}
    footer = ' · '.join(part for part in (character.get('name'), 'JDR 4.0', attribution) if part)
    model = {'lang': lang, 't': t, 'name': character.get('name') or '?', 'portrait': portrait, 'footer': footer}
    story = [(t['description'], character.get('description')),
             (t['public_description'], character.get('description_public'))]
    if 'text_sheet' in data:  # R-4 text-only sheet: its text is the whole sheet
        model['story'] = [(t['text_sheet'], data['text_sheet'])] + story
        return model
    if 'module_choices' in data:  # YVE-505: a sheet computed from its rules module
        return module_sheet_model(model, character, t, labels, module, story)
    hero = sheet_view.hero(character, labels)
    stats = sheet_view.stats(character, bonuses or {}, shown['skills'])
    progression = data.get('progression') or {}
    origin = data.get('creation', data)
    derived = character.get('derived') or {}
    state = character.get('state') or {}
    signed = sheet_view.signed
    by_check = stats['by_check']

    classes = []
    for ref, info in (derived.get('classes') or {}).items():
        subclass = (progression.get('subclasses') or {}).get(ref)
        classes.append(label(ref, labels) + (' (' + label(subclass, labels) + ')' if subclass else '')
                       + ' ' + str(info.get('level', '')))
    model['subtitle'] = ' · '.join(part for part in (
        hero['species'], ' / '.join(classes) or hero['classes'],
        t['level'] + ' ' + str(hero['level']) if hero['level'] else None,
        label(origin['background_ref'], labels) if origin.get('background_ref') else None) if part)

    hp = '—' if hero['hp_max'] is None else f"{hero['hp'] if hero['hp'] is not None else hero['hp_max']} / {hero['hp_max']}"
    initiative = by_check.get('initiative', {}).get('bonus', hero['initiative'])
    dice = derived.get('hit_dice') or {}
    remaining = state.get('hit_dice') or dice
    model['boxes'] = [
        (t['ac'], '—' if hero['ac'] is None else str(hero['ac'])), (t['initiative'], signed(initiative)),
        (t['speed'], '—' if hero['speed'] is None else f"{hero['speed']} {t['ft']}"), (t['hp'], hp),
        (t['hp_temp'], str(hero['hp_temp'] or 0)), (t['proficiency'], signed(derived.get('proficiency_bonus'))),
        (t['hit_dice'], ' + '.join(f"{remaining.get(size, count)}/{count}d{size}" for size, count in dice.items()) or '—')]

    scores = stats['scores']
    if scores:
        model['abilities'] = [(shown['ability_short'][name], str(scores.get(name, '—')),
                               signed(by_check.get('ability/' + name, {}).get('bonus'))) for name in ABILITIES]
        first_class = (progression.get('class_levels') or [origin.get('class_ref')])[0]
        class_data = (entities.get(first_class) or {}).get('data') or {}
        saves = set(class_data.get('saving_throws') or [])
        model['saves'] = [{'label': shown['ability_names'][name], 'proficient': name in saves,
                           'bonus': signed(by_check.get('save/' + name, {}).get('bonus'))} for name in ABILITIES]
        skills = stats['trained_skills'] + stats['other_skills']
        model['skills'] = sorted(({'label': shown['skill_names'][skill['name']] + ' ('
                                            + shown['ability_short'][skill['ability']] + ')',
                                   'proficient': skill['trained'], 'expertise': skill['expertise'],
                                   'bonus': signed(skill['bonus'])} for skill in skills),
                                 key=lambda row: unicodedata.normalize('NFKD', row['label']).lower())
        conditions = [label(ref, labels) for ref in state.get('conditions') or []]
        if state.get('exhaustion'):
            conditions.append(t['exhaustion'] + ' ' + str(state['exhaustion']))
        species = origin.get('species_ref') or progression.get('species_ref')
        size = SIZES.get(lang, {}).get(origin.get('size'), words(origin.get('size') or '').lower())
        feats = [label(ref, labels) for ref in dict.fromkeys(
            feat['ref'] if isinstance(feat, dict) else feat for feat in progression.get('feats') or [])]
        model['proficiencies'] = [
            (t['species'], [label(species, labels) + (f" ({t['size']} {size})" if size else '')] if species else []),
            (t['background'], [label(origin['background_ref'], labels)] if origin.get('background_ref') else []),
            (t['feats'], feats),
            (t['languages'], [words(value) for value in progression.get('languages') or origin.get('languages') or []]),
            (t['tools'], [tool_label(ref, labels) for ref in progression.get('tool_proficiencies')
                          or origin.get('tool_proficiencies') or []]),
            (t['armor'], [training(value, lang) for value in class_data.get('armor_training') or []]),
            (t['weapons'], [training(value, lang) for value in class_data.get('weapon_proficiencies') or []]),
        ] + ([(t['conditions'], conditions)] if conditions else [])

    model['attacks'] = [_attack(attack, t, lang, labels, shown) for attack in (roll or {}).get('attacks', [])]
    bag = sheet_view.inventory(character, labels, '', shown['coins'])

    def items(rows):
        return ', '.join(row['label'] + (' ×' + str(row['quantity']) if (row.get('quantity') or 1) > 1 else '')
                         for row in rows) or t['nothing']
    purse = bag['purse']
    model['equipment'] = [(t['equipped_slots'], items(bag['equipped'])), (t['bag'], items(bag['bag']))] + (
        [(t['purse'], ' '.join(f"{coin['amount']} {coin['abbreviation']}" for coin in purse))] if purse else [])

    magic = sheet_view.spells(character, entities)
    levels = [(t['cantrips'] if level == 0 else '—' if level == 99 else f"{t['spell_level']} {level}",
               [label(ref, labels) for ref in refs]) for level, refs in magic['spell_levels']]
    book = sorted({ref for cls in (progression.get('classes') or {}).values()
                   for ref in (cls.get('spells') or {}).get('spellbook', [])}, key=lambda ref: label(ref, labels))
    if book:
        levels.append((t['spellbook'], [label(ref, labels) for ref in book]))
    lines = [{'label': label(item['ref'], labels), 'text': f"{item['remaining']}" + (
        f" / {item['maximum']}" if item['maximum'] is not None else '')} for item in magic['class_resources']]
    if magic['pact']:
        lines.append({'label': t['pact'], 'text': f"{magic['pact']['maximum']} × {t['spell_level'].lower()} "
                                                  f"{magic['pact']['level']}"})
    slots = [(f"{t['spell_level']} {slot['level']}", slot['maximum']) for slot in magic['slots']]
    if levels or slots or lines:
        model['spells'] = {'levels': levels, 'slots': slots, 'lines': lines}

    features = [(label(group['class_ref'], labels), ', '.join(words(name) for name in dict.fromkeys(group['features'])))
                for group in magic['features'] if group['features']]
    model['traits'] = [(t['features'], features)]
    model['story'] = story
    return model


def module_sheet_model(model, character, t, labels, view, story):
    """A rules-module sheet: the module's names (`rules_module.module_view` as `view`) and the facet's words."""
    signed = sheet_view.signed
    choices, derived = character['data']['module_choices'], character.get('derived') or {}
    view, gone = view or {}, derived.get('unavailable') or {}

    def number(value, statistic):
        return '—' if statistic in gone or value is None else signed(value)

    rank = lambda value: (view.get('ranks') or {}).get(str(value)) or str(value)  # noqa: E731
    model['subtitle'] = ' · '.join(part for part in (
        label(choices['ancestry_ref'], labels), label(choices['class_ref'], labels),
        t['level'] + ' ' + str(derived.get('level', 1)), label(choices['background_ref'], labels)) if part)
    model['boxes'] = [
        (t['ac'], '—' if derived.get('armor_class') is None else str(derived['armor_class'])),
        (t['initiative'], number(derived.get('initiative'), 'perception')),
        (t['speed'], '—' if derived.get('speed_ft') is None else f"{derived['speed_ft']} {t['ft']}"),
        (t['hp'], '—' if derived.get('hp_max') is None else str(derived['hp_max'])),
        ((view.get('statistics') or {}).get('perception') or 'Perception', number(derived.get('perception'), 'perception'))]
    attributes = derived.get('attributes') or {}
    model['abilities'] = [(item['abbreviation'], item['label'], signed(attributes.get(item['id'])))
                          for item in view.get('abilities') or []]
    model['saves'] = [{'label': item['label'] + ' (' + rank((derived.get('save_ranks') or {}).get(item['id'], 0)) + ')',
                       'proficient': (derived.get('save_ranks') or {}).get(item['id'], 0) > 0,
                       'bonus': number((derived.get('saves') or {}).get(item['id']), 'saves')}
                      for item in view.get('saves') or []]
    ranks = derived.get('skill_ranks') or {}
    model['skills'] = [{'label': item['label'], 'proficient': ranks.get(item['id'], 0) > 0,
                        'expertise': ranks.get(item['id'], 0) > 1,
                        'bonus': number(((derived.get('skills') or {}).get(item['id']) or {}).get('bonus'), 'skills')}
                       for item in view.get('skills') or []] + [
        {'label': lore['name'], 'proficient': True, 'bonus': number(lore['bonus'], 'skills')} for lore in derived.get('lore') or []]
    model['proficiencies'] = [
        (t['background'], [label(choices['background_ref'], labels)]),
        (t['feats'], [label(ref, labels) for ref in derived.get('feats') or []]),
        (t['worn_armor'], [label(choices['armor_ref'], labels)] if choices.get('armor_ref') else []),
        (t['weapons'], [label(ref, labels) for ref in choices.get('weapons') or []])]
    model['traits'] = [(t['features'], [(label(choices['class_ref'], labels), ', '.join(label(ref, labels) for ref in [
        choices['heritage_ref'], *choices.get('class_options', {}).values(), *(derived.get('features') or [])]))])]
    model['story'] = story
    return model


def _attack(attack, t, lang, labels, shown):
    bonus = '—' if attack.get('attack_bonus') is None else sheet_view.signed(attack['attack_bonus'])
    if attack['kind'] == 'spell':
        return (t['spell_attack'] + ' (' + label(attack['class'], labels) + ')', bonus, '—',
                shown['ability_names'][attack['ability']])
    damage = ', '.join(part['dice'] + ('' if not part['bonus'] else sheet_view.signed(part['bonus']).replace('−', '-'))
                       + ' ' + DAMAGE.get(lang, {}).get(part['damage_type'], part['damage_type'])
                       for part in attack.get('damage') or []) or '—'
    notes = []
    if attack.get('range'):
        notes.append(f"{t['range']} {attack['range']['normal']}/{attack['range']['long']} {t['ft']}")
    if attack.get('equipped'):
        notes.append(t['equipped'])
    return (attack.get('name') or label(attack.get('ref'), labels), bonus, damage, ', '.join(notes))
