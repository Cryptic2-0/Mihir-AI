"""Audit evidence: asserts CURRENT behavior, including unsafe outcomes. Not regression tests."""
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'py-image-analysis'))
for k, v in {'CONFIG_FROM_ENV':'true','GEMINI_API_KEY':'audit-no-live-key','RECORD_DB_HOST':'record-db.invalid','DB_HOST':'crm-db.invalid','STAGE_DB_HOST':'stage-db.invalid','BACKGROUND_TASKS_ENABLED':'false','REDIS_URL':''}.items():
    os.environ[k]=v
import asyncio, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from app.config import Settings
from app.core import step_verdict as sv, floor_stage_source as fs, step_stage as ss
from app.core.ingest_worker import FraudCheck
from app.core.intake_gate import IntakeResult
from app.core.costing import Usage
from app.services.embedding_service import EmbeddingService

@pytest.fixture
def settings():
    return Settings(_env_file=None, gemini_api_key='audit-no-live-key', record_db_host='record-db.invalid',
                    pipeline_state_enabled=False, upright_enabled=False, near_copy_enabled=False,
                    tamper_check_enabled=False, scene_analysis_enabled=False)

@pytest.fixture
def job():
    return dict(job_id=2, subject='dh:202', dh_id=202, image_id='img_shared',
                source_url='https://example.invalid/new.jpg', dealer_id='NEW_ACCOUNT', post_user='U2',
                attempts=0, queued_at='2026-10-26 12:00:00',
                meta=dict(latitude=22.0, longitude=88.0, visit_date='2026-10-26'))

@pytest.fixture
def service(settings, monkeypatch):
    svc=EmbeddingService.__new__(EmbeddingService)
    svc.settings=settings
    svc.store=Mock()
    svc._already_held=AsyncMock(return_value=(None,None))
    svc._release=Mock(return_value=None)
    svc._standing_refusal=AsyncMock(return_value=None)
    svc._local_gate=Mock(return_value=None)
    svc._embed_and_probe=AsyncMock(return_value=([1.0],None,None,{},None,None))
    svc._record_scene=AsyncMock()
    svc._record_print=AsyncMock()
    svc._record_intake=Mock(return_value='intake-id')
    svc._tamper=AsyncMock(return_value=(None,Usage()))
    svc._settle=AsyncMock()
    return svc

@pytest.mark.parametrize('status_code',[429,503])
def test_failed_intake_is_returned_as_success(service,monkeypatch,status_code):
    from app.core import intake_reuse
    monkeypatch.setattr(intake_reuse,'check_intake_once',AsyncMock(return_value=(
        IntakeResult(status='error',message=f'Gemini API returned {status_code}'),False)))
    result=asyncio.run(service.ingest_image(b'audit-image','image/png',with_scene=False))
    assert result.status=='success'
    assert result.rate_limited is False
    print(f'INTAKE {status_code}: ingest={result.status}, rate_limited={result.rate_limited}')

def test_prior_image_approval_overrides_new_visit_fraud(settings,job,monkeypatch):
    check=FraudCheck(image_id=job['image_id'],candidates=1,saved=1,fraud='fraud',answered=True)
    monkeypatch.setattr(sv,'check_fraud',AsyncMock(return_value=check))
    monkeypatch.setattr(sv,'_decided_review',Mock(return_value={'decision':True,'reviewer':'old-review'}))
    opened=Mock()
    monkeypatch.setattr(sv,'_open_review',opened)
    result=asyncio.run(sv.run_verdict(job,settings=settings))
    assert result.pipeline_state=='cleared' and result.next_step is None
    assert opened.call_count==0
    print('NEW VISIT, SAME HASH, FRAUD: cleared by old image approval; no new review')

def test_review_write_failure_finishes_without_retry(settings,job,monkeypatch):
    monkeypatch.setattr(sv,'check_fraud',AsyncMock(return_value=FraudCheck(image_id=job['image_id'],fraud='fraud')))
    monkeypatch.setattr(sv,'_decided_review',Mock(return_value=None))
    monkeypatch.setattr(sv,'_open_review',Mock(return_value=False))
    result=asyncio.run(sv.run_verdict(job,settings=settings))
    assert result.pipeline_state=='in_review' and result.next_step is None
    assert 'could NOT be opened' in result.note
    print('REVIEW WRITE FAILURE: normal StepResult, no retry, no reviewer row')

class EmptyGateDB:
    def ensure_table(self,*a): pass
    def select(self,sql,*a):
        return []

def test_zero_candidates_clears_but_cannot_stage(settings,job,monkeypatch):
    monkeypatch.setattr(sv,'check_fraud',AsyncMock(return_value=FraudCheck(image_id=job['image_id'])))
    monkeypatch.setattr(sv,'_decided_review',Mock(return_value=None))
    verdict=asyncio.run(sv.run_verdict(job,settings=settings))
    assert verdict.next_step=='stage'
    keeper=Mock(); keeper.delete.return_value=False
    refreshed=fs.refresh_for_image(job['image_id'],record_db=EmptyGateDB(),reading_store=keeper)
    assert refreshed['passed'] is False and refreshed['written']==0 and not refreshed['read_failed']
    monkeypatch.setattr(ss,'refresh_for_image',Mock(return_value=refreshed))
    staged=asyncio.run(ss.run_stage(job,settings=settings))
    assert staged.pipeline_state=='cleared' and staged.next_step is None
    print('NO CANDIDATES: verdict queues stage; stage finishes with 0 readings; no retry')

