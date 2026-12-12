import logging
import unicodedata
import warnings
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

import httpx
from authlib.common.errors import AuthlibBaseError
from authlib.deprecate import AuthlibDeprecationWarning
from authlib.integrations.base_client import OAuthError
from authlib.integrations.base_client.errors import MismatchingStateError
from fastapi import Request

with warnings.catch_warnings():
    # Authlib prefers the httpx2 package and warns once, on import, when it falls back to httpx.
    # We stay on httpx (no new dependency); this hides that one message and nothing else.
    warnings.filterwarnings(
        "ignore", message="The httpx module is deprecated", category=AuthlibDeprecationWarning
    )
    from authlib.integrations.starlette_client import OAuth
    from authlib.integrations.starlette_client.apps import StarletteOAuth2App

log = logging.getLogger(__name__)

SCOPES = "openid profile email"


class OidcError(Exception):
    """A failure whose message is safe to show or log: no tokens, codes or secrets.

    `code` is what the sign-in page gets: denied, unavailable, expired or failed.
    """

    def __init__(self, message: str, code: str = "failed") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Identity:
    sub: str
    name: str
    email: str | None
    groups: list[str] | None  # None: the provider sent no groups claim at all


def build_client(issuer: str, client_id: str, client_secret: str) -> StarletteOAuth2App:
    oauth = OAuth()
    oauth.register(
        name="oidc",
        # The issuer stays as entered; only the discovery URL drops a trailing slash.
        server_metadata_url=f"{issuer.rstrip('/')}/.well-known/openid-configuration",
        client_id=client_id,
        client_secret=client_secret,
        # trust_env off: proxy variables must not reroute the client secret.
        client_kwargs={"scope": SCOPES, "trust_env": False, "code_challenge_method": "S256"},
    )
    return oauth.oidc


# Only asymmetric algorithms: a provider's advertised list is not trusted ("none" and HMAC
# with the public key are the classic ways to forge a token when it is).
ALLOWED_ALGS = (
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"
)  # fmt: skip
REQUIRED_ENDPOINTS = ("authorization_endpoint", "token_endpoint", "jwks_uri")


async def _metadata(client: StarletteOAuth2App, issuer: str) -> dict[str, Any]:
    try:
        meta = await client.load_server_metadata()
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise OidcError(
            "Could not read the provider's discovery document.", "unavailable"
        ) from None
    if not isinstance(meta, dict):
        raise OidcError("The provider's discovery document is not a JSON object.", "unavailable")
    if meta.get("issuer") != issuer:
        # Shown to the admin so a typo or a trailing slash is easy to spot; repr keeps control
        # characters from the provider out of the message and the log.
        theirs = repr(str(meta.get("issuer"))[:100])
        raise OidcError(
            f"The provider's issuer is {theirs}, which does not match the issuer that was entered.",
            "unavailable",
        )
    for key in REQUIRED_ENDPOINTS:
        if not isinstance(meta.get(key), str) or not meta[key]:
            raise OidcError(f"The provider's discovery document has no {key}.", "unavailable")
    # The browser is sent here, so it must be a web address, not javascript: or similar.
    try:
        parts = urlsplit(meta["authorization_endpoint"])
        parts.port  # noqa: B018 - raises for a port that is not a number in 0-65535
    except ValueError:  # e.g. an unclosed "[" in the host
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
        raise OidcError(
            "The provider's authorization_endpoint is not an http or https address.",
            "unavailable",
        )
    advertised = meta.get("id_token_signing_alg_values_supported")
    if advertised is None:
        allowed = ["RS256"]  # the OIDC default
    elif isinstance(advertised, list):
        allowed = [alg for alg in ALLOWED_ALGS if alg in advertised]
    else:
        allowed = []
    if not allowed:
        raise OidcError(
            "The provider offers no supported ID token signing algorithm.", "unavailable"
        )
    meta["id_token_signing_alg_values_supported"] = allowed  # what authlib will accept
    return meta


