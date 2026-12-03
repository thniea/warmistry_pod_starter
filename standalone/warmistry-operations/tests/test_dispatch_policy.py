from dataclasses import replace

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.dispatch_policy import KEY, policy
from app.models import Item, Job, State, User
from app.workflows import WorkflowError, release_order, review_item
from .test_workflow import FakeProvider, prepare


def set_live_config(monkeypatch):
    monkeypatch.setattr('app.dispatch_policy.settings',replace(settings,provider_test_mode=False))
    monkeypatch.setattr('app.direct_fulfillment.settings',replace(settings,dreamship_token='mock-ds'))
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')


def test_policy_preserves_render_limits_and_rejects_corrupt_configuration(monkeypatch):
    set_live_config(monkeypatch)
    with SessionLocal.begin() as db:
        assert policy(db).live_enabled
        row = State(key=KEY,value='{"mode":"test","separate_approver":true}')
        db.add(row)
        db.flush()
        assert policy(db).test_mode and policy(db).separate_approver
        row.value='invalid'
        assert policy(db).test_mode
        row.value='{"mode":"live"}'
        monkeypatch.setattr('app.dispatch_policy.settings',replace(settings,provider_test_mode=True))
        assert not policy(db).live_enabled and policy(db).test_mode
        monkeypatch.setattr('app.dispatch_policy.settings',replace(settings,provider_test_mode=False))
        monkeypatch.setenv('ENABLE_LIVE_DISPATCH','false')
        assert not policy(db).live_enabled


def test_live_dispatch_rechecks_mode_role_and_reviewer_before_claim(monkeypatch):
    set_live_config(monkeypatch)
    oid, iid = prepare()
    fake = FakeProvider()
    monkeypatch.setattr('app.workflows.adapter', lambda name, client: fake)
    with SessionLocal.begin() as db:
        db.add(State(key=KEY,value='{"mode":"live","separate_approver":true}'))
        reviewer = User(email='reviewer@example.test',role='reviewer',name='Reviewer',password_hash='fixture')
        db.add(reviewer); db.flush(); uid = reviewer.id
    with pytest.raises(WorkflowError,match='mode has changed'):
        release_order(oid,'dreamship',1,client=fake,expected_mode='test')
    with pytest.raises(WorkflowError,match='another staff member'):
        release_order(oid,'dreamship',1,client=fake,expected_mode='live')
    with pytest.raises(WorkflowError,match='permission'):
        release_order(oid,'dreamship',uid,client=fake,expected_mode='live')
    with SessionLocal.begin() as db:
        assert not db.scalar(select(Job)) and fake.calls==0
        review_item(db,iid,uid)
    release_order(oid,'dreamship',1,client=fake,expected_mode='live')
    assert fake.calls==1


def test_test_override_freezes_dreamship_test_flag_when_render_permits_live(monkeypatch):
    import json
    import httpx
    from app.providers import Dreamship
    set_live_config(monkeypatch)
    monkeypatch.setattr('app.providers.settings',replace(settings,dreamship_token='mock-ds',provider_test_mode=False))
    oid,_=prepare()
    with SessionLocal.begin() as db:
        db.add(State(key=KEY,value='{"mode":"test","separate_approver":true}'))
    calls=[]
    def mock(request):
        calls.append(json.loads(request.content)['test_order'])
        return httpx.Response(201,json={'id':'MOCK'})
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        jid=release_order(oid,'dreamship',1,client=client,expected_mode='test')
    with SessionLocal() as db:
        assert json.loads(db.get(Job,jid).submitted_snapshot)['test_order'] is True
    assert calls == [True]
