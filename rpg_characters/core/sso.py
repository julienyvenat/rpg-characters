"""Service-owned opaque sessions; copied into each service, no shared runtime."""
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from html import escape
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import stat
from time import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
import httpx
from starlette.responses import HTMLResponse, RedirectResponse, Response


def origin(value, development):
    try:
        url = urlsplit(value)
        url.port
    except ValueError:
        raise ValueError('Invalid SSO origin') from None
    if (not url.hostname or not re.fullmatch(r'[a-zA-Z0-9.:-]+', url.hostname) or any(c.isspace() for c in value) or url.username or url.password or url.query or url.fragment or url.path not in ('', '/')
            or url.scheme != 'https' and not (development and url.scheme == 'http' and url.hostname in
                                             ('localhost', '127.0.0.1', '::1'))):
        raise ValueError('Invalid SSO origin')
    return value.rstrip('/')


@dataclass(frozen=True)
class SSOSettings:
    service: str
    data_dir: Path
    development: bool = False
    ui_origin: str = ''
    hub_origin: str = 'https://hub.jdr.yvenat.eu'

    def __post_init__(self):
        if self.service not in ('characters', 'codex'):
            raise ValueError('Invalid SSO service')
        object.__setattr__(self, 'ui_origin', origin(self.ui_origin or 'https://'+self.service+'.jdr.yvenat.eu', self.development))
        object.__setattr__(self, 'hub_origin', origin(self.hub_origin, self.development))

    @classmethod
    def from_env(cls, service, settings):
        prefix = service.upper()
        return cls(service, settings.data_dir, settings.development,
                   os.environ.get(prefix+'_UI_ORIGIN', 'https://'+service+'.jdr.yvenat.eu'),
                   os.environ.get(prefix+'_HUB_ORIGIN', 'https://hub.jdr.yvenat.eu'))

    @property
    def cookie(self):
        return 'rpg-'+self.service+'-dev-session' if self.development else '__Host-rpg-session'

    @property
    def csrf_cookie(self):
        return 'rpg-'+self.service+'-dev-login' if self.development else '__Host-rpg-login'

    @property
    def callback(self):
        return self.ui_origin+'/auth/callback'


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def csrf(value):
    return digest('csrf:'+value)


SEAT_RETURN = re.compile(r'/games/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/seat')


def destination(value, service):
    """Only known local UI pages can be resumed; never auth or API endpoints."""
    default = '/characters' if service == 'characters' else '/studio'
    if value in ('', '/'): return default
    if not isinstance(value, str) or len(value) > 2048 or '\\' in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise HTTPException(422)
    try: parsed = urlsplit(value)
    except ValueError: raise HTTPException(422) from None
    if parsed.scheme or parsed.netloc or parsed.fragment or '%' in parsed.path:
        raise HTTPException(422)
    if service == 'codex':
        valid = re.fullmatch(r'/studio(?:/preview/[a-z0-9]+(?:[_-][a-z0-9]+)*)?', parsed.path)
    else:
        uid = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
        valid = re.fullmatch(r'/characters(?:/(?:new|describe|' + uid + r'(?:/(?:inventory|history|resources|level-up(?:/assistant)?|portrait-jobs/' + uid + r'))?))?', parsed.path)
    if not valid: raise HTTPException(422)
    try:
        pairs = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=16) if parsed.query else {}
        allowed = {'lang','limit','offset','portrait_offset','campaign_ref','universe_ref','class_ref','species_ref','background_ref','archived'}
        if service == 'characters':
            # « Rejoindre » du hub (creation_urls) : le retour vers la place reste strictement un chemin de siège (PRS-10).
            allowed |= {'edition_id', 'return_to'}
        if any(k not in allowed or len(v) != 1 or any(ord(c) < 32 or ord(c) == 127 for c in v[0]) for k,v in pairs.items()):
            raise ValueError()
        if 'return_to' in pairs and not SEAT_RETURN.fullmatch(pairs['return_to'][0]):
            raise ValueError()
    except ValueError: raise HTTPException(422) from None
    return parsed.path + ('?' + urlencode({k:v[0] for k,v in pairs.items()}) if pairs else '')


def login_redirect(request):
    target = request.url.path + ('?' + request.url.query if request.url.query else '')
    target = destination(target, request.app.state.sso.settings.service)
    return RedirectResponse('/auth/login?' + urlencode({'return_to': target}), 303, headers=HEADERS)


