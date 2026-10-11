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

    def __post_init__(self):
        trusted_origin(self.rules_origin, self.development)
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
        key = os.environ.get('CHARACTERS_JWKS_FILE')
        return cls(Path(os.environ.get('CHARACTERS_DATA_DIR', './var/characters')), mode == 'true',
                   os.environ.get('CHARACTERS_JWT_ISSUER', 'https://hub.jdr.yvenat.eu'),
                   Path(key) if key else None,
                   os.environ.get('CHARACTERS_JWKS_URL', 'https://hub.jdr.yvenat.eu/.well-known/jwks.json'),
                   os.environ.get('CHARACTERS_RULES_ORIGIN', 'https://rules.jdr.yvenat.eu'),
                   os.environ.get('CHARACTERS_RULES_TRANSPORT', 'rest'),
                   int(os.environ.get('CHARACTERS_CACHE_TTL', '300')))
