"""Jetons de service characters -> hub/codex/media, obtenus avec un secret machine lu dans un fichier privé.

Même échange backend que media/codex/table : ``POST /api/v1/auth/service-token`` avec
``{service, secret, audience, scopes}``, mais un jeton PAR (audience, scopes) car characters parle à trois
audiences (``rpg-hub``, ``rpg-codex``, ``rpg-media``). Chaque jeton (TTL hub <= 300 s) est mis en cache jusqu'à ~30 s
avant son expiration ; une seule émission concurrente par couple ; après un échec, aucune nouvelle requête pour ce
couple avant un délai (``Retry-After`` du hub borné pour un 429). Après un 401/403, aucune nouvelle requête pour ce couple
tant que le fichier de secret n'a pas changé (mtime_ns, inode, taille) ou que ``AUTH_BACKOFF`` s ne se sont pas
écoulées : un refus d'une audience (grant manquant) ne bloque donc pas les autres. Le secret n'est ni journalisé ni
présent dans une exception, ni dans un repr.

Client synchrone (tout characters l'est : ``httpx.Client``, ``rpg_kit.hub.HubClient``) : ``threading.Lock``."""
import base64
import json
import os
from threading import Lock
from time import monotonic

import httpx
from rpg_kit.secrets import PrivateFileError, read_private_file

SERVICE = "characters"
PATH = "/api/v1/auth/service-token"
MARGIN = 30.0
FAILURE_BACKOFF = 5.0
AUTH_BACKOFF = 300.0
MAX_BACKOFF = 900.0
MAX_RESPONSE_BYTES = 16384
SECRET_FILE_MAX_BYTES = 256


def unverified_campaigns(token):
    try:
        payload = token.split(".")[1]
        campaigns = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("campaigns")
    except (IndexError, ValueError, AttributeError):
        return {}
    return campaigns if isinstance(campaigns, dict) else {}


class ServiceTokenError(Exception):
    """Échec générique d'obtention du jeton ; ``reason`` : hub_unauthorized, hub_forbidden, hub_rate_limited,
    hub_unavailable ou invalid_response. Ne contient jamais le secret, le corps du hub ni l'exception d'origine."""

    def __init__(self, reason="hub_unavailable"):
        super().__init__("Hub service token unavailable (%s)" % reason)
        self.reason = reason


def read_hub_secret(path):
    """Secret ASCII imprimable de 32 à 128 caractères (bornes du hub) depuis un fichier privé ; sinon PrivateFileError."""
    raw = read_private_file(path, SECRET_FILE_MAX_BYTES)
    try:
        secret = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise PrivateFileError("invalid") from None
    if not 32 <= len(secret) <= 128 or any(not 0x21 <= ord(ch) <= 0x7E for ch in secret):
        raise PrivateFileError("invalid")
    return secret


class _Entry:
    """État d'un couple (audience, scopes) : jeton en cache, verrou d'émission, blocage après échec."""

    def __init__(self):
        self.lock = Lock()
        self.token, self.valid_until = None, 0.0
        self.blocked_until, self.blocked_error, self.blocked_sig = 0.0, None, None
        self.renewed_for = set()  # campagnes pour lesquelles un jeton plus récent a déjà été demandé


