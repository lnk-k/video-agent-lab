"""Keyword ranking: substring words that jieba splits differently must still match."""
from video_agent.search import bigrams, search_rows, terms


def row(identifier, text, video_id='v1', start_ms=0):
    return {'id': identifier, 'text': text, 'video_id': video_id,
            'start_ms': start_ms, 'end_ms': start_ms + 1000}


def test_jieba_split_words_do_not_block_literal_match():
    assert terms('在轨建造') == {'建造', '轨'}          # 说明分词确实拆散了原词
    rows = [row('a', '中国全面转入空间站在轨建造任务阶段'),
            row('b', '技术验证 建造以及科学试验的任务')]
    results = search_rows(rows, '在轨建造', 3)
    assert results and results[0]['id'] == 'a'


def test_short_video_query_matches_literal_corpus_text():
    assert terms('直播和短视频') == {'直播', '短'}       # “视频”被并成“短视频”后丢失
    rows = [row('a', '你看他今天这些东西特别好啊 视频一下能刷多少个点击', video_id='v2'),
            row('b', '这个市场 和技术条件 不要被他们征服', video_id='v2')]
    results = search_rows(rows, '直播和短视频', 3)
    assert [r['id'] for r in results] == ['a']


def test_traditional_text_matches_simplified_query():
    rows = [row('a', '國際空間站發售了第一個模塊 中國空間站的建造比國際空間站晚20多年')]
    results = search_rows(rows, '国际空间站建造时间', 3)
    assert [r['id'] for r in results] == ['a']


def test_unrelated_query_returns_nothing():
    rows = [row('a', '空间站建造阶段的关键技术验证'), row('b', '喜剧艺术需要回到本体')]
    assert search_rows(rows, '氧气循环系统故障', 3) == []


def test_score_stays_within_zero_and_one():
    rows = [row('a', '空间站'), row('b', '空间站 建造 阶段 任务')]
    for item in search_rows(rows, '空间站建造', 3):
        assert 0 < item['score'] <= 1
        assert item['matched_terms']
        assert item['preview_url'].startswith('/videos/')


def test_limit_is_respected():
    rows = [row(f'c{i}', '空间站建设') for i in range(5)]
    assert len(search_rows(rows, '空间站建设', 2)) == 2


def test_bigrams_strip_punctuation_and_traditional():
    assert bigrams('國際空間站，建造') == bigrams('国际空间站建造')


def test_long_query_needs_real_bigram_overlap():
    """单个共享二字组（“航天”出现在“航天科技集团”）不应让长查询产生候选。

    这正是旧数据集 q28『航天员一次任务准确驻留多少天』在加入二字组后的回归来源。
    """
    rows = [row('a', '中国航天科技集团五院 总设计师介绍空间站建造情况')]
    assert search_rows(rows, '航天员一次任务准确驻留多少天', 3) == []
    # 同一个语料行对短查询仍可命中（长查询才适用覆盖率下限）
    assert [r['id'] for r in search_rows(rows, '航天', 3)] == ['a']


def test_bigram_floor_uses_query_length():
    from video_agent.search import MIN_GRAM_RATIO, MIN_GRAMS_FOR_FLOOR, bigrams as bg
    short = '在轨建造'
    long_query = '航天员一次任务准确驻留多少天'
    assert len(bg(short)) < MIN_GRAMS_FOR_FLOOR
    assert len(bg(long_query)) >= MIN_GRAMS_FOR_FLOOR
    assert 0 < MIN_GRAM_RATIO < 1