async def authorize_url(
    client: StarletteOAuth2App, request: Request, issuer: str, redirect_uri: str
) -> str:
    await _metadata(client, issuer)
    response = await client.authorize_redirect(request, redirect_uri)
    return response.headers["location"]


def _redact(text: str, *secrets: str | None) -> str:
    for secret in secrets:
        if secret:
            # Providers sometimes echo values percent-encoded.
            for form in {secret, quote(secret, safe=""), quote(secret), quote_plus(secret)}:
                text = text.replace(form, "[hidden]")
    return text[:200]


def clean_text(value: Any, limit: int) -> str | None:
    """A claim as plain text, or None: not text, unencodable, empty, or with control characters."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if not value or any(unicodedata.category(ch).startswith("C") for ch in value):
        return None
    return value[:limit]


def _check_claims(claims: dict[str, Any], issuer: str, client_id: str) -> None:
    # authlib checks iss against discovery but not aud, so both are enforced here too.
    if claims.get("iss") != issuer:
        raise OidcError("The ID token was issued by a different issuer.")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if client_id not in audiences:
        raise OidcError("The ID token was issued for a different client.")
    if len(audiences) > 1 and claims.get("azp") != client_id:
        raise OidcError("The ID token was issued for a different client.")
    if clean_text(claims.get("sub"), 255) is None:
        raise OidcError("The ID token has no subject.")


def _groups(value: Any) -> list[str] | None:
    if isinstance(value, list):
        return [str(g) for g in value]
    if isinstance(value, str):
        return [value]
    return None


async def finish(
    client: StarletteOAuth2App, request: Request, issuer: str, client_id: str, client_secret: str
) -> Identity:
    """Exchange the code and verify the ID token; raise OidcError with a displayable reason."""
    code = request.query_params.get("code")
    if request.query_params.get("error"):
        reason = _redact(request.query_params["error"], code, client_secret)
        raise OidcError(f"The provider refused the sign-in ({reason}).", "denied")
    try:
        await _metadata(client, issuer)
        token = await client.authorize_access_token(request)
        claims = dict(token.get("userinfo") or {})
        if not claims:
            raise OidcError("The provider returned no ID token.")
        _check_claims(claims, issuer, client_id)
        groups = _groups(claims.get("groups"))
        if groups is None:
            groups = await _userinfo_groups(client, token, claims["sub"])
    except OidcError:
        raise
    except MismatchingStateError:
        raise OidcError("The sign-in state did not match.", "expired") from None
    except OAuthError as exc:
        reason = _redact(f"{exc.error}: {exc.description or ''}", code, client_secret)
        raise OidcError(f"The provider refused the sign-in ({reason.strip(': ')}).") from None
    except AuthlibBaseError as exc:
        # Bad signature, expired token, wrong nonce and similar; the type says which.
        log.info("ID token rejected: %s", type(exc).__name__)
        raise OidcError(f"The ID token could not be verified ({exc.error or 'invalid'}).") from None
    except httpx.HTTPError:
        raise OidcError("Could not reach the identity provider.", "unavailable") from None
    except ValueError:  # JSON that is not JSON, from userinfo
        raise OidcError("The provider's userinfo response was not valid JSON.") from None
    except Exception as exc:  # joserfc and other verification errors
        log.info("sign-in failed: %s", type(exc).__name__)
        raise OidcError(f"The ID token could not be verified ({type(exc).__name__}).") from None
    email = clean_text(claims.get("email"), 254)
    name = next(
        (
            text
            for text in (
                clean_text(claims.get(key), 200) for key in ("name", "preferred_username", "email")
            )
            if text
        ),
        clean_text(claims["sub"], 200),
    )
    return Identity(sub=claims["sub"].strip(), name=name, email=email, groups=groups)


async def _userinfo_groups(client: StarletteOAuth2App, token: dict, sub: str) -> list[str] | None:
    meta = await client.load_server_metadata()
    if not meta.get("userinfo_endpoint"):
        return None
    info = await client.userinfo(token=token)
    if info.get("sub") != sub:
        raise OidcError("The userinfo response belongs to a different user.")
    return _groups(info.get("groups"))
