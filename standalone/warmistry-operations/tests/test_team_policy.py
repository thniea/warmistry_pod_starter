from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import hashlib
import threading

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Activity, User, utcnow
from app.rbac import PERMISSIONS, allowed, editable, matrix, matrix_version, normalize_role, save_matrix
from app.team_accounts import (AccountError, AccountMeta, LoginSession, change_account, create_account,
                               end_session, session_user, start_session, status_of)


def test_legacy_reviewers_and_editable_matrix_are_enforced():
    with SessionLocal.begin() as db:
        owner = db.scalar(select(User))
        legacy = User(name='Legacy staff', email='legacy@example.test', password_hash='unused', role='staff', active=True)
        db.add(legacy)
        db.flush()
        assert normalize_role(legacy.role) == 'reviewer'
        assert allowed(db, legacy, 'review')
        assert not allowed(db, legacy, 'dispatch_live')
        assert not allowed(db, legacy, 'customer_contact')
        initial = matrix(db)
        version = matrix_version(initial)
        assert initial['admin'] == set(PERMISSIONS)
        assert not editable('admin', 'staff_admin')
        assert not editable('viewer', 'review')
        assert not editable('designer', 'dispatch_test')
        assert not editable('reviewer', 'dispatch_live')
        assert editable('operations', 'dispatch_live')
        with pytest.raises(ValueError, match='administrator'):
            save_matrix(db, legacy, initial)
        initial['reviewer'].add('customer_contact')
        initial['operations'].remove('dispatch_live')
        save_matrix(db, owner, initial, expected=version)
        assert allowed(db, legacy, 'customer_contact')
        with pytest.raises(ValueError, match='Another administrator'):
            save_matrix(db, owner, initial, expected=version)
        initial['viewer'].add('dispatch_live')
        with pytest.raises(ValueError, match='cannot be assigned'):
            save_matrix(db, owner, initial)
        assert not allowed(db, legacy, 'dispatch_live')
        assert db.scalar(select(func.count(Activity.id)).where(Activity.event == 'permission_matrix')) == 1


def test_active_session_expiry_role_change_and_account_lifecycle():
    with SessionLocal.begin() as db:
        owner = db.scalar(select(User))
        staff = create_account(db, owner, 'Designer', 'DES@EXAMPLE.TEST', 'ExamplePass123', 'designer')
        meta = db.get(AccountMeta, staff.id)
        assert meta.created_by == owner.id and meta.created_at is not None
        with pytest.raises(AccountError, match='already exists'):
            create_account(db, owner, 'New', ' DES@example.test ', 'OtherPassword123', 'admin')
        browser_a = start_session(db, staff, '127.0.0.1', 'Browser A')
        browser_b = start_session(db, staff, '', 'Browser B')
        record = db.get(LoginSession, hashlib.sha256(browser_a.encode()).hexdigest())
        assert record.id != browser_a and record.device == 'Browser A' and record.ip == '127.0.0.1'
        assert session_user(db, staff.id, browser_a).id == staff.id
        assert session_user(db, owner.id, browser_a) is None
        assert session_user(db, staff.id, None) is None
        end_session(db, staff.id, browser_b)
        assert session_user(db, staff.id, browser_b) is None
        assert session_user(db, staff.id, browser_a).id == staff.id
        record.expires_at = utcnow() - timedelta(minutes=1)
        assert session_user(db, staff.id, browser_a) is None
        first = start_session(db, staff, '', '')
        change_account(db, owner, staff.id, 'role', role='reviewer')
        assert staff.role == 'reviewer' and session_user(db, staff.id, first) is None
        second = start_session(db, staff, '', '')
        change_account(db, owner, staff.id, 'reset', password='NewPassword#123')
        assert session_user(db, staff.id, second) is None
        third = start_session(db, staff, '', '')
        change_account(db, owner, staff.id, 'suspend')
        assert status_of(staff, meta) == 'suspended' and session_user(db, staff.id, third) is None
        change_account(db, owner, staff.id, 'activate')
        assert status_of(staff, meta) == 'active' and session_user(db, staff.id, third) is None
        fourth = start_session(db, staff, '', '')
        change_account(db, owner, staff.id, 'signout')
        assert session_user(db, staff.id, fourth) is None
        change_account(db, owner, staff.id, 'revoke')
        assert status_of(staff, meta) == 'revoked' and not staff.active
        with pytest.raises(AccountError, match='revoked'):
            change_account(db, owner, staff.id, 'activate')
        with pytest.raises(AccountError):
            start_session(db, staff, '', '')
        assert db.get(User, staff.id) is not None


def test_old_inactive_account_and_self_protection_have_no_new_creation_date():
    with SessionLocal.begin() as db:
        owner = db.scalar(select(User))
        old = User(email='old@example.test', role='staff', password_hash='unused', active=False)
        db.add(old)
        db.flush()
        assert status_of(old, None) == 'revoked'
        for action in ('suspend', 'revoke', 'role'):
            with pytest.raises(AccountError, match='own'):
                change_account(db, owner, owner.id, action, role='viewer')
        assert db.get(AccountMeta, old.id) is None
        assert owner.active and owner.role == 'admin'


def test_concurrent_admin_demotions_leave_one_active_admin():
    with SessionLocal.begin() as db:
        owner = db.scalar(select(User))
        other = create_account(db, owner, 'Second admin', 'admin2@example.test', 'NewAdminPassword123', 'admin')
        primary_id, other_id = owner.id, other.id
    barrier = threading.Barrier(2)

    def demote(actor_id, target_id):
        with SessionLocal.begin() as db:
            actor = db.get(User, actor_id)
            barrier.wait(timeout=5)
            try:
                change_account(db, actor, target_id, 'role', role='viewer')
                return True
            except ValueError:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(demote, primary_id, other_id)
        second = pool.submit(demote, other_id, primary_id)
        assert sorted([first.result(timeout=8), second.result(timeout=8)]) == [False, True]
    with SessionLocal() as db:
        assert db.scalar(select(func.count(User.id)).where(User.active.is_(True), User.role == 'admin')) == 1


def test_rollout_assigns_legacy_staff_once_and_preserves_account_status():
    from app.team_accounts import migrate_staff_roles
    from app.models import Activity
    with SessionLocal.begin() as db:
        db.add_all([User(email=f'old-{i}@example.test',role='staff',password_hash='fixture',active=active)
                    for i,active in enumerate((True, False))])
        db.flush()
        assert migrate_staff_roles(db) == 2
        assert migrate_staff_roles(db) == 0
        assert [(u.role,u.active) for u in db.scalars(select(User).where(User.email.like('old-%')).order_by(User.id))] == [
            ('reviewer',True),('reviewer',False)]
        assert len(db.scalars(select(Activity).where(Activity.event == 'staff_rollout')).all()) == 1
