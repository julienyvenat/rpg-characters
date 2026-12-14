from __future__ import annotations

from time import monotonic

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from rpg_kit.identity import require_scope
from rpg_kit.jwks import JwksCache

from rpg_characters.config import Settings
from rpg_characters.core.observability import bind


class IdentityVerifier:
    """Characters audience over the shared rpg-kit JWKS cache.

    rpg-kit enforces the identity-v1 contract: strict 300 s TTL (no stale keys while the source
    is down), refresh only for a well-formed token with an unknown ``kid``, at most one download
    per 30 s, JWKS file only in development."""

    def __init__(self, settings: Settings, *, transport=None, clock=monotonic):
        self.settings = settings
        if settings.jwks_file and not settings.development:
            raise ValueError("File JWKS requires development mode")
        try:
            self.cache = JwksCache(None if settings.jwks_file else settings.jwks_url, file=settings.jwks_file,
                                   development=settings.development, transport=transport, clock=clock)
        except ValueError:
            raise ValueError("Invalid JWKS URL") from None

    def verify(self, token: str) -> dict:
        claims = self.cache.verify(token, issuer=self.settings.issuer, audience="rpg-characters")
        # Single verification point (bearer and SSO cookie): the action's journal lines carry the subject.
        bind(user_id=claims.get("sub"))
        return claims


def authenticated_principal(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))) -> dict:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    # Only a request WITHOUT Authorization uses the SSO cookie: an empty or malformed header is a 401.
    if 'authorization' not in request.headers and hasattr(request.app.state, 'sso'):
        return request.app.state.sso.principal(request.cookies.get(request.app.state.sso.settings.cookie))
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, headers={"WWW-Authenticate":"Bearer"})
    try:
        principal = request.app.state.identity.verify(token)
    except Exception:
        raise HTTPException(401, headers={"WWW-Authenticate":"Bearer"}) from None
    return principal


def read_principal(principal: dict = Depends(authenticated_principal)) -> dict:
    try:
        require_scope(principal, "characters:read")
    except PermissionError:
        raise HTTPException(403) from None
    return principal

