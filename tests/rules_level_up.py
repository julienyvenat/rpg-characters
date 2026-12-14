# Copie de rpg-rules rpg_rules/core/level_up.py (faux moteur des tests, imports adaptés).
# tests/test_level_up_assistant.py vérifie qu'elle reste identique quand rpg-rules est voisin.
"""Montée de niveau guidée (CDC XP et montée de niveau, lot 2 : XP-9, XP-10).

Le moteur publie ce qu'apporte le niveau suivant d'une classe (aptitudes, points de vie,
bonus de maîtrise) et les choix disponibles, champ par champ ; il vérifie ensuite chaque
choix, puis la montée complète avec ``validate_level_transition``. L'état reçu est celui
que le service des fiches a déjà validé ; rien n'est stocké ici et aucun dé n'est lancé.

Un champ porte un nom à points (``feat.increases.strength``, ``invocations.0.ref``) et une
étape de l'assistant : ``subclass``, ``features``, ``feat`` ou ``spells``.
"""
import re
from copy import deepcopy

def require_capability(catalog, capability):  # le faux moteur reçoit le catalogue déjà vérifié
    return None


from rpg_characters.core.progression_choices import validate_feat_grant
from rpg_characters.core.progression_transition import validate_level_transition

STEPS = ('hit_points', 'subclass', 'features', 'feat', 'spells')
MESSAGES = {
    'unknown_field': {'en': 'This choice is not offered at this level.', 'fr': "Ce choix n'est pas proposé à ce niveau."},
    'missing': {'en': 'Make this choice first.', 'fr': "Fais d'abord ce choix."},
    'not_allowed': {'en': 'The rules do not allow this option here.', 'fr': "Les règles n'autorisent pas cette option ici."},
    'count': {'en': 'Wrong number of selected options.', 'fr': "Nombre d'options choisies incorrect."},
    'out_of_range': {'en': 'Value outside the allowed range.', 'fr': 'Valeur hors des limites permises.'},
    'invalid': {'en': 'Invalid hit point choice.', 'fr': 'Choix des points de vie invalide.'},
    'rules': {'en': 'The rules refuse this level-up.', 'fr': 'Les règles refusent cette montée de niveau.'},
}
HEADING = re.compile(r'^#{3,4} (?:Level|Niveau) (\d+)\s?: (.+)$', re.M)


def _step(name):
    head = name.split('.')[0]
    if head == 'subclass_ref':
        return 'subclass'
    if head == 'feat':
        return 'feat'
    if head in ('spells', 'savant_spells', 'style_cantrips', 'arcanum'):
        return 'spells'
    return 'features'


def _set(value, path, selected):
    for key in path[:-1]:
        value = value[key]
    value[path[-1]] = selected


def _features(repo, edition, kind, ref, ids, level, lang):
    """Nom et texte de chaque aptitude, d'après les titres « Level N: … » de l'entité."""
    named = []
    if repo is not None and ids:
        entity = repo.get_entity(edition, kind, ref.split('/', 1)[1], lang)['data']
        text = entity.get('text_md') or ''
        text = text.get(lang, '') if isinstance(text, dict) else text
        matches = list(HEADING.finditer(text))
        here = [(match, matches[i + 1].start() if i + 1 < len(matches) else len(text))
                for i, match in enumerate(matches) if int(match.group(1)) == level]
        if len(here) == len(ids):
            named = [{'name': match.group(2).strip(), 'text': text[match.end():end].strip()[:1200]}
                     for match, end in here]
    return [{'id': feature, **(named[i] if named else {'name': feature.replace('-', ' ').capitalize(), 'text': ''})}
            for i, feature in enumerate(ids)]