class SSOClient:
    def __init__(self, settings, identity, *, transport=None):
        self.settings, self.identity, self.transport = settings, identity, transport
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.database = settings.data_dir/'sso.sqlite'
        fd = os.open(self.database, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError('Invalid SSO session database')
        finally:
            os.close(fd)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS pending (state TEXT PRIMARY KEY, browser TEXT NOT NULL, verifier TEXT NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS sessions (browser TEXT PRIMARY KEY, token TEXT NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS pending_destinations (state TEXT PRIMARY KEY, destination TEXT NOT NULL)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.database, timeout=5)
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def begin(self, return_to='/'):
        target = destination(return_to, self.settings.service)
        browser, state, verifier = [secrets.token_urlsafe(32) for _ in range(3)]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        with self.db() as db:
            db.execute('DELETE FROM pending WHERE expires <= ?', (time(),))
            db.execute('DELETE FROM pending_destinations WHERE state NOT IN (SELECT state FROM pending)')
            db.execute('DELETE FROM sessions WHERE expires <= ?', (time(),))
            if db.execute('SELECT COUNT(*) FROM pending').fetchone()[0] >= 1000:
                raise HTTPException(503)
            db.execute('INSERT INTO pending VALUES (?, ?, ?, ?)', (digest(state), digest(browser), verifier, time()+300))
            db.execute('INSERT INTO pending_destinations (state,destination) VALUES (?,?)', (digest(state), target))
        url = self.settings.hub_origin+'/oauth/authorize?'+urlencode({'client_id': self.settings.service,
            'redirect_uri': self.settings.callback, 'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256'})
        return browser, url

    def callback(self, browser, state, code, request_id, *, with_destination=False):
        if not browser or not 32 <= len(state) <= 128 or not 32 <= len(code) <= 128:
            raise HTTPException(403)
        with self.db() as db:
            record = db.execute('SELECT browser, verifier, expires FROM pending WHERE state = ?', (digest(state),)).fetchone()
            target_row = db.execute('SELECT destination FROM pending_destinations WHERE state=?', (digest(state),)).fetchone()
            if record is None or record[2] <= time() or not secrets.compare_digest(record[0], digest(browser)):
                raise HTTPException(403)
            target = destination(target_row[0] if target_row else '/', self.settings.service)
            # Consume before the network exchange: any callback retry must restart login.
            db.execute('DELETE FROM pending WHERE state = ?', (digest(state),))
            db.execute('DELETE FROM pending_destinations WHERE state=?', (digest(state),))
        try:
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False, transport=self.transport) as client:
                with client.stream('POST', self.settings.hub_origin+'/oauth/token',
                     json={'client_id': self.settings.service, 'redirect_uri': self.settings.callback,
                           'code': code, 'code_verifier': record[1]}, headers={'X-Request-ID': request_id}) as response:
                    if response.status_code != 200:
                        raise HTTPException(403 if response.status_code < 500 else 503)
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 32768:
                            raise ValueError()
            result = json.loads(raw)
            token = result['access_token']
            if result['token_type'] != 'Bearer':
                raise ValueError()
            principal = self.identity.verify(token)
            if principal['token_use'] != 'user':
                raise ValueError()
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503) from None
        cookie = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), token, principal['exp']))
        return (cookie, target) if with_destination else cookie

    def principal(self, cookie):
        if not cookie:
            raise HTTPException(401)
        with self.db() as db:
            row = db.execute('SELECT token, expires FROM sessions WHERE browser = ?', (digest(cookie),)).fetchone()
        if row is None or row[1] <= time():
            raise HTTPException(401)
        try:
            return self.identity.verify(row[0])
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(401) from None

    def logout(self, cookie):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE browser = ?', (digest(cookie),))


HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}


