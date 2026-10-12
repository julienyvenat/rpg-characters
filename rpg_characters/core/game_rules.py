"""Pure bounded helpers. Trusted evidence must be assembled by the consumer.

No timestamps, dice rolls or completion flags supplied by a player count as
trusted evidence. These functions never persist events or execute combat effects.
"""
from math import isfinite
from .rules import RulesError


def require_capability(catalog, capability):
    if catalog['capabilities'].get(capability) is not True:
        raise RulesError('unsupported_mechanics')


def integer(value, minimum=0, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError('Invalid game counter')
    return value


def registry(catalog):
    require_capability(catalog, 'game_state_counters')
    return catalog['mechanics']['rules']['game_state']


def active_resources(catalog, classes, abilities):
    """Resolve only declared base class counters; never infer from passive columns."""
    game = registry(catalog)
    if not isinstance(classes, dict) or not classes or not isinstance(abilities, dict):
        raise ValueError('Invalid classes')
    known = catalog['mechanics']['rules']['progression']['classes']
    for ref, level in classes.items():
        if ref not in known:
            raise ValueError('Unsupported class')
        integer(level, 1, 20)
    integer(sum(classes.values()), 1, 20)
    result = {}
    for resource_id, resource in game['resources'].items():
        level = classes.get(resource['class_ref'], 0)
        if level < resource['minimum_class_level']:
            continue
        maximum = resource['maximum']
        kind = maximum['kind']
        if kind == 'constant':
            count = maximum['value']
        elif kind == 'table':
            count = maximum['by_class_level'].get(str(level))
        elif kind == 'class_level_multiple':
            count = level * maximum['multiplier']
        elif kind == 'ability_modifier':
            score = integer(abilities.get(maximum['ability']), 1, 30)
            count = max(maximum['minimum'], (score-10)//2)
        else:
            raise ValueError('Unsupported resource maximum')
        result[resource_id] = integer(count)
    return result


def resource_recovery(catalog, resource_id, class_level, rest_kind, current, maximum):
    """Default rest recharge only; guarded or initiative recoveries are unsupported."""
    game = registry(catalog)
    if resource_id not in game['resources'] or rest_kind not in game['rests']:
        raise ValueError('Unsupported resource or rest')
    integer(class_level, 1, 20)
    resource = game['resources'][resource_id]
    if class_level < resource['minimum_class_level']:
        raise ValueError('Unavailable resource')
    integer(maximum)
    integer(current, 0, maximum)
    rule = resource['recharge'].get(rest_kind)
    if rule is None or class_level < rule.get('minimum_class_level', 1):
        return current
    return maximum if rule['amount'] == 'all' else min(maximum, current + integer(rule['amount']))


def validate_rest(catalog, rest_kind, trusted):
    """Validate a completed rest once against server-owned evidence.

    Seconds are absolute campaign timestamps; not elapsed browser/wall time.
    Physical exertion events denote >=1 hour. Resumed long rests need extra
    hours; interrupted long->short benefit conversion requires a distinct
    short-rest event and is outside this helper.
    """
    game = registry(catalog)
    if rest_kind not in game['rests'] or not isinstance(trusted, dict):
        raise ValueError('Unsupported rest')
    required = {'started_at', 'ended_at', 'initial_hp', 'sleep_seconds',
                'light_activity_seconds', 'interruptions', 'resumed',
                'previous_long_rest_end', 'already_completed'}
    if set(trusted) != required:
        raise ValueError('Incomplete trusted rest context')
    for key in ('resumed', 'already_completed'):
        if type(trusted[key]) is not bool:
            raise ValueError('Invalid rest flag')
    if trusted['already_completed']:
        raise ValueError('Rest already completed')
    for key in ('started_at', 'ended_at'):
        value = trusted[key]
        if type(value) not in (int, float) or not isfinite(value) or value < 0:
            raise ValueError('Invalid rest timestamp')
    duration = trusted['ended_at'] - trusted['started_at']
    rule = game['rests'][rest_kind]
    integer(trusted['initial_hp'], rule['minimum_initial_hp'])
    sleep = integer(trusted['sleep_seconds'])
    light = integer(trusted['light_activity_seconds'])
    if sleep + light > duration:
        raise ValueError('Invalid rest activity duration')
    events = trusted['interruptions']
    if not isinstance(events, list) or any(type(event) is not str or event not in game['rests']['long']['interruptions'] for event in events):
        raise ValueError('Unsupported interruption')
    previous = trusted['previous_long_rest_end']
    if previous is not None and (type(previous) not in (int, float) or not isfinite(previous) or previous < 0):
        raise ValueError('Invalid previous rest timestamp')
    if rest_kind == 'short':
        if events or trusted['resumed'] or light + sleep != duration:
            raise ValueError('Interrupted or strenuous short rest')
        minimum = rule['duration_seconds']
    else:
        if events and not trusted['resumed']:
            raise ValueError('Interrupted long rest')
        minimum = rule['duration_seconds'] + len(events)*rule['resume_extra_seconds_per_interruption']
        if sleep < rule['minimum_sleep_seconds'] or light > rule['maximum_light_activity_seconds']:
            raise ValueError('Invalid long rest activity')
        previous = trusted['previous_long_rest_end']
        if previous is not None:
            if type(previous) not in (int, float) or not isfinite(previous) or previous < 0:
                raise ValueError('Invalid previous rest timestamp')
            if trusted['started_at'] - previous < rule['minimum_since_previous_end_seconds']:
                raise ValueError('Long rest too soon')
    if duration < minimum:
        raise ValueError('Rest too short')
    return True


def heal_hit_die(catalog, faces, server_roll, constitution, current_hp, maximum_hp):
    game = registry(catalog)
    if faces not in (6,8,10,12) or type(faces) is not int:
        raise ValueError('Invalid hit die')
    integer(server_roll, 1, faces)
    integer(constitution, 1, 30)
    integer(maximum_hp, 1)
    integer(current_hp, 0, maximum_hp)
    healing = max(game['hit_dice']['minimum_healing_per_die'], server_roll + (constitution-10)//2)
    return min(maximum_hp, current_hp + healing)


def exhaustion_effects(catalog, level):
    rule = registry(catalog)['exhaustion']
    integer(level, rule['minimum'], rule['maximum'])
    return {'condition_ref': rule['condition_ref'] if level else None,
            'dead': level == rule['death_level'],
            'd20_penalty': rule['d20_penalty_per_level']*level,
            'speed_penalty_feet': rule['speed_penalty_feet_per_level']*level}
