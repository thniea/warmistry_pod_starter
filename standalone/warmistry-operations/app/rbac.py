"""Role permissions for the operations workspace. Source roles stay stable in stored records."""
import hashlib
import json

from sqlalchemy import select, text, update
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import String, Text

from .db import Base
from .models import Activity, User


ROLES = {
    'admin': 'Administrator', 'operations': 'Operations manager', 'reviewer': 'Order reviewer',
    'designer': 'Designer', 'viewer': 'Viewer',
}
PERMISSIONS = {
    'reports': 'View performance reports', 'design_check': 'Check designs',
    'review': 'Approve print files', 'design_edit': 'Replace and generate artwork',
    'dispatch_test': 'Send test orders', 'dispatch_live': 'Send live production orders',
    'propose_provider': 'Propose a provider change', 'mapping': 'Change providers and SKU mappings',
    'notes': 'Add internal notes', 'customer_contact': 'View full customer contact details',
    'customer_export': 'Export customer data', 'activity': 'View the system activity log',
    'staff_admin': 'Manage staff and role permissions', 'api_admin': 'Manage API connections',
    'mode_admin': 'Switch fulfillment mode',
}
ADMIN_ONLY = {'staff_admin', 'api_admin', 'mode_admin'}
_DEFAULTS = {
    'admin': set(PERMISSIONS),
    'operations': set(PERMISSIONS) - ADMIN_ONLY - {'customer_export'},
    'reviewer': {'design_check', 'review', 'propose_provider', 'notes'},
    'designer': {'design_edit'},
    'viewer': set(),
}
# These limits express the roles shown to staff, even after administrators customize a row.
_EDITABLE = {
    'admin': set(),
    'operations': set(PERMISSIONS) - ADMIN_ONLY,
    'reviewer': {'review', 'design_check', 'design_edit', 'notes', 'propose_provider',
                 'customer_contact', 'reports', 'activity'},
    'designer': {'design_check', 'design_edit', 'notes', 'propose_provider', 'customer_contact'},
    'viewer': {'customer_contact'},
}


class RoleGrants(Base):
    __tablename__ = 'staff_role_grants'
    role: Mapped[str] = mapped_column(String(20), primary_key=True)
    grants_json: Mapped[str] = mapped_column(Text)


def normalize_role(role):
    return 'reviewer' if role == 'staff' else role if role in ROLES else ''


def editable(role, key):
    return key in _EDITABLE.get(role, ())


def matrix(db):
    result = {role: set(keys) for role, keys in _DEFAULTS.items()}
    for row in db.scalars(select(RoleGrants)):
        if row.role == 'admin' or row.role not in _EDITABLE:
            continue
        try:
            saved = json.loads(row.grants_json)
        except (TypeError, ValueError):
            saved = None
        result[row.role] = {k for k in saved if isinstance(k, str) and editable(row.role, k)} if isinstance(saved, list) else set()
    return result


def matrix_version(current):
    normalized = {role: sorted(keys) for role, keys in current.items()}
    return hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()


def allowed(db, user, key):
    role = normalize_role(user.role) if user and user.active else ''
    if not role or key not in PERMISSIONS:
        return False
    if role == 'admin':
        return True
    return key in matrix(db)[role]


def lock_access_changes(db):
    """Serialize changes to role policy and the set of active administrators.

    SQLite reserves its write transaction with a no-op write. PostgreSQL's transaction
    lock also serializes the first change, before any role settings have been saved.
    """
    if db.get_bind().dialect.name == 'postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(76134822, 1)'))
    else:
        db.execute(update(User).where(User.id.is_(None)).values(active=User.active))


def lock_admin_edit(db, actor):
    lock_access_changes(db)
    current = db.get(User, actor.id, populate_existing=True)
    if current is None or not current.active or current.role != 'admin':
        raise ValueError('Only an active administrator can manage staff access.')


def save_matrix(db, actor, grants, expected=None):
    """Save the submitted complete editable matrix, respecting locked cells and a version."""
    lock_admin_edit(db, actor)
    previous = matrix(db)
    if expected is not None and expected != matrix_version(previous):
        raise ValueError('Another administrator changed these permissions. Reload the matrix and try again.')
    if set(grants) - ROLES.keys():
        raise ValueError('Unknown role in the permission matrix.')
    if not set(_EDITABLE).difference({'admin'}).issubset(grants):
        raise ValueError('The permission matrix is incomplete. Reload the page and try again.')
    changes = []
    for role, selected in grants.items():
        selected = set(selected)
        if selected - PERMISSIONS.keys() or (role != 'admin' and selected - _EDITABLE[role]):
            raise ValueError('This permission cannot be assigned to the selected role.')
        if role == 'admin' or selected == previous[role]:
            continue
        row = db.get(RoleGrants, role)
        if row is None:
            row = RoleGrants(role=role)
            db.add(row)
        row.grants_json = json.dumps(sorted(selected))
        for key in sorted(selected ^ previous[role]):
            changes.append(f'{ROLES[role]}: {PERMISSIONS[key]} {"granted" if key in selected else "removed"}')
    if changes:
        db.add(Activity(actor=str(actor.id), event='permission_matrix', detail='; '.join(changes)))
        db.flush()