class ServiceTokens:
    def __init__(self, origin, secret_file, *, transport=None, clock=monotonic):
        self.origin, self.secret_file, self.transport, self.clock = origin, secret_file, transport, clock
        self._entries, self._entries_lock = {}, Lock()

    def __repr__(self):
        return "ServiceTokens(%r)" % self.origin

    def _entry(self, key):
        with self._entries_lock:
            return self._entries.setdefault(key, _Entry())

    def token(self, audience, scopes, *, min_validity=0):
        scopes = tuple(scopes)
        entry = self._entry((audience, scopes))
        with entry.lock:
            now = self.clock()
            if entry.token is not None and now + min_validity < entry.valid_until:
                return entry.token
            sig = self._file_signature()
            if now < entry.blocked_until and (entry.blocked_sig is None or sig == entry.blocked_sig):
                # Nouvelle instance à chaque appel : pas de traceback qui grossit, pas de contexte conservé.
                raise ServiceTokenError(entry.blocked_error.reason) from None
            try:
                entry.token, ttl = self._fetch(audience, scopes)
                if min_validity > 0 and ttl <= min_validity:
                    entry.token = None
                    raise ServiceTokenError("invalid_response")
            except ServiceTokenError as error:
                entry.token = None
                self._block(entry, error, getattr(error, "retry_after", None), sig)
                raise
            except PrivateFileError:
                # Fichier absent/illisible : pas de requête hub, relecture possible rapidement.
                entry.token = None
                raise
            entry.valid_until = self.clock() + ttl
            entry.blocked_until, entry.blocked_sig = 0.0, None
            return entry.token

    def forget_without(self, campaign, audience):
        """Jeton de cette audience émis avant la création de la campagne (partie lancée à la volée par le hub) :
        redemandé au prochain appel, une seule fois par campagne même si le hub ne l'inclut pas, et sans toucher aux
        jetons des autres audiences. Les revendications sont lues sans vérification, le jeton vient du hub."""
        with self._entries_lock:
            entries = [entry for (aud, _), entry in self._entries.items() if aud == audience]
        for entry in entries:
            with entry.lock:
                if campaign in entry.renewed_for:
                    continue
                if entry.token is not None and campaign not in unverified_campaigns(entry.token):
                    entry.token, entry.valid_until = None, 0.0
                    entry.renewed_for.add(campaign)

    def provider(self, audience, scopes):
        """Callable sans argument (forme attendue par ``rpg_kit.hub.HubClient``)."""
        scopes = tuple(scopes)
        return lambda: self.token(audience, scopes)

    def _file_signature(self):
        """Signature du fichier de secret (jamais son contenu) ; None si absent/illisible."""
        try:
            st = os.stat(self.secret_file)
        except (OSError, TypeError, ValueError):
            return None
        return st.st_mtime_ns, st.st_ino, st.st_size

    def _block(self, entry, error, retry_after, sig=None):
        auth = error.reason in ("hub_unauthorized", "hub_forbidden") and sig is not None
        if auth:
            delay = AUTH_BACKOFF
        else:
            delay = FAILURE_BACKOFF if retry_after is None else min(max(float(retry_after), FAILURE_BACKOFF), MAX_BACKOFF)
        entry.blocked_until, entry.blocked_error = self.clock() + delay, error
        entry.blocked_sig = sig if auth else None

    def _fetch(self, audience, scopes):
        secret = read_hub_secret(self.secret_file)
        body = {"service": SERVICE, "secret": secret, "audience": audience, "scopes": list(scopes)}
        try:
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("POST", self.origin + PATH, json=body,
                                   headers={"Accept": "application/json", "Accept-Encoding": "identity"}) as response:
                    status = response.status_code
                    if status != 200:
                        error = ServiceTokenError({401: "hub_unauthorized", 403: "hub_forbidden",
                                                   429: "hub_rate_limited"}.get(status, "hub_unavailable"))
                        if status == 429:
                            retry = response.headers.get("retry-after", "")
                            error.retry_after = int(retry) if retry.strip().isdigit() else MAX_BACKOFF
                        raise error
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_RESPONSE_BYTES:
                            raise ServiceTokenError("invalid_response")
        except ServiceTokenError:
            raise
        except Exception:
            raise ServiceTokenError("hub_unavailable") from None
        finally:
            del secret, body
        try:
            payload = json.loads(bytes(data))
            token, expires = payload["access_token"], payload["expires_in"]
            if (not isinstance(token, str) or not token or len(token) > 16384
                    or any(not 0x21 <= ord(ch) <= 0x7E for ch in token)
                    or type(expires) is not int or not 1 <= expires <= 300):
                raise ValueError()
        except Exception:
            raise ServiceTokenError("invalid_response") from None
        return token, (expires - MARGIN if expires > 2 * MARGIN else expires / 2)
