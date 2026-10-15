import pytest
from pydantic import ValidationError
from video_agent.context import read_context
from video_agent.agent import BatchContextArgs
from video_agent.db import connect
from test_transcription import fixture
from test_plans import prepared


def test_batch_union_is_deduplicated_and_same_as_single_reads(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    ids = plan['clips'][0]['segment_ids']
    with connect(settings) as db:
        expected = {r['id']: r for i in ids for r in read_context(db,project,[i])}
        result = read_context(db,project,ids+ids)
    assert {r['id']:r for r in result} == expected
    assert len(result) == len(expected)
    assert [r['ordinal'] for r in result] == sorted(r['ordinal'] for r in result)


def test_batch_rejects_entire_mixed_project_request(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    other = client.post('/projects',json={'name':'other'}).json()['id']
    with connect(settings) as db:
        with pytest.raises(ValueError):
            read_context(db,other,plan['clips'][0]['segment_ids'])
        with pytest.raises(ValueError):
            read_context(db,project,[plan['clips'][0]['segment_ids'][0],'unknown'])


@pytest.mark.parametrize('payload', [
    {'segment_ids':[]}, {'segment_ids':['x']*9},
    {'segment_ids':['x'],'radius':4}, {'segment_ids':['x'],'radius':True},
])
def test_batch_bounds(payload):
    with pytest.raises(ValidationError):
        BatchContextArgs(**payload)


def test_batch_keeps_historical_transcripts_separate(fixture):
    from test_transcription import complete
    client, settings, project, video, old, plan = prepared(fixture)
    client.post(f'/videos/{video}/transcriptions',json={'force':True})
    complete(client,settings,video)
    new = client.get(f'/videos/{video}/transcript').json()
    assert old['id'] != new['id']
    with connect(settings) as db:
        rows = read_context(db,project,[old['segments'][0]['id'],new['segments'][0]['id']])
    assert {r['transcript_id'] for r in rows} == {old['id'],new['id']}
    assert len({r['id'] for r in rows}) == len(rows)