def level_up_options(rules, entities, labels, state, class_ref, *, selections=None, lang='en', repo=None,
                     edition=None):
    """Ce qu'apporte le niveau suivant de ``class_ref`` et ses choix, avec les valeurs par défaut."""
    selections = {} if selections is None else selections
    if not isinstance(selections, dict):
        raise ValueError('Invalid selections')
    registry, domains = rules['progression'], rules['progression_choices']
    levels = state.get('class_levels') if isinstance(state, dict) else None
    if (not isinstance(levels, list) or not 1 <= len(levels) < 20 or not isinstance(class_ref, str)
            or class_ref not in domains['classes']):
        raise ValueError('Invalid progression state or class')
    change, fields = {'class_ref': class_ref}, []

    def control(path, options, count=None, previous=(), *, kind='multiple', minimum=None, maximum=None):
        name = '.'.join(map(str, path))
        options = list(options)
        chosen = selections.get(name)
        if kind == 'number':
            value = chosen if type(chosen) is int and minimum <= chosen <= maximum else previous
        elif kind == 'select':
            default = previous if previous in options else options[0] if options else ''
            value = chosen if chosen in options else default
        else:
            default = [v for v in previous if v in options]
            default += [v for v in options if v not in default]
            default = default[:count] if count is not None else default
            value = (chosen if isinstance(chosen, list) and all(isinstance(v, str) for v in chosen)
                     and set(chosen) <= set(options) else default)
        _set(change, path, deepcopy(value))
        fields.append({'name': name, 'step': _step(name), 'kind': kind, 'options': options, 'count': count,
                       'selected': deepcopy(value), 'minimum': minimum, 'maximum': maximum})
        return value

    level = levels.count(class_ref) + 1
    cls = domains['classes'][class_ref]
    old = state['classes'].get(class_ref, {})
    subref = state['subclasses'].get(class_ref)
    if level == 3:
        subref = control(('subclass_ref',), cls['subclass']['options'], kind='select')
    sub = domains['subclasses'].get(subref, {})
    context = dict(skill_proficiencies=list(state['skill_proficiencies']), expertise=list(state['expertise']),
                   granted=list(state['languages']), feats=[f['ref'] for f in state['feats']], entities=entities)
    for current in state['classes'].values():
        for source in ('choices', 'additional', 'subclass_choices'):
            context['feats'].extend(current.get(source, {}).get('fighting_style', []))
        context['feats'].extend(f['ref'] for f in current.get('invocation_feats', []))
    if cls['spells_by_class_level']:
        context['individual_bard_level_slots'] = cls['spells_by_class_level'][str(level)]['maximum_spell_level']

    def domain(path, rule, previous=()):
        options = list(rule['options'])
        if 'subset_of' in rule:
            options = [v for v in options if v in context.get(rule['subset_of'], [])]
        for flag, source in [('exclude_granted', 'granted'), ('exclude_prepared', 'prepared'),
                             ('exclude_already_expertise', 'expertise'), ('exclude_existing_feats', 'feats')]:
            if rule.get(flag):
                options = [v for v in options if v not in context.get(source, [])]
        if 'maximum_spell_level' in rule:
            maximum = rule['maximum_spell_level']
            if isinstance(maximum, str):
                maximum = context[maximum]
            options = [v for v in options if v in entities and entities[v]['data']['level'] <= maximum
                       and (rule.get('allow_cantrips') or entities[v]['data']['level'] > 0)]
        return control(path, options, rule['count'], previous)

    change['choices'] = {}
    choice_rules = dict(cls['additional_choices_by_class_level'].get(str(level), {}))
    choice_rules.update(sub.get('choices_by_class_level', {}).get(str(level), {}))
    if level == 1:
        choice_rules.update({k: v for k, v in cls['level_one_choices'].items()
                             if k not in ('weapon_mastery', 'invocation', 'tome_cantrips', 'tome_rituals', 'tools')})
        choice_rules.update({'multiclass_' + k: v for k, v in
                             registry['classes'][class_ref]['multiclass_grants']['choices'].items()})
    # Wizard mastery choices reference the final spellbook; expose its domain before those choices.
    spellrule = cls['spells_by_class_level'].get(str(level))
    book = []
    if class_ref == 'class/wizard':
        change['spells'] = {}
        options = [s for s in domains['spell_lists'][spellrule['list_ref']]
                   if 1 <= entities[s]['data']['level'] <= spellrule['maximum_spell_level']]
        oldbook = old.get('spells', {}).get('spellbook', [])
        savant_rule = sub.get('spellbook_grants_by_class_level', {}).get(str(level))
        savant = []
        if savant_rule:
            context['granted'] = oldbook
            savant = domain(('savant_spells',), savant_rule)
        count = len(set(oldbook + savant)) + spellrule['spellbook_grants']
        book = control(('spells', 'spellbook'), options, count, oldbook + savant)
        context['spellbook'] = book
    for key in sorted(choice_rules, key=lambda key: key == 'expertise'):
        context['granted'] = context['skill_proficiencies'] if key in ('skill', 'skills', 'multiclass_skill') else state['languages']
        chosen = domain(('choices', key), choice_rules[key])
        if key in ('skill', 'skills', 'multiclass_skill'):
            context['skill_proficiencies'] += chosen
        if key == 'expertise':
            context['expertise'] += chosen
    class_choices = dict(old.get('choices', {}))
    if level == 1:
        class_choices.update(change['choices'])
    additional = dict(old.get('additional', {})) | change['choices']
    subchoices = dict(old.get('subclass_choices', {})) | change['choices']
    if spellrule:
        change.setdefault('spells', {})
        always = list(spellrule['always_prepared'])
        for n, spells in sub.get('always_prepared_by_class_level', {}).items():
            if int(n) <= level:
                always.extend(spells)
        if 'always_prepared_by_land' in sub:
            for n, spells in sub['always_prepared_by_land'][subchoices['land'][0]].items():
                if int(n) <= level:
                    always.extend(spells)
        for key in ('magical_discoveries', 'spell_mastery_1', 'spell_mastery_2', 'signature_spells'):
            always.extend(additional.get(key, []))
            always.extend(subchoices.get(key, []))
        cantrips = [s for s in domains['spell_lists'][spellrule['list_ref']] if entities[s]['data']['level'] == 0]
        count = spellrule['cantrips']
        for key, bonuses in spellrule.get('cantrip_bonus_by_choice', {}).items():
            count += bonuses[class_choices[key][0]]
        control(('spells', 'cantrips'), cantrips, count, old.get('spells', {}).get('cantrips', []))
        prepared = list(dict.fromkeys(s for ls in spellrule.get('prepared_lists', [spellrule['list_ref']])
                                      for s in domains['spell_lists'][ls]
                                      if 1 <= entities[s]['data']['level'] <= spellrule['maximum_spell_level']
                                      and s not in always))
        if class_ref == 'class/wizard':
            prepared = [s for s in prepared if s in book]
        control(('spells', 'prepared'), prepared, spellrule['prepared'], old.get('spells', {}).get('prepared', []))
        context['prepared'] = (list(state.get('origin_spells', [])) + change['spells']['cantrips']
                               + change['spells']['prepared'] + always)
        context['known_warlock_cantrips'] = change['spells']['cantrips']
    for key in ('weapon_mastery', 'metamagic', 'wild_shapes'):
        if key not in cls or key in ('metamagic', 'wild_shapes') and level < 2:
            continue
        rule = cls[key]
        control((key,), rule.get('options_by_class_level', {}).get(str(level), rule.get('options', [])),
                rule['counts_by_class_level'][str(level)], old.get(key, []))
    if 'style_cantrips' in cls and additional.get('fighting_style', [None])[0] == cls['style_cantrips']['requires_style']:
        domain(('style_cantrips',), cls['style_cantrips'], old.get('style_cantrips', []))

    def feat_instance(path, ref):
        rule = domains['feats'][ref]
        instance = {'ref': ref, 'choices': {}, 'spells': {}, 'increases': {}}
        _set(change, path, instance)
        inc = rule['ability_increases']
        if inc:
            default = next((a for a in inc['abilities']
                            if state['abilities'][a] + max(inc['patterns'][0]) <= inc['maximum']), None)
            for ability in inc['abilities']:
                control((*path, 'increases', ability), [], kind='number',
                        previous=max(inc['patterns'][0]) if ability == default else 0, minimum=0,
                        maximum=min(max(max(p) for p in inc['patterns']), inc['maximum'] - state['abilities'][ability]))
        if rule['category'] == 'origin':
            origin = rule['choices']
            for key, choice in origin['choices'].items():
                domain((*path, 'choices', key), choice)
            spell_list = instance['choices'].get('spell_list', [None])[0]
            for key, choice in origin.get('spells_by_list', {}).get(spell_list, {}).items():
                domain((*path, 'spells', key), choice)
        return instance

    if 'invocations' in cls:
        registry_inv = cls['invocations']
        change['invocations'], change['invocation_feats'] = [], []
        eligible = [key for key, rule in registry_inv['options'].items() if rule['minimum_class_level'] <= level]
        previous = old.get('invocations', [])
        chosen_names = []
        for index in range(registry_inv['counts_by_class_level'][str(level)]):
            change['invocations'].append({'ref': '', 'choices': {}})
            candidate = previous[index]['ref'] if index < len(previous) else next((
                key for key in eligible if key not in chosen_names and not registry_inv['options'][key]['requires_invocations']
                and not registry_inv['options'][key]['choices']), eligible[0])
            name = control(('invocations', index, 'ref'), eligible, kind='select', previous=candidate)
            chosen_names.append(name)
            instance = change['invocations'][index]
            for key, rule in registry_inv['options'][name]['choices'].items():
                retained = (previous[index]['choices'].get(key, [])
                            if index < len(previous) and previous[index]['ref'] == name else [])
                domain(('invocations', index, 'choices', key), rule, retained)
            if name == 'lessons_of_the_first_ones':
                featref = instance['choices']['origin_feat'][0]
                retained = next((f for f in old.get('invocation_feats', []) if f['ref'] == featref), None)
                change['invocation_feats'].append({})
                if retained:
                    change['invocation_feats'][-1] = deepcopy(retained)
                else:
                    feat_instance(('invocation_feats', len(change['invocation_feats']) - 1), featref)
        arcanum = registry_inv['arcanum']['grants_by_class_level']
        if any(int(n) <= level for n in arcanum):
            change['arcanum'] = {}
            for n, rule in arcanum.items():
                if int(n) <= level:
                    domain(('arcanum', n), rule, old.get('arcanum', {}).get(n, []))
    if str(level) in cls['feat_grants_by_class_level']:
        change['feat'] = {'ref': ''}
        available = [ref for ref in cls['feat_grants_by_class_level'][str(level)]['options']
                     if domains['feats'][ref]['minimum_total_level'] <= len(levels) + 1]
        feat = control(('feat', 'ref'), available, kind='select', previous='feat/ability-score-improvement')
        feat_instance(('feat',), feat)
    for feat in [change.get('feat'), *change.get('invocation_feats', [])]:
        if feat and 'increases' in feat:
            feat['increases'] = {k: v for k, v in feat['increases'].items() if v}

    cls_table = registry['classes'][class_ref]
    die = cls_table['hit_die']
    con = (state['abilities']['constitution'] - 10) // 2
    minimum = registry['hp']['minimum_per_level']
    subclass_ids = registry['subclasses'][subref]['features_by_level'][str(level)] if subref else []
    edition = edition or (repo.default_edition() if repo is not None else None)
    gains = {
        'features': _features(repo, edition, 'class', class_ref, cls_table['levels'][str(level)]['features'], level, lang),
        'subclass_features': _features(repo, edition, 'subclass', subref, subclass_ids, level, lang) if subref else [],
        'proficiency_bonus': rules['proficiency_by_level'][str(len(levels) + 1)],
        'hit_points': {'die': die, 'fixed': die // 2 + 1, 'constitution_modifier': con, 'minimum_per_level': minimum,
                       'average': max(minimum, die // 2 + 1 + con),
                       'roll': {'minimum': max(minimum, 1 + con), 'maximum': max(minimum, die + con)}},
    }
    return {'class_ref': class_ref, 'class_level': level, 'level': len(levels) + 1,
            'class_label': labels.get(class_ref), 'subclass_ref': subref,
            'steps': [step for step in STEPS if step == 'hit_points' or any(f['step'] == step for f in fields)],
            'gains': gains, 'fields': fields, 'change': change}


def _field_error(field, value):
    if field['kind'] == 'number':
        return None if type(value) is int and field['minimum'] <= value <= field['maximum'] else 'out_of_range'
    if field['kind'] == 'select':
        return None if isinstance(value, str) and value in field['options'] else 'not_allowed'
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value) or not set(value) <= set(field['options']):
        return 'not_allowed'
    if len(set(value)) != len(value) or field['count'] is not None and len(value) != field['count']:
        return 'count'
    return None


