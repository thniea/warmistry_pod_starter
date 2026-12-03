"""Workspace dispatch controls. An operator may tighten the Render deployment limits."""
from dataclasses import dataclass
import json
import os

from fastapi import Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .config import settings
from .db import SessionLocal
from .models import Activity, State, User
from .rbac import allowed, lock_access_changes

KEY = 'manual_dispatch_policy'


@dataclass(frozen=True)
class DispatchPolicy:
    test_mode: bool
    live_available: bool
    separate_approver: bool

    @property
    def mode(self):
        return 'test' if self.test_mode else 'live'

    @property
    def live_enabled(self):
        return self.live_available and not self.test_mode


def policy(db=None, *, lock=False):
    if db is None:
        with SessionLocal() as session:
            return policy(session)
    query = select(State).where(State.key == KEY)
    if lock:
        # Serialize the initial claim as well as later edits on both supported databases.
        insert = postgres_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
        db.execute(insert(State).values(key=KEY, value='{}').on_conflict_do_nothing(index_elements=['key']))
        query = query.with_for_update().execution_options(populate_existing=True)
    saved = db.scalar(query)
    try:
        data = json.loads(saved.value) if saved else {}
        if not isinstance(data, dict) or data.get('mode') not in (None, 'live', 'test'):
            raise ValueError
    except (ValueError, TypeError):
        # A damaged record must not relax a production control.
        data = {'mode': 'test', 'separate_approver': True}
    live_available = not settings.provider_test_mode and os.getenv('ENABLE_LIVE_DISPATCH', '').lower() == 'true'
    return DispatchPolicy(settings.provider_test_mode or data.get('mode') == 'test',
                          live_available, data.get('separate_approver', False) is not False)


def separation_error(lines, actor_id, rules):
    if rules.test_mode or not rules.separate_approver or actor_id is None:
        return ''
    if any(not i.reviewed_by or i.reviewed_by == actor_id for i in lines):
        return 'Live dispatch requires a recorded approval by another staff member for every item in this shipment.'
    return ''


def install(app, require_admin, get_db, guard, redirect):
    @app.post('/integrations/dispatch-policy')
    def save_policy(request: Request, mode: str = Form(...), separate_approver: str = Form(''),
                    confirm_live: str = Form(''), csrf: str = Form(''),
                    user=Depends(require_admin), db=Depends(get_db)):
        guard(request, csrf)
        lock_access_changes(db)
        before = policy(db, lock=True)
        actor = db.get(User, user.id, populate_existing=True, with_for_update=True)
        if not actor or not actor.active or not allowed(db, actor, 'mode_admin'):
            raise HTTPException(403)
        if mode not in ('live', 'test') or separate_approver not in ('', 'yes'):
            raise HTTPException(400, detail='Invalid dispatch policy.')
        if mode == 'live':
            if not before.live_available:
                raise HTTPException(409, detail='The Render environment blocks live dispatch.')
            if before.test_mode and confirm_live != 'yes':
                raise HTTPException(400, detail='Confirm the change to live dispatch.')
        separate = separate_approver == 'yes'
        db.get(State, KEY).value = json.dumps({'mode': mode, 'separate_approver': separate})
        db.add(Activity(actor=str(actor.id), event='dispatch_policy',
                        detail=f'{before.mode.upper()} → {mode.upper()} · Separate approver: {separate}'))
        db.commit()
        return redirect('/integrations?section=dispatch', 'Dispatch policy saved.')
