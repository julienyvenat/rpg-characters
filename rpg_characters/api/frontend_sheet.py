"""Display-only shaping of REST payloads for the mobile sheet; no rule is computed here."""
from rpg_characters.core.checks import SKILL_ABILITIES
from rpg_characters.core.rules_module import ability_ids

DICE_COOKIE = 'characters_dice_mode'
TABS = ('stats', 'inventory', 'spells', 'story')
CHANGE_FIELDS = {'damage': 'amount', 'heal': 'amount', 'temporary_hp': 'amount',
                 'add_condition': 'ref', 'remove_condition': 'ref', 'add_item': 'ref', 'remove_item': 'ref'}

# Dice sentences; `{die}` and `{modes}` come from the module (`display`).
DICE_TEXT = {'en': {'die_result': '{die} result', 'roll_auto_note': 'The server rolls the {die}.',
                    'roll_manual_note': 'Roll your own {die} and enter the face shown.', 'second_die': 'Second {die} ({modes})'},
             'fr': {'die_result': 'Résultat du {die}', 'roll_auto_note': 'Le serveur lance le {die}.',
                    'roll_manual_note': 'Lancez votre {die} et saisissez la face obtenue.', 'second_die': 'Second {die} ({modes})'}}
DIE = {'en': 'die', 'fr': 'dé'}
OR = {'en': ' or ', 'fr': ' ou '}
REST_KINDS = ('short', 'long')  # the kinds of `POST /rest`, offered by id when the module cannot name them
TEXT = {
    'en': {'stats': 'Stats', 'spells_tab': 'Spells', 'story': 'Story', 'xp': 'XP', 'xp_untracked': 'not tracked',
           'ac': 'AC', 'initiative': 'Init.', 'speed': 'Speed', 'ft': 'ft', 'modifier': 'Modifier', 'score': 'Score',
           'saves': 'Saving throws', 'skills': 'Proficient skills', 'other_skills': 'Other skills', 'roll': 'Roll',
           'dice_mode': 'Dice', 'dice_auto': 'Automatic', 'dice_manual': 'Real dice', 
           'modifier_added': 'Modifier added automatically', 'total': 'Total',
           'roll_again': 'Roll again', 'back_sheet': 'Back to the sheet', 'unavailable_bonus': 'Modifier unavailable',
           'proposals': 'Proposed by the GM', 'accept': 'Accept', 'already_done': 'Already done', 'reject': 'Decline',
           'proposal_pending': 'Waiting for the player', 'propose': 'Propose a change', 'propose_note': 'The player confirms before anything changes.',
           'message': 'Message to the player', 'kind': 'Change', 'value': 'Value (amount or reference)',
           'add_item': 'Give an item', 'remove_item': 'Take an item', 'equipped_slots': 'Equipped', 'bag': 'Bag',
           'filter': 'Filter', 'filter_placeholder': 'Item name', 'examine': 'Examine', 'purse': 'Purse',
           'purse_note': 'Starting wealth; coins are not tracked during play yet.', 'nothing_equipped': 'Nothing equipped.',
           'class_resources': 'Class resources', 'prepared_by_level': 'Prepared spells', 'cantrip_level': 'Cantrips',
           'spell_level': 'Level', 'features': 'Features', 'manage_resources': 'Manage resources and rests',
           'background_known': 'Known background', 'gm_information': 'From the GM', 'private_only': 'Visible to you only',
           'party_info': 'Shared with the party', 'add_note': 'Give information', 'title': 'Title', 'body': 'Text',
           'visibility': 'Visibility', 'private': 'This player only', 'party': 'Whole party', 'journal': 'Revision log',
           'no_notes': 'No information from the GM yet.', 'portrait': 'Portrait', 'quantity_short': '×',
           'portrait_proposal': 'New portrait in the universe style', 'portrait_old': 'Current portrait',
           'portrait_new': 'New portrait', 'portrait_keep': 'Keep the old one', 'portrait_take': 'Take the new one',
           'portrait_propose': 'Propose a new portrait in the universe style',
           'portrait_propose_note': 'The player sees both portraits and chooses.'},
    'fr': {'stats': 'Stats', 'spells_tab': 'Sorts', 'story': 'Histoire', 'xp': 'XP', 'xp_untracked': 'non suivie',
           'ac': 'CA', 'initiative': 'Init.', 'speed': 'Vitesse', 'ft': 'pi', 'modifier': 'Modificateur', 'score': 'Valeur',
           'saves': 'Jets de sauvegarde', 'skills': 'Compétences maîtrisées', 'other_skills': 'Autres compétences', 'roll': 'Lancer',
           'dice_mode': 'Dés', 'dice_auto': 'Automatique', 'dice_manual': 'Vrais dés', 
           'modifier_added': 'Modificateur ajouté automatiquement', 'total': 'Total',
           'roll_again': 'Relancer', 'back_sheet': 'Retour à la fiche', 'unavailable_bonus': 'Modificateur indisponible',
           'proposals': 'Proposé par le MJ', 'accept': 'Accepter', 'already_done': 'Déjà fait', 'reject': 'Refuser',
           'proposal_pending': 'En attente du joueur', 'propose': 'Proposer une modification', 'propose_note': 'Le joueur confirme avant tout changement.',
           'message': 'Message au joueur', 'kind': 'Modification', 'value': 'Valeur (quantité ou référence)',
           'add_item': 'Donner un objet', 'remove_item': 'Retirer un objet', 'equipped_slots': 'Équipé', 'bag': 'Sac',
           'filter': 'Filtrer', 'filter_placeholder': 'Nom de l’objet', 'examine': 'Examiner', 'purse': 'Bourse',
           'purse_note': 'Richesse de départ ; les pièces ne sont pas encore suivies en jeu.', 'nothing_equipped': 'Rien d’équipé.',
           'class_resources': 'Ressources de classe', 'prepared_by_level': 'Sorts préparés', 'cantrip_level': 'Sorts mineurs',
           'spell_level': 'Niveau', 'features': 'Capacités', 'manage_resources': 'Gérer ressources et repos',
           'background_known': 'Background connu', 'gm_information': 'Donné par le MJ', 'private_only': 'Visible par toi seul',
           'party_info': 'Connu du groupe', 'add_note': 'Donner une information', 'title': 'Titre', 'body': 'Texte',
           'visibility': 'Visibilité', 'private': 'Ce joueur seul', 'party': 'Tout le groupe', 'journal': 'Journal des révisions',
           'no_notes': 'Aucune information du MJ pour l’instant.', 'portrait': 'Portrait', 'quantity_short': '×',
           'portrait_proposal': 'Nouveau portrait au style de l’univers', 'portrait_old': 'Portrait actuel',
           'portrait_new': 'Nouveau portrait', 'portrait_keep': 'Garder l’ancien', 'portrait_take': 'Prendre le nouveau',
           'portrait_propose': 'Proposer un nouveau portrait au style de l’univers',
           'portrait_propose_note': 'Le joueur voit les deux portraits et choisit.'},
}