def check_level_up(rules, entities, state, class_ref, selections, *, complete=False, hit_points=None, lang='en'):
    """Vérifie des choix (une étape) ou, avec ``complete``, la montée entière par le validateur du moteur."""
    options = level_up_options(rules, entities, {}, state, class_ref, selections=selections)
    fields = {field['name']: field for field in options['fields']}
    errors = []

    def error(field, code, reason=None):
        errors.append({'field': field, 'code': code, 'message': MESSAGES[code][lang if lang in ('en', 'fr') else 'en'],
                       **({'reason': reason} if reason else {})})

    for name, value in selections.items():
        if name not in fields:
            error(name, 'unknown_field')
        else:
            code = _field_error(fields[name], value)
            if code:
                error(name, code)
    if complete:
        for name in fields:
            if name not in selections:
                error(name, 'missing')
    change = deepcopy(options['change'])
    if hit_points is not None:
        die = rules['progression']['classes'][class_ref]['hit_die']
        if not (hit_points == {'method': 'average'} or isinstance(hit_points, dict)
                and set(hit_points) == {'method', 'roll'} and hit_points['method'] == 'roll'
                and type(hit_points['roll']) is int and 1 <= hit_points['roll'] <= die):
            error('hit_points', 'invalid')
        change['hit_points'] = deepcopy(hit_points)
    feat_fields = [name for name in fields if fields[name]['step'] == 'feat']
    if not errors and not complete and feat_fields and all(name in selections for name in feat_fields):
        # Le don se vérifie dès son étape : prérequis de niveau, d'aptitude et de caractéristique.
        levels = state['class_levels'] + [class_ref]
        registry = rules['progression']['classes']
        features = [feature for ref in set(levels) for n in range(1, levels.count(ref) + 1)
                    for feature in registry[ref]['levels'][str(n)]['features']]
        try:
            validate_feat_grant(rules['progression_choices'], change['feat'], total_level=len(levels),
                                abilities=state['abilities'], features=features, previous=state['feats'])
        except (ValueError, KeyError, TypeError) as exc:
            error('feat.ref', 'rules', str(exc))
    result = {'valid': not errors, 'errors': errors, 'class_level': options['class_level'], 'level': options['level']}
    if complete and not errors:
        try:
            after = validate_level_transition(rules, entities, state, change)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            error(None, 'rules', str(exc))
            result['valid'] = False
        else:
            result.update(change=change, summary=after['summary'], abilities=after['abilities'])
    return result