def test_sync_release_lookup_blocks_event_loop(service,monkeypatch):
    service._release=Mock(side_effect=lambda _: (time.sleep(.2),None)[1])
    service._intake=AsyncMock(return_value=(None,''))
    async def exercise():
        tick=[]
        async def heartbeat():
            await asyncio.sleep(.01)
            tick.append(time.perf_counter())
        start=time.perf_counter()
        await asyncio.gather(heartbeat(),service.ingest_image(b'audit-image','image/png',with_scene=False))
        return tick[0]-start
    delay=asyncio.run(exercise())
    assert delay>.18
    print(f'10ms EVENT LOOP HEARTBEAT: delayed {delay:.3f}s by 200ms release lookup')

def test_reopening_and_rejecting_review_never_retracts_reading(monkeypatch):
    from app.api.v1.endpoints import review
    from app.models.schemas import ReviewDecision
    monkeypatch.setattr(review,'record_db_enabled',lambda:True)
    monkeypatch.setattr(review,'_reopen',Mock(return_value={'image_id':'img_shared','decision':None}))
    monkeypatch.setattr(review,'_decide',Mock(return_value={'image_id':'img_shared','decision':False}))
    monkeypatch.setattr(review,'_move_pipeline',Mock())
    monkeypatch.setattr(review,'_dossier',Mock(return_value={}))
    monkeypatch.setattr(review,'_item',lambda row,dossier:row)
    stage=Mock(); monkeypatch.setattr(review,'_add_stage_job',stage)
    refresh=Mock(); monkeypatch.setattr(fs,'refresh_for_image',refresh)
    asyncio.run(review.reopen_review('img_shared',reason='audit'))
    asyncio.run(review.decide_review('img_shared',ReviewDecision(approved=False,note='reject after review')))
    assert stage.call_count==0 and refresh.call_count==0
    print('REOPEN THEN REJECT: review changes; neither stage refresh nor stage job runs')

def test_sensitive_review_route_accepts_no_authentication(monkeypatch):
    from app.api.v1.endpoints import review
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.models.schemas import ReviewItem
    monkeypatch.setattr(review,'record_db_enabled',lambda:True)
    changed=Mock(return_value={'image_id':'img_shared','decision':True})
    monkeypatch.setattr(review,'_decide',changed)
    monkeypatch.setattr(review,'_move_pipeline',Mock())
    monkeypatch.setattr(review,'_add_stage_job',Mock())
    monkeypatch.setattr(review,'_dossier',Mock(return_value={}))
    monkeypatch.setattr(review,'_item',lambda row,dossier:ReviewItem(image_id=row['image_id']))
    app=FastAPI(); app.include_router(review.router,prefix='/api/v1/review')
    client=TestClient(app)
    response=client.post('/api/v1/review/img_shared',json={'approved':True,'reviewer':'anyone','note':'audit'})
    assert changed.call_count==1 and response.status_code==200
    print(f'UNAUTHENTICATED APPROVAL: HTTP {response.status_code}, mutation invoked')

def test_changed_url_payload_skips_its_own_gate(settings,job,monkeypatch):
    from app.core import step_intake as si
    from app.core.image_id import content_id
    from app.models.schemas import EmbedResult
    old=b'approved-photo'; changed=b'changed-photo'
    job['image_id']=content_id(old); job['meta']['door_answered']=True
    monkeypatch.setattr(si,'fetch_image',AsyncMock(return_value=(changed,'image/png')))
    monkeypatch.setattr(si,'validate_image',Mock())
    monkeypatch.setattr(si,'get_pipeline_store',lambda:Mock())
    svc=SimpleNamespace(ingest_image=AsyncMock(return_value=EmbedResult(image_id=content_id(changed),status='success')),
                        record_url=AsyncMock())
    result=asyncio.run(si.run_intake(job,settings=settings,service=svc))
    called=svc.ingest_image.call_args.kwargs
    assert called['with_intake'] is False and called['image_bytes']==changed
    assert result.image_id!=job['image_id'] and result.next_step=='verdict'
    print('URL CONTENT CHANGED: new bytes passed with_intake=False; original hash never checked')

def test_pair_approval_does_not_decide_photo_review(monkeypatch):
    from app.api.v1.endpoints import compare
    from fastapi import BackgroundTasks
    photo_reviews=Mock(); photo_reviews.get.return_value={'decision':None}
    monkeypatch.setattr('app.core.review_record.get_review_store',lambda:photo_reviews)
    approval=Mock(); approval.put.return_value={'approved':True}
    comparisons=Mock(); comparisons.get.return_value={'comparison_id':'pair','left_image_id':'img_shared'}
    monkeypatch.setattr(compare,'record_db_enabled',lambda:True)
    monkeypatch.setattr(compare,'get_comparison_record_store',lambda:comparisons)
    monkeypatch.setattr(compare,'get_approval_record_store',lambda:approval)
    monkeypatch.setattr(compare,'_from_row',lambda row,approval:approval)
    background=BackgroundTasks()
    result=asyncio.run(compare.approve_verdict('pair',background,approved=True,reviewer='head office'))
    assert result['approved'] is True
    assert photo_reviews.decide.call_count==0 and photo_reviews.reopen.call_count==0
    assert len(background.tasks)==1
    assert 'r.decision IS NULL OR r.decision = 0' in fs.REVIEW_VETO_SQL
    print('WORKFLOW PAIR APPROVAL: writes image_approvals only; open photo review remains a stage veto')