class Raw(dict):
    """Names by identifier; an identifier the module does not name shows as itself."""
    def __missing__(self, key):
        return key


def display(module, lang):
    """Names and labels the pages show, read from the edition's rules module (`rules_module.module_view`, None when
    rpg-rules does not answer: identifiers are then shown as they are)."""
    view = module or {'abilities': [], 'skills': [], 'modes': [], 'coins': [], 'rests': [], 'die': None}
    long_ids = {value: key for key, value in ability_ids(view).items()}
    modes = view['modes'] or [{'id': 'normal', 'label': 'normal'}]  # the only mode `POST /rolls` takes without a module
    rests = view['rests'] or [{'id': key, 'label': key} for key in REST_KINDS]
    die = view['die'] or DIE[lang]
    by_id = {item['id']: item for item in view['abilities']}
    names = Raw({long: by_id[short]['label'] for short, long in long_ids.items()})
    return {
        'ability_short': Raw({long: by_id[short]['abbreviation'] for short, long in long_ids.items()}),
        'ability_names': names,
        'skill_names': Raw({item['id']: item['label'] for item in view['skills']}),
        'skills': [{'name': item['id'], 'ability': long_ids.get(item['ability'], item['ability'])}
                   for item in view['skills']] or None,
        'modes': modes, 'mode_labels': Raw({item['id']: item['label'] for item in modes}),
        'rests': rests, 'coins': view['coins'],
        'text': {key: value.format(die=die, modes=OR[lang].join(item['label'].lower() for item in modes if item['id'] != 'normal'))
                 for key, value in DICE_TEXT[lang].items()},
        'names': names,
    }


