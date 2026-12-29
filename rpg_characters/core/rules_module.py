"""What the sheet reads from an edition's rules module (CDC Systèmes de règles multiples, SR-2 et SR-3).

rpg-rules publishes, per edition and language, facets (`GET /api/v1/editions/{e}/module/{facet}`). The sheet shows
their names and labels instead of keeping a copy of one system's words. Only display data is read here: the
sheet model itself (six abilities, modifier formula, proficiency) is unchanged.
"""
import re

MODULE_FACETS = ('resolution', 'abilities_skills', 'currency', 'action_economy', 'character_creation')
IDENT = re.compile(r'[a-z0-9]+(?:[_-][a-z0-9]+)*\Z')


def text(value, limit=80):
    return value[:limit] if isinstance(value, str) else ''


def listed(value, limit):
    return [item for item in value[:limit] if isinstance(item, dict) and isinstance(item.get('id'), str)
            and IDENT.fullmatch(item['id'])] if isinstance(value, list) else []


def facet_data(body):
    """The `data` of a facet reply, whether the transport kept the `{'data': …}` envelope or not."""
    inner = body.get('data') if isinstance(body, dict) else None
    if isinstance(inner, dict) and 'facet' in inner:
        inner = inner.get('data')
    return inner if isinstance(inner, dict) else {}


def module_view(facets):
    """The labels the sheet displays, in one language; nothing is assumed for a facet the module does not provide."""
    resolution, abilities = facets.get('resolution') or {}, facets.get('abilities_skills') or {}
    currency, economy = facets.get('currency') or {}, facets.get('action_economy') or {}
    creation = facets.get('character_creation') or {}  # YVE-505: words of a rules-module sheet
    labels, kernel = resolution.get('labels') or {}, resolution.get('kernel') or {}
    names, shorts = abilities.get('labels') or {}, abilities.get('abbreviations') or {}
    trade, coin_labels = currency.get('trade') or {}, currency.get('coin_labels') or {}
    coins = {key: value for key, value in (trade.get('coins') or {}).items()
             if isinstance(key, str) and IDENT.fullmatch(key) and type(value) is int and value > 0}
    dice = kernel.get('dice') if isinstance(kernel.get('dice'), dict) else {}
    ids = [key for key in (abilities.get('abilities') or [])[:20] if isinstance(key, str) and IDENT.fullmatch(key)]
    saves = [key for key in (abilities.get('saves') or [])[:10] if isinstance(key, str) and IDENT.fullmatch(key)]
    return {
        'abilities': [{'id': key, 'label': text(names.get(key)) or key, 'abbreviation': text(shorts.get(key), 8) or key}
                      for key in ids],
        'skills': [{'id': item['id'], 'ability': text(item.get('ability'), 40), 'label': text(item.get('label')) or item['id']}
                   for item in listed(abilities.get('skills'), 60)],
        'saves': [{'id': key, 'label': text(names.get(key)) or key} for key in saves],
        'ranks': {str(row['rank']): text(row.get('label')) for row in (creation.get('ranks') or [])[:10]
                  if isinstance(row, dict) and type(row.get('rank')) is int},
        'statistics': {key: text(item.get('label')) for key, item in (creation.get('statistics') or {}).items()
                       if isinstance(key, str) and IDENT.fullmatch(key) and isinstance(item, dict)},
        'modes': [{'id': key, 'label': text(labels.get(key)) or key}
                  for key in sorted(kernel.get('modes') or {}, key=lambda key: key != 'normal')
                  if isinstance(key, str) and IDENT.fullmatch(key)],
        'die': 'd' + str(dice['faces']) if type(dice.get('faces')) is int else None,
        'labels': {key: text(value) for key, value in labels.items() if isinstance(key, str) and isinstance(value, str)},
        'coins': [{'id': key, 'value': coins[key], 'name': text((coin_labels.get(key) or {}).get('name')) or key,
                   'abbreviation': text((coin_labels.get(key) or {}).get('abbreviation'), 8) or key}
                  for key in (trade.get('change') or []) if key in coins],
        'rests': [{'id': item['id'], 'label': text(item.get('label')) or item['id']}
                  for item in listed(economy.get('rests'), 10)],
    }


def ability_ids(view):
    """Sheet ability id (`strength`) → module id (`str`), by the order of the module's `abilities`.

    The sheet model has six abilities in a fixed order (`ABILITIES`); the module lists its own in the same order. This
    is the one place that pairs them."""
    from .character import ABILITIES  # character.py imports rules.py, which imports this module
    return dict(zip(ABILITIES, [item['id'] for item in (view or {}).get('abilities', [])]))


def check_label(view, check):
    """Label of a check (`ability/strength`, `save/strength`, `skill/stealth`) from the module; None when it has none."""
    if not view:
        return None
    kind, _, name = check.partition('/')
    if kind == 'skill':
        return next((item['label'] for item in view['skills'] if item['id'] == name), None)
    module_id = ability_ids(view).get(name)
    label = next((item['label'] for item in view['abilities'] if item['id'] == module_id), None)
    if label is None or kind == 'ability':
        return label
    return (view['labels'].get('saving_throw') + ' · ' + label) if kind == 'save' and view['labels'].get('saving_throw') else None
