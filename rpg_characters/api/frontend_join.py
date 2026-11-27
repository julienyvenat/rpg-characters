"""« Rejoindre » (R-1 to R-3): hub context carried through the creation forms, then back to the hub."""
import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from rpg_characters.core.mechanics import EDITION

JOIN_KEYS = ('campaign_ref', 'universe_ref', 'edition_id', 'return_to')
PATTERNS = {'campaign_ref': r'campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*',
            'universe_ref': r'codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*',
            'edition_id': r'[a-z0-9]+(?:[-_.][a-z0-9]+)*'}
LIMITS = {'campaign_ref': 128, 'universe_ref': 128, 'edition_id': 64}


def safe_return(value, hub_origin):
    """Path (plus optional query) on the hub origin, exactly; anything else is ignored, never followed."""
    if not isinstance(value, str) or not value or len(value) > 2000 or re.search(r'[\x00-\x20\x7f\\]', value):
        return None
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if (url.scheme not in ('http', 'https') or url.username is not None or url.password is not None
            or '@' in url.netloc or url.fragment or '#' in value or port == 0
            or url.scheme + '://' + url.netloc != hub_origin.rstrip('/')
            or not url.path.startswith('/') or url.path.startswith('//')):
        return None
    return value


def join_context(values, hub_origin):
    """Validated hub context from a query string or a submitted form; invalid entries are dropped."""
    context = {}
    for key in JOIN_KEYS:
        raw = values.get(key)
        if isinstance(raw, list):
            raw = raw[0] if len(raw) == 1 else None
        raw = raw.strip() if isinstance(raw, str) else None
        if not raw:
            continue
        if key == 'return_to':
            raw = safe_return(raw, hub_origin)
        elif len(raw) > LIMITS[key] or not re.fullmatch(PATTERNS[key], raw):
            raw = None
        if raw:
            context[key] = raw
    if 'campaign_ref' not in context:
        context.pop('universe_ref', None)
    return context


def text_mode(context):
    return context.get('edition_id', EDITION) != EDITION


def with_character(return_to, character_id):
    """``return_to`` plus ``character=characters:character/<uuid>``, replacing any previous value."""
    url = urlsplit(return_to)
    query = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True) if key != 'character']
    query.append(('character', 'characters:' + character_id))
    return urlunsplit((url.scheme, url.netloc, url.path, urlencode(query, quote_via=quote, safe=':/'), ''))


def query(context, **extra):
    return urlencode({**{key: context[key] for key in JOIN_KEYS if key in context}, **extra})
