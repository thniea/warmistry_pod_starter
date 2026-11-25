"""Team account lifecycle and revocable sessions. All changes join the caller's transaction."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from sqlalchemy import DateTime, ForeignKey, Index, String, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import Activity, User, utcnow
from .rbac import ROLES, lock_admin_edit, normalize_role


class AccountError(ValueError):
    pass


class AccountMeta(Base):
    __tablename__ = 'staff_account_metadata'
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), default='active')
    # Legacy users have no reliable creation time or creator.
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey('users.id'))


class LoginSession(Base):
    __tablename__ = 'staff_login_sessions'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    device: Mapped[str] = mapped_column(String(300), default='')
    ip: Mapped[str] = mapped_column(String(64), default='')
    __table_args__ = (Index('ix_staff_login_user_time', 'user_id', 'started_at'),)


def migrate_staff_roles(db):
    count = db.execute(update(User).where(User.role == 'staff').values(role='reviewer')).rowcount
    if count:
        db.add(Activity(actor='system', event='staff_rollout',
                        detail=f'Assigned Order reviewer to {count} existing staff accounts.'))
    return count


def status_of(user, meta):
    if meta and meta.status in ('suspended', 'revoked'):
        return meta.status
    return 'active' if user.active else 'revoked'


def _password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise AccountError('Enter a password between 12 and 1,024 characters.')
    return PasswordHasher().hash(password)


def create_account(db, actor, name, email, password, role):
    email = email.strip().lower()
    name = name.strip()
    if role not in ROLES:
        raise AccountError('Select a valid staff role.')
    if len(email) > 254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise AccountError('Enter a valid email address.')
    if not name or len(name) > 150:
        raise AccountError('Enter a full name of up to 150 characters.')
    lock_admin_edit(db, actor)
    if db.scalar(select(User.id).where(func.lower(User.email) == email)) is not None:
        raise AccountError('An account already exists for this email.')
    user = User(name=name, email=email, password_hash=_password_hash(password), role=role, active=True)
    try:
        with db.begin_nested():
            db.add(user)
            db.flush()
    except IntegrityError as exc:
        raise AccountError('An account already exists for this email.') from exc
    db.add(AccountMeta(user_id=user.id, status='active', created_by=actor.id, created_at=utcnow()))
    db.add(Activity(actor=str(actor.id), event='staff_create', detail=f'Created account #{user.id} as {ROLES[role]}.'))
    db.flush()
    return user


def _lock_user(db, user_id):
    if db.get_bind().dialect.name == 'sqlite':
        # SQLite has no row locks. Reserve the writer before reading the account.
        db.execute(update(User).where(User.id.is_(None)).values(active=User.active))
    return db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))


def change_account(db, actor, user_id, action, *, role=None, password=None):
    lock_admin_edit(db, actor)
    user = _lock_user(db, user_id)
    if user is None:
        raise AccountError('Staff account not found.')
    if action not in ('role', 'reset', 'suspend', 'activate', 'revoke', 'signout'):
        raise AccountError('Unknown account action.')
    meta = db.get(AccountMeta, user.id)
    status = status_of(user, meta)
    if status == 'revoked' and action != 'signout':
        raise AccountError('Access was revoked. This account is retained for its activity history.')
    if action == 'role' and role not in ROLES:
        raise AccountError('Select a valid staff role.')
    if action == 'role' and normalize_role(user.role) == role:
        return user
    removes_admin = action in ('suspend', 'revoke') or (action == 'role' and role != 'admin')
    if user.role == 'admin' and removes_admin:
        if actor.id == user.id:
            raise AccountError('You cannot remove your own administrator access.')
        remaining = db.scalar(select(func.count(User.id)).where(
            User.role == 'admin', User.active.is_(True), User.id != user.id))
        if remaining == 0:
            raise AccountError('At least one active administrator is required.')
    if action == 'activate' and status != 'suspended':
        raise AccountError('Only suspended accounts can be reactivated.')
    if action == 'suspend' and status != 'active':
        raise AccountError('Only active accounts can be suspended.')
    if action == 'role':
        detail = f'Changed account #{user.id} from {ROLES.get(normalize_role(user.role), "Unknown")} to {ROLES[role]}.'
        user.role = role
    elif action == 'reset':
        user.password_hash = _password_hash(password)
        detail = f'Reset password for account #{user.id}.'
    elif action == 'signout':
        detail = f'Signed account #{user.id} out of all devices.'
    else:
        if meta is None:
            meta = AccountMeta(user_id=user.id)
            db.add(meta)
        meta.status = {'revoke': 'revoked', 'suspend': 'suspended', 'activate': 'active'}[action]
        user.active = meta.status == 'active'
        detail = f'Changed account #{user.id} from {status} to {meta.status}.'
    revoke_sessions(db, user.id)
    db.add(Activity(actor=str(actor.id), event=f'staff_{action}', detail=detail))
    db.flush()
    return user


def _digest(token):
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        return None
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def start_session(db, user, ip, device):
    # Capture the hash used to authenticate, then check again under the same lock
    # held by account changes so a simultaneous reset cannot resurrect a session.
    verified_hash = user.password_hash
    current = _lock_user(db, user.id)
    if (current is None or not current.active or not normalize_role(current.role)
            or current.password_hash != verified_hash or status_of(current, db.get(AccountMeta, current.id)) != 'active'):
        raise AccountError('Sign-in details have changed. Please sign in again.')
    token = secrets.token_urlsafe(32)
    now = utcnow()
    db.add(LoginSession(id=_digest(token), user_id=current.id, started_at=now, expires_at=now + timedelta(hours=8),
                        ip=(ip or '')[:64], device=(device or '')[:300]))
    db.add(Activity(actor=str(current.id), event='login', detail='Signed in.'))
    db.flush()
    return token


def session_user(db, user_id, token):
    digest = _digest(token)
    if not digest or type(user_id) is not int:
        return None
    return db.scalar(select(User).join(LoginSession, LoginSession.user_id == User.id).where(
        User.id == user_id, User.active.is_(True), User.role.in_((*ROLES, 'staff')),
        LoginSession.id == digest, LoginSession.ended_at.is_(None), LoginSession.expires_at > utcnow()))


def end_session(db, user_id, token):
    digest = _digest(token)
    if digest and type(user_id) is int:
        _lock_user(db, user_id)
        result = db.execute(update(LoginSession).where(LoginSession.id == digest, LoginSession.user_id == user_id,
                            LoginSession.ended_at.is_(None)).values(ended_at=utcnow()))
        if result.rowcount:
            db.add(Activity(actor=str(user_id), event='logout', detail='Signed out.'))


def revoke_sessions(db, user_id):
    db.execute(update(LoginSession).where(LoginSession.user_id == user_id, LoginSession.ended_at.is_(None))
               .values(ended_at=utcnow()))
