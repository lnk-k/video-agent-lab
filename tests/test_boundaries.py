from copy import deepcopy

from video_agent.boundaries import inspect_boundaries
from video_agent.db import connect
from video_agent.plans import EditPlan
from test_transcription import fixture
from test_plans import prepared


def test_context_exposes_continuation_and_extension_budget(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    # Reproduce a dangling conditional followed by its completion.
    with connect(settings) as db:
        db.execute('UPDATE segments SET text=? WHERE id=?',
                   ('更多的功能的话', transcript['segments'][1]['id']))
        db.execute('UPDATE segments SET text=? WHERE id=?',
                   ('通过软件去开展', transcript['segments'][2]['id']))
        result = inspect_boundaries(db, project, EditPlan(**plan))
        b = result['boundaries'][0]
        assert b['before'] is None
        assert b['last']['text'] == '更多的功能的话'
        assert b['after']['text'] == '通过软件去开展'
        assert b['total_if_extend_to_next_end_ms'] == 9500
        assert b['extension_within_max'] is True
        shorter = deepcopy(plan)
        shorter['max_duration_ms'] = 8000
        assert inspect_boundaries(db, project, EditPlan(**shorter))['boundaries'][0]['extension_within_max'] is False
        assert db.execute('SELECT COUNT(*) FROM edit_plans').fetchone()[0] == 0


def test_foreign_project_context_is_not_exposed(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    other = client.post('/projects', json={'name': 'other'}).json()['id']
    with connect(settings) as db:
        result = inspect_boundaries(db, other, EditPlan(**plan))
    assert not result['validation']['valid']
    assert result['boundaries'] == []
    assert 'text' not in result['validation']['timeline'][0]


def test_hard_budget_does_not_treat_soft_target_as_required_fill(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    plan['target_duration_ms'] = 8000
    with connect(settings) as db:
        result = inspect_boundaries(db, project, EditPlan(**plan))
        assert result['validation']['valid']
        assert result['duration_budget']['remaining_hard_budget_ms'] == 3000
        assert result['duration_budget']['target_is_soft'] is True
        plan['target_duration_ms'] = plan['max_duration_ms'] = 6000
        over = inspect_boundaries(db, project, EditPlan(**plan))
        assert not over['validation']['valid']
        assert over['duration_budget']['remaining_hard_budget_ms'] == -1000
        assert over['boundaries'] == []
