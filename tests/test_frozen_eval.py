import json
import runpy
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from video_agent.search import candidates, search, search_rows
from video_agent.semantic import semantic_search, semantic_search_rows
from test_semantic import FakeModel
from test_transcription import fixture, complete

ROOT = Path(__file__).resolve().parents[1]


def test_snapshot_runner_without_database_preserves_history_and_checks_hash(tmp_path, monkeypatch):
    namespace = runpy.run_path(str(ROOT / 'scripts/evaluate_retrieval.py'))
    run = namespace['run']
    monkeypatch.setenv('VIDEO_AGENT_DATA_DIR', str(tmp_path / 'no_database'))
    dataset = ROOT / 'evals/space_station_dev_v1/dataset.json'
    output = tmp_path / 'frozen'
    result = run(dataset, output, ['keyword'], 'frozen')
    assert result['candidate_count'] == 7 and not result['reads_active_database']
    assert result['methods']['keyword']['summary']['hit_at_k'] == .9
    assert not (tmp_path / 'no_database').exists()
    saved = (output / 'results.json').read_bytes()
    with pytest.raises(ValueError, match='already exists'):
        run(dataset, output, ['keyword'], 'frozen')
    assert saved == (output / 'results.json').read_bytes()
    corrupt = tmp_path / 'corrupt'
    corrupt.mkdir()
    manifest = json.loads(dataset.read_text())
    (corrupt / 'dataset.json').write_text(json.dumps(manifest))
    rows = json.loads((dataset.parent / 'corpus.json').read_text())
    rows[0]['text'] = '篡改的文本'
    (corrupt / 'corpus.json').write_text(json.dumps(rows))
    with pytest.raises(ValueError, match='Corpus changed'):
        run(corrupt / 'dataset.json', tmp_path / 'invalid', ['keyword'], 'frozen')
    assert not (tmp_path / 'invalid').exists()


def test_shared_rankers_equivalent_and_do_not_mutate_frozen_rows(fixture):
    client, settings, project, video = fixture
    complete(client, settings, video)
    rows = candidates(settings, project)
    original = deepcopy(rows)
    assert search_rows(rows, '太阳能', 3) == search(settings, project, '太阳能', 3)
    with patch('video_agent.semantic.load_model', return_value=FakeModel()), patch(
            'video_agent.semantic.model_config', return_value={'revision': 'test'}):
        live = semantic_search(settings, project, '从哪里获得电力', 3)
        frozen = semantic_search_rows(settings, 'frozen:test', rows, '从哪里获得电力', 3)
        assert frozen['results'] == live['results']
        assert frozen['index_key'] != live['index_key']
    assert rows == original


def test_live_mode_still_rejects_drift(tmp_path, monkeypatch):
    namespace = runpy.run_path(str(ROOT / 'scripts/evaluate_retrieval.py'))
    run = namespace['run']
    monkeypatch.setitem(run.__globals__, 'candidates', lambda *args: [])
    with pytest.raises(ValueError, match='Active transcripts/chunks differ'):
        run(ROOT / 'evals/space_station_dev_v1/dataset.json', tmp_path / 'live', ['keyword'])
    assert not (tmp_path / 'live').exists()
