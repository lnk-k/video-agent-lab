from unittest.mock import patch

import numpy as np

from video_agent.semantic import cache_key, semantic_search, SemanticUnavailable
from test_transcription import fixture, complete


class FakeModel:
    tokenizer = None

    def __init__(self):
        self.tokenizer = self
        self.document_calls = 0

    def get_sentence_embedding_dimension(self):
        return 2

    def encode(self, texts, **kwargs):
        if isinstance(texts, str):  # token count path
            return list(texts)
        if texts[0].startswith("为这个句子"):
            return np.array([[1., 0.]])
        self.document_calls += 1
        return np.array([[1., 0.] if '太阳能' in t else [0., 1.] for t in texts])


def test_cache_isolation_and_active_revision(fixture):
    client, settings, project, video = fixture
    complete(client, settings, video)
    model = FakeModel()
    with patch('video_agent.semantic.load_model', return_value=model), patch('video_agent.semantic.model_config', return_value={'revision':'test'}):
        request = {'query':'从哪里获得电力', 'method':'semantic'}
        first = client.post(f'/projects/{project}/search', json=request).json()
        assert first['results'][0]['start_ms'] == 3000
        assert not first['cache_hit']
        assert client.post(f'/projects/{project}/search', json=request).json()['cache_hit']
        assert model.document_calls == 1
        other = client.post('/projects', json={'name':'其他'}).json()['id']
        assert not client.post(f'/projects/{other}/search', json=request).json()['results']
        client.post(f'/videos/{video}/transcriptions', json={'force':True})
        complete(client, settings, video)
        new = client.post(f'/projects/{project}/search', json=request).json()
        assert not new['cache_hit'] and new['index_key'] != first['index_key']
        assert all(r['transcript_version'] == 2 for r in new['results'])
        # Broken cache is recomputed, never returned as NaN or stale results.
        path = settings.data_dir / 'embeddings' / f"{new['index_key']}.npz"
        path.write_bytes(b'broken')
        assert not client.post(f'/projects/{project}/search', json=request).json()['cache_hit']


def test_cache_signature_changes_with_content_unit_model():
    base = cache_key('p', 'chunk', [{'text':'x', 'chunk_version':'v1'}], {'revision':'a'})
    assert base != cache_key('q', 'chunk', [{'text':'x', 'chunk_version':'v1'}], {'revision':'a'})
    assert base != cache_key('p', 'segment', [{'text':'x', 'chunk_version':'v1'}], {'revision':'a'})
    assert base != cache_key('p', 'chunk', [{'text':'x', 'chunk_version':'v2'}], {'revision':'a'})
    assert base != cache_key('p', 'chunk', [{'text':'y', 'chunk_version':'v1'}], {'revision':'a'})
    assert base != cache_key('p', 'chunk', [{'text':'x', 'chunk_version':'v1'}], {'revision':'b'})


def test_unavailable_model_does_not_break_keyword(fixture):
    client, settings, project, video = fixture
    complete(client, settings, video)
    with patch('video_agent.semantic.load_model', side_effect=SemanticUnavailable('模型未安装')):
        assert client.post(f'/projects/{project}/search', json={'query':'电力','method':'semantic'}).status_code == 503
        assert client.post(f'/projects/{project}/search', json={'query':'太阳能'}).json()['results']
        assert not semantic_search(settings, project, '！！！', 3)['results']
