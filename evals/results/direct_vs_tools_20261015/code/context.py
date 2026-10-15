"""Bounded, project-scoped context reads with overlapping segments deduplicated."""


def read_context(db, project, segment_ids, radius=1):
    if not 1 <= len(segment_ids) <= 8 or not 1 <= radius <= 3:
        raise ValueError('上下文读取限制：1–8 个锚点，半径 1–3')
    anchors = []
    # Validate the entire request before returning any source text.
    for identifier in dict.fromkeys(segment_ids):
        anchor = db.execute('''SELECT s.* FROM segments s JOIN transcripts t ON t.id=s.transcript_id
            JOIN videos v ON v.id=t.video_id WHERE s.id=? AND v.project_id=?''',
            (identifier, project)).fetchone()
        if anchor is None:
            raise ValueError('片段不存在或不属于当前项目')
        anchors.append(anchor)
    unique = {}
    for anchor in anchors:
        rows = db.execute('''SELECT s.*,t.video_id,t.version AS transcript_version FROM segments s
            JOIN transcripts t ON t.id=s.transcript_id
            WHERE s.transcript_id=? AND s.ordinal BETWEEN ? AND ? ORDER BY ordinal''',
            (anchor['transcript_id'],anchor['ordinal']-radius,anchor['ordinal']+radius)).fetchall()
        for row in rows:
            unique[row['id']] = dict(row)
    return sorted(unique.values(), key=lambda r: (r['video_id'],r['transcript_id'],r['ordinal']))
