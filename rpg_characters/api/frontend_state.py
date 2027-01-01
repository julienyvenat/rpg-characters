"""Typed HTML form translations; REST remains the game and permission authority."""

STATE_FIELDS = {
    'initialize': {'wear_armor': lambda value: value == 'true'}, 'damage': {'amount': int}, 'heal': {'amount': int},
    'temporary_hp': {'amount': int}, 'spend_slot': {'pool': str, 'level': int},
    'add_condition': {'ref': str}, 'remove_condition': {'ref': str},
    'spend_resource': {'ref': str, 'amount': int}, 'exhaustion': {'delta': int},
    'spend_hit_die': {'die': int, 'rest_operation_id': str},
}
COMMON = {'csrf_token', 'operation_id', 'expected_version', 'kind'}


def state_body(form, one):
    kind = one(form, 'kind')
    fields = STATE_FIELDS.get(kind)
    if fields is None or set(form) - COMMON - set(fields):
        raise ValueError('Unknown state fields')
    return {'kind': kind, 'operation_id': one(form, 'operation_id'),
            'expected_version': int(one(form, 'expected_version')),
            **{key: convert(one(form, key)) for key, convert in fields.items() if key in form or key != 'wear_armor'}}


def rest_body(form, one):
    numbers = ('started_at', 'ended_at', 'initial_hp', 'sleep_seconds', 'light_activity_seconds')
    friendly = {'start_day','start_hour','start_minute','duration_hours','duration_minutes','sleep_hours','sleep_minutes','light_hours','light_minutes'}
    legacy = 'started_at' in form
    allowed = set(numbers) if legacy else friendly | {'initial_hp'}
    if set(form) - COMMON - allowed - {'interruptions', 'resumed'}:
        raise ValueError('Unknown rest fields')
    resumed = one(form, 'resumed')
    if resumed not in ('true', 'false'): raise ValueError('Invalid flag')
    if legacy:
        timing = {key:int(one(form,key)) for key in numbers}
    else:
        def number(key, maximum=1000000):
            value=int(one(form,key))
            if not 0<=value<=maximum: raise ValueError('Invalid duration')
            return value
        start = number('start_day')*86400+number('start_hour',23)*3600+number('start_minute',59)*60
        def duration(kind): return number(kind+'_hours')*3600+number(kind+'_minutes',59)*60
        timing={'started_at':start,'ended_at':start+duration('duration'),'initial_hp':number('initial_hp'),
                'sleep_seconds':duration('sleep'),'light_activity_seconds':duration('light')}
    interruptions=[line.strip() for entry in form.get('interruptions',[]) for line in entry.splitlines() if line.strip()]
    return {'kind': one(form, 'kind'), 'operation_id': one(form, 'operation_id'),
            'expected_version': int(one(form, 'expected_version')), **timing,
            'interruptions': interruptions, 'resumed': resumed == 'true'}


def permissions(character, actor):
    full = bool(character.get('owner_sub'))
    owner = full and character['owner_sub'] == actor['sub']
    gm = full and bool(character.get('campaign_ref')) and actor.get('campaigns', {}).get(character['campaign_ref']) == 'gm'
    state = full and (owner or gm) and 'characters:state' in actor['scope']
    # The REST provider classifies an owner as player, including an owner with a GM role.
    return {'owner': owner, 'profile_owner': owner and 'characters:write' in actor['scope'],
            'can_state': state, 'can_rest': state and gm and not owner}


def game_context(character, catalog):
    data = catalog['data']
    rules = data['mechanics']['rules']
    game = rules.get('game_state') or {}
    state = character.get('state') or {}
    resources = []
    for ref, remaining in state.get('class_resources', {}).items():
        rule = game.get('resources', {}).get(ref, {})
        contextual = set(rule.get('preconditions', [])) - {'not_heavy_armor'}
        resources.append({'ref': ref, 'remaining': remaining, 'contextual': bool(contextual)})
    return {'resources': resources, 'recovery': bool(game),
            'conditions': [ref for ref in data['labels'] if ref.startswith('condition/')],
            'interruptions': game.get('rests', {}).get('long', {}).get('interruptions', []),
            'labels': data['labels']}


def last_short_rest(revisions):
    for row in reversed(revisions):
        if row['kind'] == 'state:short_rest':
            return row['operation_id']
        if row['kind'] != 'state:spend_hit_die':
            return None
    return None
