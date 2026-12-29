"""Edition-scoped, bounded rules reads. No markdown-to-mechanics inference."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from time import monotonic, time
from typing import Protocol
from uuid import UUID

import httpx
from sqlmodel import Field, Session, SQLModel, create_engine, select
from rpg_characters.config import Settings, trusted_origin
from rpg_characters.core.observability import current_request_id
from rpg_characters.core.rules_module import MODULE_FACETS, facet_data, module_view

MAX_BYTES = 256 * 1024
MODULE_RETRY = 30  # seconds before a module that could not be read is asked again
IDENT = re.compile(r'[a-z0-9]+(?:[_-][a-z0-9]+)*\Z')
EDITION = re.compile(r'[a-z0-9]+(?:[_.-][a-z0-9]+)*\Z')


class RulesError(Exception):
    def __init__(self, code='service_unavailable'):
        self.code = code
        super().__init__(code)


def encode(payload, limit=MAX_BYTES):
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        if len(raw) > limit:
            raise ValueError()
        return raw
    except (ValueError, TypeError, RecursionError):
        raise RulesError() from None


def validate(payload, edition, lang, kind, entity_id):
    if not isinstance(payload, dict) or payload.get('lang') != lang:
        raise RulesError()
    if not payload.get('license') or not payload.get('attribution'):
        raise RulesError()
    data = payload.get('data')
    records = [data] if kind == 'entity' else data
    if not isinstance(records, list) or any(not isinstance(x, dict) or x.get('edition_id') != edition for x in records):
        raise RulesError()
    if kind == 'entity' and data.get('id') != entity_id:
        raise RulesError()
    encode(payload)
    return payload


class Transport(Protocol):
    def fetch(self, edition: str, lang: str, kind: str, typ: str | None,
              slug: str | None, request_id: str, version: str | None = None) -> dict: ...


class RestTransport:
    def __init__(self, settings: Settings, transport=None):
        self.origin = trusted_origin(settings.rules_origin, settings.development)
        self.transport = transport

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        path = (f'/api/v1/editions/{edition}/module/{typ}' if kind == 'module' else
                f'/api/v1/editions/{edition}/character-mechanics' if kind == 'mechanics' else
                f'/api/v1/editions/{edition}/resolution' if kind == 'resolution' else
                f'/api/v1/editions/{edition}/entity-types' if kind == 'types' else
                f'/api/v1/editions/{edition}/entities/{typ}/{slug}')
        limit = 2 * 1024 * 1024 if kind in ('mechanics', 'resolution') else MAX_BYTES
        try:
            with httpx.Client(transport=self.transport, timeout=5, follow_redirects=False, trust_env=False) as client:
                with client.stream('GET', self.origin + path, params={'lang': lang, **({'version': version} if kind == 'mechanics' and version else {})},
                                   headers={'X-Request-ID': request_id, 'Accept': 'application/json'}) as response:
                    if response.status_code == 404:
                        raise RulesError('not_found')
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > limit:
                            raise RulesError()
                    return json.loads(data)
        except RulesError:
            raise
        except Exception:
            raise RulesError() from None


class McpTransport:
    def __init__(self, settings: Settings):
        self.origin = trusted_origin(settings.rules_origin, settings.development)

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        async def run():
            import httpx2
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
            args = {'edition': edition, 'lang': lang}
            if kind == 'mechanics' and version:
                args['version'] = version
            name = ('get_character_mechanics' if kind == 'mechanics' else
                    'get_resolution_catalog' if kind == 'resolution' else
                    'get_rules_module' if kind == 'module' else 'list_entity_types')
            if kind == 'module':
                args['facet'] = typ
            if kind == 'entity':
                name = 'get_entity'
                args.update(type=typ, slug_or_name=slug)
            async with httpx2.AsyncClient(timeout=5, follow_redirects=False, trust_env=False,
                                         headers={'X-Request-ID': request_id}) as client:
                async with streamable_http_client(self.origin + '/mcp', http_client=client, max_sse_event_size=2 * 1024 * 1024 if kind in ('mechanics', 'resolution') else MAX_BYTES) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(name, args)
                        return result
        try:
            result = asyncio.run(asyncio.wait_for(run(), timeout=10))
            payload = result.structured_content
            if result.is_error:
                code = payload.get('error', {}).get('code') if isinstance(payload, dict) else None
                raise RulesError('not_found' if code == 'not_found' else 'service_unavailable')
            encode(payload, 2 * 1024 * 1024 if kind in ('mechanics', 'resolution') else MAX_BYTES)
            return payload
        except RulesError:
            raise
        except Exception:
            raise RulesError() from None


class CachedRules(SQLModel, table=True):
    key: str = Field(primary_key=True)
    edition_id: str = Field(index=True)
    lang: str
    payload: str
    sha256: str
    expires: float


class RulesClient:
    def __init__(self, settings: Settings, transport: Transport | None = None):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings = settings
        self.transport = transport or (McpTransport(settings) if settings.rules_transport == 'mcp' else RestTransport(settings))
        self.modules: dict = {}
        self.module_failures: dict = {}
        self.engine = create_engine('sqlite:///' + str(settings.data_dir / 'rules-cache.sqlite'),
                                    connect_args={'check_same_thread': False})
        SQLModel.metadata.create_all(self.engine, tables=[CachedRules.__table__])

    def close(self):
        self.engine.dispose()

    def get(self, edition, lang='en', *, typ=None, slug=None, request_id=None, refresh=False):
        if lang not in ('en', 'fr') or not isinstance(edition, str) or not EDITION.fullmatch(edition):
            raise ValueError('Invalid reference')
        if (typ is None) != (slug is None) or any(not isinstance(x, str) or not IDENT.fullmatch(x) for x in (typ, slug) if x is not None):
            raise ValueError('Invalid reference')
        from uuid import uuid4
        try:
            request_id = str(UUID(request_id or current_request_id()))
        except (ValueError, TypeError, AttributeError):
            request_id = str(uuid4())
        kind = 'types' if typ is None else 'entity'
        entity_id = f'{typ}/{slug}' if typ else None
        key = hashlib.sha256(encode([self.settings.rules_origin, edition, lang, kind, typ, slug])).hexdigest()
        with Session(self.engine) as session:
            cached = session.get(CachedRules, key)
            if cached and not refresh and time() < cached.expires:
                raw = cached.payload.encode()
                if len(raw) <= MAX_BYTES and hashlib.sha256(raw).hexdigest() == cached.sha256:
                    try:
                        return validate(json.loads(raw), edition, lang, kind, entity_id)
                    except (ValueError, RulesError):
                        pass
        payload = validate(self.transport.fetch(edition, lang, kind, typ, slug, request_id), edition, lang, kind, entity_id)
        raw = encode(payload)
        with Session(self.engine) as session:
            record = session.get(CachedRules, key) or CachedRules(key=key, edition_id=edition, lang=lang,
                                                                 payload='', sha256='', expires=0)
            record.payload = raw.decode()
            record.sha256 = hashlib.sha256(raw).hexdigest()
            record.expires = time() + self.settings.cache_ttl
            session.add(record)
            session.commit()
        return json.loads(raw)

    def creation_module(self, edition, lang='en', request_id=None):
        """The facets a rules-module sheet is built from (YVE-505), read for each creation: `character_creation` and
        `abilities_skills` data, and `envelope` (module identity, licence, attribution). RulesError
        `unsupported_mechanics` when the module does not provide character creation."""
        if lang not in ('en', 'fr') or not isinstance(edition, str) or not EDITION.fullmatch(edition):
            raise ValueError('Invalid reference')
        from uuid import uuid4
        try:
            request_id = str(UUID(request_id or current_request_id()))
        except (ValueError, TypeError, AttributeError):
            request_id = str(uuid4())
        replies = {}
        for facet in ('character_creation', 'abilities_skills'):
            try:
                replies[facet] = self.transport.fetch(edition, lang, 'module', facet, None, request_id)
            except RulesError as error:
                raise RulesError('unsupported_mechanics' if error.code == 'not_found' else error.code) from None
        reply = replies['character_creation']
        inner = reply.get('data') if isinstance(reply, dict) else None
        module = inner.get('module') if isinstance(inner, dict) else None
        if (not isinstance(module, dict) or module.get('id') != edition or not isinstance(module.get('version'), str)
                or not IDENT.fullmatch(module['version'].replace('.', '-'))
                or not re.fullmatch(r'[0-9a-f]{64}', str(module.get('sha256')))
                or not all(isinstance(reply.get(key), str) and reply[key] for key in ('license', 'attribution'))):
            raise RulesError()
        creation, abilities = facet_data(reply), facet_data(replies['abilities_skills'])
        if not creation or not abilities:
            raise RulesError('unsupported_mechanics')
        return {'character_creation': creation, 'abilities_skills': abilities,
                'envelope': {'module': {key: module[key] for key in ('id', 'version', 'sha256')},
                             'license': reply['license'], 'attribution': reply['attribution']}}

    def module(self, edition, lang='en', request_id=None):
        """The display view of the edition's rules module (`module_view`), cached per edition and language for
        `cache_ttl` seconds; None when rpg-rules does not answer (asked again after `MODULE_RETRY` seconds). A facet the
        module does not provide (404) stays empty."""
        if lang not in ('en', 'fr') or not isinstance(edition, str) or not EDITION.fullmatch(edition):
            return None
        key, now = (edition, lang), monotonic()
        if key in self.modules and now < self.modules[key][0]:
            return self.modules[key][1]
        if key in self.module_failures and now - self.module_failures[key] < MODULE_RETRY:
            return None
        from uuid import uuid4
        try:
            request_id = str(UUID(request_id or current_request_id()))
        except (ValueError, TypeError, AttributeError):
            request_id = str(uuid4())
        facets = {}
        try:
            for facet in MODULE_FACETS:
                try:
                    facets[facet] = facet_data(self.transport.fetch(edition, lang, 'module', facet, None, request_id))
                except RulesError as error:
                    if error.code != 'not_found':
                        raise
            if not any(facets.values()):
                raise RulesError()
            view = module_view(facets)
        except Exception:
            self.module_failures[key] = now
            return None
        self.module_failures.pop(key, None)
        self.modules[key] = now + self.settings.cache_ttl, view
        return view