def signed(value):
    return '—' if value is None else ('+' if value >= 0 else '−') + str(abs(value))


def check_label(check, t, shown):
    kind, _, name = check.partition('/')
    if check == 'initiative':
        return t['initiative']
    if kind == 'skill':
        return shown['skill_names'][name]
    ability = shown['ability_names'][name]
    return ability if kind == 'ability' else t['saves'] + ' · ' + ability


def hero(character, labels):
    """Header values; anything the core does not compute stays None and shows as a dash."""
    data = character.get('data') or {}
    origin = data.get('creation') or data.get('module_choices') or data  # module_choices: rules-module sheet (YVE-505)
    derived = character.get('derived') or {}
    state = character.get('state') or {}
    combat = character.get('combat') or {}
    classes = data.get('progression', {}).get('class_levels') or ([origin['class_ref']] if origin.get('class_ref') else [])
    class_text = ' / '.join(labels.get(ref) or ref.split('/')[-1].replace('-', ' ').title()
                            for ref in dict.fromkeys(classes))
    species = origin.get('species_ref') or origin.get('ancestry_ref') or character.get('species_ref')
    hp_max = derived.get('hit_points', derived.get('hp_max'))
    return {'initial': (character.get('name') or '?')[:1].upper(), 'portrait': character.get('portrait_asset'),
            'species': labels.get(species) or (species or '').split('/')[-1].replace('-', ' ').title(),
            'classes': class_text or None,
            'level': derived.get('total_level', origin.get('level', derived.get('level', character.get('level')))),
            'hp': state.get('hp_current'), 'hp_max': hp_max, 'hp_temp': state.get('hp_temporary') or 0,
            'hp_percent': int(100 * state['hp_current'] / hp_max) if state.get('hp_current') is not None and hp_max else None,
            # Progression sheets carry their armour class in `combat` (YVE-537), the simple adapter in `derived`.
            'ac': combat['armor_class'] if combat.get('armor_class') is not None else derived.get('armor_class'),
            'initiative': combat.get('initiative_bonus'),
            'speed': combat.get('walk_speed_ft'), 'xp': None}


def stats(character, bonuses, skills=None):
    progression = (character.get('data') or {}).get('progression') or {}
    by_check = {item['check']: item for item in bonuses.get('items', [])}
    trained = set(progression.get('skill_proficiencies', []))
    pairs = [(item['name'], item['ability']) for item in skills] if skills else list(SKILL_ABILITIES.items())
    skills = [{'name': name, 'ability': ability, 'check': 'skill/' + name, 'trained': name in trained,
               'expertise': name in progression.get('expertise', []),
               'bonus': by_check.get('skill/' + name, {}).get('bonus')} for name, ability in pairs]
    return {'by_check': by_check, 'trained_skills': [s for s in skills if s['trained']],
            'other_skills': [s for s in skills if not s['trained']],
            'scores': progression.get('abilities') or (character.get('data') or {}).get('creation', {}).get('abilities', {})}


