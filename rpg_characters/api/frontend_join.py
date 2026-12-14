"""« Rejoindre » (R-1 to R-3): hub context carried through the creation forms, then back to the hub."""
import re
from urllib.parse import quote, urlencode

from fastapi import HTTPException

from rpg_characters.core.mechanics import EDITION

JOIN_KEYS = ('campaign_ref', 'universe_ref', 'edition_id', 'return_to')
PATTERNS = {'campaign_ref': r'campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*',
            'universe_ref': r'codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*',
            'edition_id': r'[a-z0-9]+(?:[-_.][a-z0-9]+)*'}
LIMITS = {'campaign_ref': 128, 'universe_ref': 128, 'edition_id': 64}
SEAT_RETURN = re.compile(r'/games/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/seat')


def safe_return(value):
    """PRS-10: the only return target is a seat of the hub, as a path; anything else is refused, never followed."""
    return value if isinstance(value, str) and SEAT_RETURN.fullmatch(value) else None


def join_context(values):
    """Validated hub context from a query string or a submitted form; invalid entries are dropped, except an invalid
    return target, refused with 422 (PRS-10: no open redirect)."""
    context = {}
    for key in JOIN_KEYS:
        raw = values.get(key)
        if isinstance(raw, list):
            raw = raw[0] if len(raw) == 1 else None
        raw = raw.strip() if isinstance(raw, str) else None
        if not raw:
            continue
        if key == 'return_to':
            if safe_return(raw) is None: raise HTTPException(422)
        elif len(raw) > LIMITS[key] or not re.fullmatch(PATTERNS[key], raw):
            raw = None
        if raw:
            context[key] = raw
    if 'campaign_ref' not in context:
        context.pop('universe_ref', None)
    return context


def text_mode(context):
    return context.get('edition_id', EDITION) != EDITION


def with_character(hub_origin, return_to, character_id):
    """The hub seat with ``character=characters:character/<uuid>`` preselected."""
    return hub_origin + return_to + '?character=' + quote('characters:' + character_id, safe='')


def query(context, **extra):
    return urlencode({**{key: context[key] for key in JOIN_KEYS if key in context}, **extra})
