from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import urlsplit


def trusted_origin(value: str, development: bool) -> str:
    url = urlsplit(value)
    if (not url.hostname or url.username or url.password or url.query or url.fragment
        or url.path not in ('', '/') or
        (url.scheme != 'https' and not (development and url.scheme == 'http' and
                                      url.hostname in ('localhost', '127.0.0.1', '::1')))):
        raise ValueError('Invalid service origin')
    return value.rstrip('/')


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path('./var/characters')
    development: bool = False
    issuer: str = 'https://hub.jdr.yvenat.eu'
    jwks_file: Path | None = None
    jwks_url: str = 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'
    rules_origin: str = 'https://rules.jdr.yvenat.eu'
    rules_transport: str = 'rest'
    cache_ttl: int = 300
    hub_origin: str = 'https://hub.jdr.yvenat.eu'
    codex_origin: str = 'https://codex.jdr.yvenat.eu'
    hub_token_file: Path | None = None
    codex_token_file: Path | None = None
    mechanics_version: str = '1.2.0'
    media_origin: str = 'https://media.jdr.yvenat.eu'
    media_token_file: Path | None = None
    hub_secret_file: Path | None = None

    portrait_generation_enabled: bool = False
    gm_agents_origin: str = "https://gm-agents.jdr.yvenat.eu"

    def __post_init__(self):
        if self.mechanics_version not in ('1.2.0', '1.3.1'):
            raise ValueError('Unsupported adopted mechanics version')
        trusted_origin(self.rules_origin, self.development)
        trusted_origin(self.hub_origin, self.development)
        trusted_origin(self.codex_origin, self.development)
        trusted_origin(self.media_origin, self.development)
        trusted_origin(self.gm_agents_origin, self.development)
        if self.rules_transport not in ('rest', 'mcp') or not 0 <= self.cache_ttl <= 3600:
            raise ValueError('Invalid rules configuration')
        if self.jwks_file and not self.development:
            raise ValueError('File JWKS requires development mode')
        if not self.development and self.issuer.startswith('urn:rpg:dev:'):
            raise ValueError('Development issuer forbidden')

    @classmethod
    def from_env(cls):
        mode = os.environ.get('CHARACTERS_DEVELOPMENT', 'false')
        if mode not in ('true', 'false'):
            raise ValueError('Invalid development mode')
        portrait_mode = os.environ.get('CHARACTERS_PORTRAIT_GENERATION_ENABLED', 'false')
        if portrait_mode not in ('true','false'): raise ValueError('Invalid portrait mode')
        key = os.environ.get('CHARACTERS_JWKS_FILE')
        return cls(gm_agents_origin=os.environ.get('CHARACTERS_GM_AGENTS_ORIGIN','https://gm-agents.jdr.yvenat.eu'), portrait_generation_enabled=portrait_mode=='true', data_dir=Path(os.environ.get('CHARACTERS_DATA_DIR', './var/characters')),
                   development=mode == 'true',
                   issuer=os.environ.get('CHARACTERS_JWT_ISSUER', 'https://hub.jdr.yvenat.eu'),
                   jwks_file=Path(key) if key else None,
                   jwks_url=os.environ.get('CHARACTERS_JWKS_URL', 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'),
                   rules_origin=os.environ.get('CHARACTERS_RULES_ORIGIN', 'https://rules.jdr.yvenat.eu'),
                   rules_transport=os.environ.get('CHARACTERS_RULES_TRANSPORT', 'rest'),
                   cache_ttl=int(os.environ.get('CHARACTERS_CACHE_TTL', '300')),
                   hub_origin=os.environ.get('CHARACTERS_HUB_ORIGIN', 'https://hub.jdr.yvenat.eu'),
                   codex_origin=os.environ.get('CHARACTERS_CODEX_ORIGIN', 'https://codex.jdr.yvenat.eu'),
                   hub_token_file=Path(os.environ['CHARACTERS_HUB_TOKEN_FILE']) if os.environ.get('CHARACTERS_HUB_TOKEN_FILE') else None,
                   codex_token_file=Path(os.environ['CHARACTERS_CODEX_TOKEN_FILE']) if os.environ.get('CHARACTERS_CODEX_TOKEN_FILE') else None,
                   mechanics_version=os.environ.get('CHARACTERS_MECHANICS_VERSION', '1.2.0'),
                   media_origin=os.environ.get('CHARACTERS_MEDIA_ORIGIN', 'https://media.jdr.yvenat.eu'),
                   media_token_file=Path(os.environ['CHARACTERS_MEDIA_TOKEN_FILE']) if os.environ.get('CHARACTERS_MEDIA_TOKEN_FILE') else None,
                   hub_secret_file=Path(os.environ['CHARACTERS_HUB_SECRET_FILE']) if os.environ.get('CHARACTERS_HUB_SECRET_FILE') else None)