def inventory(character, labels, query, coins=()):
    state = character.get('state') or {}
    items = state.get('inventory') or (character.get('data') or {}).get('creation', {}).get('equipment', {}).get('items', [])
    needle = (query or '').strip().lower()
    named = [dict(item, label=labels.get(item['ref']) or item['ref'].split('/')[-1].replace('-', ' ').title()) for item in items]
    bag = [item for item in named if not item.get('equipped') and (not needle or needle in item['label'].lower())]
    cp = (character.get('data') or {}).get('creation', {}).get('equipment', {}).get('currency_cp')
    purse = None if cp is None else change(cp, coins)
    return {'equipped': [item for item in named if item.get('equipped')], 'bag': bag, 'purse': purse,
            'item_total': len(named), 'query': query or ''}


def change(amount, coins):
    """`amount` (in the smallest coin) as the module's change coins, largest first: `[{'id', 'abbreviation', 'amount'}]`."""
    parts = []
    for coin in sorted(coins, key=lambda coin: -coin['value']):
        count, amount = divmod(amount, coin['value'])
        parts.append({'id': coin['id'], 'abbreviation': coin['abbreviation'], 'amount': count})
    return parts or [{'id': 'cp', 'abbreviation': 'cp', 'amount': amount}]


def spells(character, entities):
    data = character.get('data') or {}
    progression = data.get('progression') or {}
    derived = character.get('derived') or {}
    state = character.get('state') or {}
    by_level = {}
    for cls in progression.get('classes', {}).values():
        groups = cls.get('spells', {})
        for ref in groups.get('cantrips', []) + groups.get('prepared', []) + cls.get('always_prepared', []):
            level = entities.get(ref, {}).get('data', {}).get('level')
            by_level.setdefault(level if isinstance(level, int) else 99, set()).add(ref)
    for ref in progression.get('species_spells', []) + progression.get('origin_spells', []):
        ref = ref if isinstance(ref, str) else ref.get('ref') if isinstance(ref, dict) else None
        if ref:
            level = entities.get(ref, {}).get('data', {}).get('level')
            by_level.setdefault(level if isinstance(level, int) else 99, set()).add(ref)
    spent = (state.get('spent') or {}).get('class_resources', {})
    resources = [{'ref': ref, 'remaining': remaining, 'maximum': remaining + spent.get(ref, 0) if ref in spent else None}
                 for ref, remaining in (state.get('class_resources') or {}).items()]
    slots = [{'level': index + 1, 'maximum': maximum,
              'remaining': (state.get('spell_slots') or derived.get('spell_slots'))[index]}
             for index, maximum in enumerate(derived.get('spell_slots') or []) if maximum]
    pact = derived.get('pact_magic')
    features = [{'class_ref': ref, 'features': info.get('features', []) + info.get('subclass_features', [])}
                for ref, info in (derived.get('classes') or {}).items()]
    feats = [feat['ref'] if isinstance(feat, dict) else feat for feat in progression.get('feats', [])]
    return {'spell_levels': sorted((level, sorted(refs)) for level, refs in by_level.items()),
            'class_resources': resources, 'slots': slots,
            'pact': {'level': pact['level'], 'maximum': pact['count'], 'remaining': state.get('pact_slots', pact['count'])} if pact else None,
            'features': features, 'feats': feats}


def change_body(kind, value):
    """Typed proposal change from the GM form; REST validates it again."""
    field = CHANGE_FIELDS.get(kind)
    if field is None:
        raise ValueError('Unknown change')
    if field == 'amount':
        return {'kind': kind, 'amount': int(value)}
    ref = value.strip()
    if kind in ('add_item', 'remove_item'):
        ref = ref if ref.startswith('equipment/') else 'equipment/' + ref
        return {'kind': kind, 'ref': ref, 'quantity': 1}
    return {'kind': kind, 'ref': ref if ref.startswith('condition/') else 'condition/' + ref}