def register_sso(app, settings, identity, *, transport=None):
    store = SSOClient(settings, identity, transport=transport)
    app.state.sso = store
    def set_cookie(response, name, value, age):
        response.set_cookie(name, value, max_age=age, httponly=True, secure=not settings.development,
                            samesite='lax', path='/')
    def page(title, body):
        return HTMLResponse('<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/auth/style.css"><title>'+escape(title)+'</title></head><body><main><a href="'+escape(settings.hub_origin, quote=True)+'">← RPG Hub</a><h1>'+escape(title)+'</h1>'+body+'</main></body></html>', headers=HEADERS | {'Referrer-Policy': 'same-origin', 'Content-Security-Policy': HEADERS['Content-Security-Policy'].replace("form-action 'self'", "form-action 'self' "+settings.hub_origin)})
    async def fields(request):
        if request.headers.get('Content-Type', '').split(';')[0] != 'application/x-www-form-urlencoded':
            raise HTTPException(422)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 4096:
                raise HTTPException(422)
        try:
            values = parse_qs(raw.decode(), strict_parsing=True, max_num_fields=2)
            if set(values) != {'csrf_token'} or len(values['csrf_token']) != 1:
                raise ValueError()
            return values['csrf_token'][0]
        except Exception:
            raise HTTPException(422) from None
    def check_origin(request):
        if request.headers.get('Origin') != settings.ui_origin:
            raise HTTPException(403)

    @app.get('/favicon.ico', include_in_schema=False)
    def favicon():
        return Response(status_code=204, headers=HEADERS)

    @app.get('/auth/style.css', include_in_schema=False)
    def css():
        return Response('body{margin:0;background:#16161a;color:#ecebf1;font:1rem/1.6 system-ui}main{max-width:42rem;margin:2rem auto;padding:1.4rem}a{color:#d4af64}button{background:#d4af64;color:#16161a;min-height:44px;padding:.8rem 1rem;border:0;border-radius:.5rem;font:inherit;cursor:pointer}p{overflow-wrap:anywhere}:focus-visible{outline:3px solid #e9c983;outline-offset:4px}', media_type='text/css', headers=HEADERS)

    @app.get('/', include_in_schema=False)
    def home(request: Request):
        try: store.principal(request.cookies.get(settings.cookie))
        except HTTPException as exc:
            if exc.status_code != 401: raise
            return RedirectResponse('/auth/login', 303, headers=HEADERS)
        return RedirectResponse(destination('/', settings.service), 303, headers=HEADERS)

    @app.get('/auth/login', include_in_schema=False)
    def automatic_login(request: Request, return_to: str = '/'):
        if set(request.query_params) - {'return_to'} or len(request.query_params.getlist('return_to')) > 1:
            raise HTTPException(422)
        pending, url = store.begin(return_to)
        response = RedirectResponse(url, 303, headers=HEADERS)
        set_cookie(response, settings.cookie, pending, 300)
        return response

    @app.get('/auth/manual', include_in_schema=False)
    def manual(request: Request):
        title = 'Personnages' if settings.service == 'characters' else 'Codex'
        cookie = request.cookies.get(settings.cookie)
        try:
            principal = store.principal(cookie)
        except HTTPException:
            token = secrets.token_urlsafe(32)
            response = page(title, '<p>Connectez-vous avec votre compte RPG Hub.</p><form method="post" action="/auth/start"><input type="hidden" name="csrf_token" value="'+escape(token, quote=True)+'"><button>Se connecter avec RPG Hub</button></form>')
            set_cookie(response, settings.csrf_cookie, token, 300)
            return response
        business = '<p><a href="/characters">Ouvrir mes personnages</a></p>' if settings.service == 'characters' else ''
        return page(title, business + '<p>Connexion active pour '+escape(principal['sub'])+'.</p><p>Retrouvez vos campagnes dans RPG Hub.</p><form method="post" action="/auth/logout"><input type="hidden" name="csrf_token" value="'+csrf(cookie)+'"><button>Déconnexion locale</button></form>')

    @app.post('/auth/start', include_in_schema=False)
    async def start(request: Request):
        check_origin(request)
        expected = request.cookies.get(settings.csrf_cookie, '')
        supplied = await fields(request)
        if not expected or not secrets.compare_digest(expected, supplied):
            raise HTTPException(403)
        cookie, url = store.begin()
        response = RedirectResponse(url, 303, headers=HEADERS)
        set_cookie(response, settings.cookie, cookie, 300)
        response.delete_cookie(settings.csrf_cookie, path='/', secure=not settings.development, httponly=True, samesite='lax')
        return response

    @app.get('/auth/callback', include_in_schema=False)
    def callback(request: Request, state: str, code: str):
        if set(request.query_params) != {'state','code'} or any(len(request.query_params.getlist(k)) != 1 for k in request.query_params):
            raise HTTPException(422)
        try:
            cookie, target = store.callback(request.cookies.get(settings.cookie), state, code, getattr(request.state, 'request_id', str(uuid4())), with_destination=True)
        except HTTPException as exc:
            if 'text/html' not in request.headers.get('Accept',''): raise
            response = page('Connexion interrompue', '<p>La connexion n’a pas abouti. Réessayez pour retrouver votre application.</p><p><a href="/auth/login">Réessayer la connexion</a></p>')
            response.status_code = exc.status_code
            response.headers['Referrer-Policy'] = 'no-referrer'
            return response
        response = RedirectResponse(target, 303, headers=HEADERS)
        set_cookie(response, settings.cookie, cookie, 900)
        return response

    @app.get('/auth/me')
    def me(request: Request):
        cookie = request.cookies.get(settings.cookie)
        principal = store.principal(cookie)
        return {'subject': principal['sub'], 'roles': principal['roles'], 'campaigns': principal['campaigns'], 'csrf_token': csrf(cookie)}

    @app.post('/auth/logout', include_in_schema=False)
    async def logout(request: Request):
        check_origin(request)
        cookie = request.cookies.get(settings.cookie, '')
        supplied = request.headers.get('X-CSRF-Token') or await fields(request)
        if not cookie or not secrets.compare_digest(csrf(cookie), supplied):
            raise HTTPException(403)
        store.logout(cookie)
        response = RedirectResponse('/auth/manual', 303, headers=HEADERS)
        response.delete_cookie(settings.cookie, path='/', secure=not settings.development, httponly=True, samesite='lax')
        return response
