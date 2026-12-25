"""Amazon Cognito JWT verification middleware for Enterprise-RAG-AI."""
from dataclasses import dataclass
import os
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from jwt import PyJWKClient

COGNITO_REGION = os.getenv("COGNITO_REGION", "ap-southeast-2")
COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID", "ap-southeast-2_2UrtYGdMh")
COGNITO_APP_CLIENT_ID = os.getenv("COGNITO_APP_CLIENT_ID", "20ci9k9f5pkc66ko8tnnshede")
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "true").lower() == "true"

ISSUER = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"

_jwks_client = PyJWKClient(JWKS_URL, cache_keys=True, lifespan=3600)
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedUser:
    sub: str
    email: str
    name: str
    tenant_id: str
    groups: list[str]


def verify_cognito_token(token: str) -> dict:
    """Verify signature, expiration, issuer, and audience/client_id of a Cognito JWT."""
    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=ISSUER,
            options={"verify_aud": False},  # Handled manually for id_token vs access_token
        )
        # Validate client ID for both id_token (aud) and access_token (client_id)
        token_use = claims.get("token_use")
        if token_use == "id":
            if claims.get("aud") != COGNITO_APP_CLIENT_ID:
                raise HTTPException(status_code=401, detail="Invalid token audience.")
        elif token_use == "access":
            if claims.get("client_id") != COGNITO_APP_CLIENT_ID:
                raise HTTPException(status_code=401, detail="Invalid token client_id.")
        else:
            raise HTTPException(status_code=401, detail="Invalid token_use claim.")
        return claims
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid authentication token: {exc}")


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AuthenticatedUser:
    """FastAPI dependency that returns the authenticated Cognito user."""
    if not AUTH_ENABLED:
        return AuthenticatedUser(
            sub="demo-user",
            email="demo@enterprise-rag.local",
            name="Demo User",
            tenant_id="default",
            groups=["user"],
        )

    token = None
    if credentials and credentials.scheme.lower() == "bearer":
        token = credentials.credentials
    elif "access_token" in request.query_params:
        # Optional fallback for EventSource/SSE if needed
        token = request.query_params["access_token"]

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    claims = verify_cognito_token(token)
    email = claims.get("email", "")
    # Tenant isolation: prefer custom:tenant_id, fallback to user sub
    tenant_id = claims.get("custom:tenant_id") or claims.get("sub")

    return AuthenticatedUser(
        sub=claims["sub"],
        email=email,
        name=claims.get("name") or email.split("@")[0],
        tenant_id=tenant_id,
        groups=claims.get("cognito:groups", []),
    )

from app.demo_context import Principal

async def cognito_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """Drop-in replacement for demo_context.principal using verified Cognito JWTs."""
    user = await get_current_user(request, credentials)
    return Principal(
        subject=user.sub,
        tenant=user.tenant_id,
        groups=tuple(user.groups) if user.groups else ("workspace",),
        admin="admin" in user.groups,
    )