def _catalog(repo, edition, lang, version):
    data = repo.character_mechanics(edition, lang, version)['data']
    require_capability(data, 'progression_transitions')
    return data


def _provenance(data):
    return {key: data[key] for key in ('edition_id', 'version', 'sha256')}


def _payload(payload, *keys):
    if not isinstance(payload, dict) or set(payload) - set(keys) or not isinstance(payload.get('state'), dict):
        raise ValueError('Invalid level-up request')
    return payload


def options_endpoint(repo, edition, payload, lang='en', version=None):
    payload = _payload(payload, 'state', 'class_ref', 'selections')
    data = _catalog(repo, edition, lang, version)
    mechanics = data['mechanics']
    try:
        result = level_up_options(mechanics['rules'], mechanics['entities'], data['labels'], payload['state'],
                                  payload.get('class_ref'), selections=payload.get('selections'), lang=lang,
                                  repo=repo, edition=edition)
    except (KeyError, TypeError, IndexError, AttributeError):
        raise ValueError('Invalid progression state') from None
    return repo.bundle(result | {'provenance': _provenance(data)}, edition, lang)


def check_endpoint(repo, edition, payload, lang='en', version=None):
    payload = _payload(payload, 'state', 'class_ref', 'selections', 'complete', 'hit_points')
    if not isinstance(payload.get('selections', {}), dict) or type(payload.get('complete', False)) is not bool:
        raise ValueError('Invalid level-up request')
    data = _catalog(repo, edition, lang, version)
    mechanics = data['mechanics']
    try:
        result = check_level_up(mechanics['rules'], mechanics['entities'], payload['state'], payload.get('class_ref'),
                                payload.get('selections', {}), complete=payload.get('complete', False),
                                hit_points=payload.get('hit_points'), lang=lang)
    except (KeyError, TypeError, IndexError, AttributeError):
        raise ValueError('Invalid progression state') from None
    return repo.bundle(result | {'provenance': _provenance(data)}, edition, lang)
