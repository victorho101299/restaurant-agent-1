from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.models import RestaurantTenant, UserAccount, UserSession

SESSION_COOKIE_NAME = "mise_session"


@dataclass(frozen=True)
class AuthPrincipal:
    user_id: str
    email: str
    full_name: str
    role: str  # "founder" | "owner"
    tenant_id: str | None = None
    tenant_slug: str | None = None
    tenant_name: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "user_id": self.user_id,
            "email": self.email,
            "full_name": self.full_name,
            "role": self.role,
            "tenant_id": self.tenant_id,
            "tenant_slug": self.tenant_slug,
            "tenant_name": self.tenant_name,
        }


def hash_password(password: str) -> str:
    """Hash a password using salted scrypt from Python's stdlib."""
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=2**14, r=8, p=1)
    return f"scrypt${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt, expected_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=2**14, r=8, p=1)
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def _digest_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_principal(db: Session, user: UserAccount) -> AuthPrincipal:
    tenant_slug = None
    tenant_name = None
    if user.tenant_id:
        tenant = db.scalar(select(RestaurantTenant).where(RestaurantTenant.id == user.tenant_id))
        if tenant is not None:
            tenant_slug = tenant.slug
            tenant_name = tenant.name
    return AuthPrincipal(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        tenant_id=user.tenant_id,
        tenant_slug=tenant_slug,
        tenant_name=tenant_name,
    )


def authenticate_user(
    db: Session,
    email: str,
    password: str,
    expected_role: str | None = None,
    expected_tenant_slug: str | None = None,
) -> tuple[UserAccount, AuthPrincipal] | tuple[None, str]:
    """
    Verify email/password and enforce portal scope:
    - Founder login portal rejects owner credentials.
    - Restaurant owner login portal (/r/{slug}/login) rejects founder and other restaurants' owners.
    """
    normalized_email = email.strip().lower()
    user = db.scalar(select(UserAccount).where(UserAccount.email == normalized_email))
    if user is None or not user.active or not verify_password(password, user.password_hash):
        return None, "電郵地址或密碼不正確，請檢查後再試。"

    principal = build_principal(db, user)

    if expected_role and principal.role != expected_role:
        if expected_role == "founder":
            return None, "此入口僅限創辦人控制台登入，請前往您餐廳的專屬老闆登入頁。"
        return None, "此帳號屬於創辦人角色，請前往創辦人控制台登入頁。"

    if expected_tenant_slug:
        if principal.role != "owner" or principal.tenant_slug != expected_tenant_slug:
            return None, f"此帳號不屬於餐廳「{expected_tenant_slug}」，無法跨店登入。"

    return user, principal


def create_session(db: Session, user: UserAccount, ttl_hours: int = 168) -> str:
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    sess = UserSession(
        user_id=user.id,
        token_hash=_digest_token(raw_token),
        expires_at=expires_at,
        revoked=False,
    )
    db.add(sess)
    db.flush()
    return raw_token


def resolve_session_token(db: Session, raw_token: str | None) -> AuthPrincipal | None:
    if not raw_token:
        return None
    sess = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == _digest_token(raw_token),
            UserSession.revoked.is_(False),
        )
    )
    if sess is None:
        return None
    if _normalize_utc(sess.expires_at) <= datetime.now(timezone.utc):
        return None

    user = db.scalar(select(UserAccount).where(UserAccount.id == sess.user_id, UserAccount.active.is_(True)))
    if user is None:
        return None
    return build_principal(db, user)


def revoke_session_token(db: Session, raw_token: str | None) -> None:
    if not raw_token:
        return
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == _digest_token(raw_token)))
    if sess is not None:
        sess.revoked = True
        db.flush()
