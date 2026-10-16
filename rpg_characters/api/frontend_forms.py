"""Server-built bounded choice forms; submitted values always pass REST validators."""
from copy import deepcopy

from rpg_characters.core.character import ABILITIES


def label(ref, labels):
    if not isinstance(ref, str): return '—'
    return labels.get(ref) or ref.split('/')[-1].replace('_', ' ').replace('-', ' ').title()


def set_value(value, path, selected):
    target = value
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = selected


def creation_form(options, class_ref, species_ref, background_ref):
    rules = options['creation']
    cls = rules['classes'].get(class_ref)
    species = rules['species'].get(species_ref)
    background = rules['backgrounds'].get(background_ref)
    if cls is None or species is None or background is None:
        raise ValueError('Unknown origin')
    data = {'class_ref': class_ref, 'species_ref': species_ref, 'background_ref': background_ref,
            'size': species['sizes'][0], 'class_skills': cls['skills']['options'][:cls['skills']['count']],
            'ability_method': 'standard_array', 'base_abilities': dict(zip(ABILITIES, options['standard_array'])),
            'background_increases': dict(zip(background['ability_options'][:2], [2, 1])),
            'languages': rules['languages']['choose']['options'][:rules['languages']['choose']['count']],
            'species_choices': {}, 'background_choices': {}, 'class_choices': {}, 'feats': [], 'spells': {},
            'equipment_alternatives': {'class': list(cls['equipment'])[-1], 'background': 'B'}}
    fields = []

    def field(path, kind, group, choices=None, count=None, minimum=None, maximum=None):
        cursor = data
        for key in path: cursor = cursor[key]
        fields.append({'name': '.'.join(str(key) for key in path), 'path': path, 'kind': kind,
                       'group': group, 'options': list(choices or []), 'selected': deepcopy(cursor),
                       'count': count, 'minimum': minimum, 'maximum': maximum})

    def selection(path, rule, group):
        selected = rule['options'][:rule['count']]
        set_value(data, path, selected)
        field(path, 'multiple', group, rule['options'], rule['count'])

    field(('size',), 'select', 'origin', species['sizes'])
    field(('class_skills',), 'multiple', 'class', cls['skills']['options'], cls['skills']['count'])
    field(('ability_method',), 'select', 'abilities', ['standard_array', 'point_buy'])
    for ability in ABILITIES:
        field(('base_abilities', ability), 'number', 'abilities', minimum=8, maximum=18)
    for ability in background['ability_options']:
        data['background_increases'].setdefault(ability, 0)
        field(('background_increases', ability), 'number', 'increases', minimum=0, maximum=2)
    field(('languages',), 'multiple', 'languages', rules['languages']['choose']['options'], rules['languages']['choose']['count'])
    for group, entry in [('species_choices', species), ('background_choices', background)]:
        for key, rule in entry['choices'].items():
            data[group][key] = rule['options'][:rule['count']]
            if key == 'origin_feat':
                # Human origin feat fixed to Skilled in this initial screen, displayed explicitly.
                if 'feat/skilled' in rule['options']:
                    data[group][key] = ['feat/skilled']
                continue
            field((group, key), 'multiple', 'origin', rule['options'], rule['count'])
    all_skills = set(data['class_skills'] + background['skills'] + data['species_choices'].get('skill', []) + data['species_choices'].get('keen_senses', []))
    feat_refs = [background['feat']['ref'], *data['species_choices'].get('origin_feat', [])]
    for index, ref in enumerate(feat_refs):
        feat = rules['feats'][ref]
        data['feats'].append({'ref': ref, 'choices': {}, 'spells': {}})
        for key, rule in feat['choices'].items():
            data['feats'][index]['choices'][key] = rule['options'][:rule['count']]
            if key == 'spell_list' and background['feat'].get('spell_list'):
                data['feats'][index]['choices'][key] = [background['feat']['spell_list']]
            else:
                field(('feats', index, 'choices', key), 'multiple', 'feats', rule['options'], rule['count'])
        chosen = data['feats'][index]['choices']
        all_skills.update(ref for ref in chosen.get('proficiencies', []) if ref in rules['skills'])
        for key, rule in feat.get('spells_by_list', {}).get(chosen.get('spell_list', [None])[0], {}).items():
            data['feats'][index]['spells'][key] = rule['options'][:rule['count']]
            field(('feats', index, 'spells', key), 'multiple', 'spells', rule['options'], rule['count'])
    granted_languages = ['common', *data['languages'], *cls.get('granted_languages', [])]
    for key, rule in cls['choices'].items():
        if rule.get('requires'):
            continue
        choices = list(rule['options'])
        if rule.get('subset_of') == 'skill_proficiencies':
            choices = [ref for ref in choices if ref in all_skills]
        if rule.get('exclude_granted'):
            choices = [ref for ref in choices if ref not in granted_languages]
        data['class_choices'][key] = choices[:rule['count']]
        field(('class_choices', key), 'multiple', 'class', choices, rule['count'])
    if 'spellbook' in cls['spells']:
        rule = cls['spells']['spellbook']
        data['spells']['spellbook'] = rule['options'][:rule['count']]
    for key, rule in cls['spells'].items():
        if key == 'always_prepared':
            continue
        count = rule['count']
        for choice, counts in rule.get('count_by_choice', {}).items():
            count = counts[data['class_choices'][choice][0]]
        choices = data['spells'].get('spellbook', []) if rule.get('subset_of') == 'spellbook' else rule['options']
        data['spells'][key] = choices[:count]
        field(('spells', key), 'multiple', 'spells', choices, count)
    return data, fields


def submitted_choices(defaults, fields, form):
    choices = deepcopy(defaults)
    allowed = {field['name'] for field in fields} | {'class_ref', 'species_ref', 'background_ref', 'name', 'universe', 'campaign_ref', 'operation_id', 'csrf_token'}
    if set(form) - allowed:
        raise ValueError('Invalid field')
    for field in fields:
        values = form.get(field['name'], [])
        if field['kind'] == 'multiple':
            selected = values
            if len(selected) != field['count'] or len(set(selected)) != len(selected) or not set(selected) <= set(field['options']):
                raise ValueError('Invalid selection')
        else:
            if len(values) != 1:
                raise ValueError('Missing value')
            selected = int(values[0]) if field['kind'] == 'number' else values[0]
            if field['kind'] == 'select' and selected not in field['options']:
                raise ValueError('Invalid selection')
        set_value(choices, field['path'], selected)
    choices['background_increases'] = {key: value for key, value in choices['background_increases'].items() if value}
    return choices
