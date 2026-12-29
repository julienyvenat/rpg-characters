"""Web creation of a rules-module sheet (YVE-505): two steps, no script. Step 1 picks ancestry, heritage, background and
class; step 2 shows what they leave to choose, prefilled with the ready-made choices (`default_choices`), so a player
can create the character in one more click. The service validates everything again (`module_sheet.build`)."""
from rpg_characters.core.module_sheet import default_choices, skill_choice

PICKS = ('ancestry_ref', 'heritage_ref', 'background_ref', 'class_ref')
LISTS = ('ancestry_boosts', 'background_boosts', 'free_boosts', 'skills', 'weapons')
SINGLES = ('key_attribute', 'ancestry_feat', 'class_feat', 'armor_ref')


def named(creation, refs):
    names = creation.get('names') or {}
    return sorted(({'ref': ref, 'name': names.get(ref) or ref.split('/')[-1]} for ref in refs), key=lambda item: item['name'])


def picks(creation, form):
    """Step 1 values from a submitted form, each one of the facet's options (ValueError otherwise)."""
    values = {key: (form.get(key) or [''])[0] for key in PICKS}
    ancestry = creation['ancestries'].get(values['ancestry_ref'])
    if (ancestry is None or values['background_ref'] not in creation['backgrounds']
            or values['class_ref'] not in creation['classes']):
        raise ValueError('Unknown choice')
    if values['heritage_ref'] not in ancestry['heritages']:
        values['heritage_ref'] = ''  # a heritage of the previous ancestry: the ready-made one is proposed instead
    return values


def submitted(form, option_keys):
    """`module_choices` from step 2 (lists keep the order of the page's fields)."""
    value = {key: (form.get(key) or [''])[0] for key in PICKS + SINGLES}
    value['armor_ref'] = value['armor_ref'] or None
    for key in LISTS:
        value[key] = [item for item in form.get(key) or [] if item]
    value['class_options'] = {key: (form.get('option.' + key) or [''])[0] for key in option_keys}
    return value


def page(creation, abilities, chosen=None, picked=None):
    """What the template shows: step 1 lists, and with `picked` the step 2 lists and current choices."""
    attributes = [{'id': key, 'label': (abilities.get('labels') or {}).get(key) or key} for key in abilities['abilities']]
    view = {'ancestries': named(creation, creation['ancestries']), 'backgrounds': named(creation, creation['backgrounds']),
            'classes': named(creation, creation['classes']), 'attributes': attributes,
            'heritages': [{'ancestry': ancestry['name'], 'items': named(creation, creation['ancestries'][ancestry['ref']]['heritages'])}
                          for ancestry in named(creation, creation['ancestries'])],
            'steps': {step['id']: step['label'] for step in creation.get('steps') or []}, 'picked': picked, 'chosen': None}
    if not picked:
        return view
    ancestry, background = creation['ancestries'][picked['ancestry_ref']], creation['backgrounds'][picked['background_ref']]
    cls = creation['classes'][picked['class_ref']]
    defaults = default_choices(creation, abilities, **{key: picked[key] or None for key in PICKS})
    chosen = chosen or defaults
    # Count and trained skills follow the current choices (an INT boost, a class option that trains a skill).
    count, trained = skill_choice(chosen, creation, abilities) or skill_choice(defaults, creation, abilities)
    view.update({
        'chosen': chosen, 'skill_count': count, 'additional': cls['skills'].get('additional', 0),
        'ancestry_groups': ancestry['boosts'], 'background_groups': background['boosts'],
        'free_count': creation['attributes']['free_boosts'], 'key_attributes': cls['key_attributes'],
        'flaws': [group[0] for group in ancestry.get('flaws') or [] if len(group) == 1],
        'options': [{'key': key, 'name': (creation.get('names') or {}).get(option['feature']) or key,
                     'items': named(creation, option['options'])} for key, option in (cls.get('options') or {}).items()],
        'skills': [{'id': item['id'], 'label': item['label']} for item in abilities['skills']],
        'trained': sorted(trained),
        'ancestry_feats': named(creation, ancestry['feats']), 'class_feats': named(creation, cls['feats']),
        'armor': named(creation, creation['armor']), 'weapons': named(creation, creation['weapons']),
        'granted_feats': named(creation, background.get('feats') or []),
    })
    return view
