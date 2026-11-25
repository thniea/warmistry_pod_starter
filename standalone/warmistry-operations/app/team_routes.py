"""Administrator-facing team directory, permission editor and staff profiles."""

import csv
import io
from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from . import rbac, team_accounts as accounts
from .customer_workspace import when
from .models import Activity, User
from .staff_metrics import ACTIVITY_FILTERS, staff_directory_metrics, staff_kpis, staff_timeline

STATUSES = {'active': 'Active', 'suspended': 'Suspended', 'revoked': 'Revoked'}
PAGE_SIZE = 25
SESSION_PAGE_SIZE = 12


def page_url(path, **params):
    query = urlencode({k: v for k, v in params.items() if v not in (None, '')})
    return path + ('?' + query if query else '')


def page_bounds(page, count, size):
    pages = max(1, (count + size - 1) // size)
    return min(max(page, 1), pages), pages


def is_session_active(record, now):
    expiration = record.expires_at
    if expiration.tzinfo is None:
        expiration = expiration.replace(tzinfo=timezone.utc)
    return record.ended_at is None and expiration > now


def csv_text(value):
    text = '' if value is None else str(value)
    # A spreadsheet must treat identifiers and other recorded values as text.
    if text.startswith(('\t', '\r', '\n')) or text.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + text
    return text


def install(app, require_admin, get_db, guard, render, redirect, ph):
    def staff_or_404(db, user_id):
        member = db.get(User, user_id)
        if member is None:
            raise HTTPException(404, detail='Staff account not found')
        return member

    @app.get('/staff', response_class=HTMLResponse)
    def team_directory(request: Request, q: str = '', role: str = '', status: str = '', page: int = 1,
                       u: User = Depends(require_admin), db: Session = Depends(get_db)):
        q = q.strip()[:150]
        role = role if role in rbac.ROLES else ''
        status = status if status in STATUSES else ''
        stmt = select(User, accounts.AccountMeta).outerjoin(
            accounts.AccountMeta, accounts.AccountMeta.user_id == User.id)
        if q:
            stmt = stmt.where(or_(func.lower(User.name).contains(q.lower(), autoescape=True),
                                  func.lower(User.email).contains(q.lower(), autoescape=True)))
        if role:
            stmt = stmt.where(User.role.in_((role, 'staff')) if role == 'reviewer' else User.role == role)
        if status:
            effective_status = case(
                (accounts.AccountMeta.status.in_(('suspended', 'revoked')), accounts.AccountMeta.status),
                (User.active.is_(True), 'active'), else_='revoked')
            stmt = stmt.where(effective_status == status)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        page, pages = page_bounds(page, total, PAGE_SIZE)
        records = db.execute(stmt.order_by(User.name, User.email, User.id).offset((page - 1) * PAGE_SIZE)
                             .limit(PAGE_SIZE)).all()
        users = [member for member, _ in records]
        stats = staff_directory_metrics(db, users)
        last_logins = dict(db.execute(
            select(accounts.LoginSession.user_id, func.max(accounts.LoginSession.started_at))
            .where(accounts.LoginSession.user_id.in_([member.id for member in users]))
            .group_by(accounts.LoginSession.user_id)).all())
        rows = [dict(member=m, role=rbac.normalize_role(m.role), status=accounts.status_of(m, meta),
                     stats=stats[m.id], last_login=last_logins.get(m.id)) for m, meta in records]
        matrix = rbac.matrix(db)
        return render(request, 'staff.html', dict(rows=rows, matrix=matrix, editable=rbac.editable,
                      version=rbac.matrix_version(matrix), roles=rbac.ROLES, permissions=rbac.PERMISSIONS,
                      statuses=STATUSES, q=q, role=role, status=status, total=total, page=page, pages=pages,
                      page_link=lambda n: page_url('/staff', q=q, role=role, status=status, page=n),
                      when=when), u)

    @app.post('/staff')
    def team_create(request: Request, email: str = Form(...), name: str = Form(''), password: str = Form(...),
                    role: str = Form('reviewer'), _=Depends(guard), u: User = Depends(require_admin),
                    db: Session = Depends(get_db)):
        try:
            member = accounts.create_account(db, u, name, email, password, role)
            member_id = member.id
            db.commit()
        except ValueError as exc:
            db.rollback()
            return redirect('/staff', str(exc))
        return redirect(f'/staff/{member_id}', 'Staff account created. Share the initial password securely.')

    @app.post('/staff/matrix')
    def team_matrix(request: Request, grant: list[str] = Form(default=[]), version: str = Form(...),
                    _=Depends(guard), u: User = Depends(require_admin), db: Session = Depends(get_db)):
        grants = {role: set() for role in rbac.ROLES}
        for pair in grant:
            role, separator, permission = pair.partition(':')
            if not separator or role not in grants or permission not in rbac.PERMISSIONS:
                raise HTTPException(400, detail='Invalid permission selection')
            grants[role].add(permission)
        try:
            rbac.save_matrix(db, u, grants, expected=version)
            db.commit()
        except ValueError as exc:
            db.rollback()
            return redirect('/staff', str(exc))
        return redirect('/staff', 'Role permissions updated.')

    @app.get('/staff/{user_id}', response_class=HTMLResponse)
    def team_profile(user_id: int, request: Request, category: str = '', start: str = '', end: str = '',
                     page: int = 1, sessions_page: int = 1, manage: str = '',
                     u: User = Depends(require_admin), db: Session = Depends(get_db)):
        member = staff_or_404(db, user_id)
        meta = db.get(accounts.AccountMeta, user_id)
        creator = db.get(User, meta.created_by) if meta and meta.created_by is not None else None
        if category not in ACTIVITY_FILTERS:
            raise HTTPException(400, detail='Unknown activity filter')
        try:
            activity = staff_timeline(db, member, category=category, date_from=start or None,
                                      date_to=end or None, page=page, page_size=25)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc))
        login_records = select(accounts.LoginSession).where(accounts.LoginSession.user_id == user_id)
        session_count = db.scalar(select(func.count()).select_from(login_records.subquery())) or 0
        sessions_page, session_pages = page_bounds(sessions_page, session_count, SESSION_PAGE_SIZE)
        logins = db.scalars(login_records.order_by(accounts.LoginSession.started_at.desc(), accounts.LoginSession.id)
                            .offset((sessions_page - 1) * SESSION_PAGE_SIZE).limit(SESSION_PAGE_SIZE)).all()
        last_login = db.scalar(select(func.max(accounts.LoginSession.started_at))
                               .where(accounts.LoginSession.user_id == user_id))
        now = datetime.now(timezone.utc)
        path = f'/staff/{user_id}'
        filters = {'category': category, 'start': start, 'end': end}
        return render(request, 'staff_profile.html', dict(
            member=member, meta=meta, creator=creator, role=rbac.normalize_role(member.role), roles=rbac.ROLES,
            status=accounts.status_of(member, meta), statuses=STATUSES, manage=manage, when=when,
            last_login=last_login, kpi=staff_kpis(db, member), timeline=activity, sessions=logins,
            category=category, start=start, end=end, categories=ACTIVITY_FILTERS, sessions_page=sessions_page,
            session_pages=session_pages, session_active=lambda login: is_session_active(login, now),
            timeline_link=lambda n: page_url(path, **filters, page=n, sessions_page=sessions_page) + '#activity',
            session_link=lambda n: page_url(path, **filters, page=activity['page'], sessions_page=n) + '#sessions',
            csv_link=page_url(path + '/activity.csv', **filters)), u)

    @app.get('/staff/{user_id}/activity.csv')
    def team_activity_export(user_id: int, category: str = '', start: str = '', end: str = '',
                             u: User = Depends(require_admin), db: Session = Depends(get_db)):
        member = staff_or_404(db, user_id)
        if category not in ACTIVITY_FILTERS:
            raise HTTPException(400, detail='Unknown activity filter')
        try:
            timeline = staff_timeline(db, member, category=category, date_from=start or None,
                                      date_to=end or None, page_size=None)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc))
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer)
        writer.writerow(('Time (US Pacific)', 'Action', 'Object', 'Result'))
        for row in timeline['rows']:
            writer.writerow([csv_text(x) for x in (when(row['at']), row['action'], row['object'], row['result'])])
        db.add(Activity(actor=str(u.id), event='staff_activity_export',
                        detail=f'Staff #{user_id} · {len(timeline["rows"])} events'))
        db.commit()
        return Response(content=buffer.getvalue().encode('utf-8-sig'), media_type='text/csv',
                        headers={'Content-Disposition': f'attachment; filename="staff-{user_id}-activity.csv"'})

    @app.post('/staff/{user_id}/{action}')
    def team_action(user_id: int, action: str, request: Request, role: str = Form(''), password: str = Form(''),
                    confirm: str = Form(''), _=Depends(guard), u: User = Depends(require_admin),
                    db: Session = Depends(get_db)):
        action = 'revoke' if action == 'deactivate' else action
        messages = {'role': 'Role updated.', 'reset': 'Password reset. All previous sessions have ended.',
                    'suspend': 'Account suspended.', 'activate': 'Account reactivated.',
                    'revoke': 'Access revoked. Activity history retained.',
                    'signout': 'All devices have been signed out.'}
        if action not in messages:
            raise HTTPException(404)
        if action == 'revoke' and confirm != 'revoke':
            raise HTTPException(400, detail='Confirm revocation on the staff profile.')
        staff_or_404(db, user_id)
        try:
            accounts.change_account(db, u, user_id, action, role=role, password=password)
            db.commit()
        except ValueError as exc:
            db.rollback()
            return redirect(f'/staff/{user_id}', str(exc))
        if user_id == u.id and action in ('reset', 'signout'):
            request.session.clear()
            return redirect('/login', messages[action])
        return redirect(f'/staff/{user_id}', messages[action])
