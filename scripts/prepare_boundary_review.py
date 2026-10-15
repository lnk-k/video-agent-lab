"""Prepare a masked review packet without rendering or changing any plan."""
import argparse
import hashlib
import json
import random
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, default=Path('evals/results/boundary_pair_20261014/summary.json'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    runs = json.loads(args.source.read_text())['selected_runs']
    random.Random(20261014).shuffle(runs)
    labels, key = [], []
    lines = ['# 原声边界复核表 v1', '',
             '四份方案共八段，累计约 102 秒。先按区间听原声，再听前后各 2 秒的上下文。链接播放源文件，不是渲染成片；若播放器不遵循结束时间，请按表中时间暂停。', '',
             '组别、token 和此前 AI 判词不显示。你此前已看过部分结果，所以这里只是隐藏组别，不是严格盲评。不要打开 mapping.json，直到本轮评分完成。', '',
             '## 固定评分规则', '',
             '- 起点完整性、终点完整性分别标记：通过 / 有问题 / 不确定。语音在半个词处被切、必要语法成分被遗漏，记“有问题”；独立完整句即使后面还有新句，也不自动记为截断。',
             '- 原意保留：通过 / 有问题 / 不确定。结合前后文，检查否定、条件、指代或限定语是否遗漏并改变原意；不是判断讲话内容在现实中是否正确。',
             '- 必须实际听音。无法播放、听不清或上下文不足时选“不确定”，不要根据字幕猜。ASR 错字单独记录，不直接算剪辑错误。',
             '- 每个“有问题”注明源时间和原因；不要为了凑目标时长判失败。这里不评价成片跳接或音画同步。',
             '- 每项均有起点、终点、原意三条人工判断，全部通过才计为该项通过；任一有问题为有问题，其余为不确定。方案级全部裁片通过才通过，必须同时报告不确定数量。',
             '- 评分前固定本规则；修改规则另立 v2 并统一重评，不能看完组别后择例改分。', '',
             '回复示例：`A-1 起点通过，终点有问题，原意不确定；14 秒处没说完。` 未提及项保持未评，不能默认通过。', '']
    for letter, run in zip('ABCD', runs):
        task = run['task']
        instruction = ('两段空间站素材，依次说明为什么建、如何建、有什么优势；约 40 秒，上限 45 秒。' if task == 'T01' else '周建平谈国际合作；约 12 秒，上限 15 秒。')
        lines += [f'## 方案 {letter}', '', instruction, '', '|片段|源区间（秒）|原声|上下文|', '|---|---|---|---|']
        key.append({'review_id':letter,'task':task,'variant':run['variant'],'source_sha256':hashlib.sha256(args.source.read_bytes()).hexdigest()})
        for index, clip in enumerate(run['plan']['clips'], 1):
            rid=f'{letter}-{index}'
            start,end=clip['start_ms']/1000,clip['end_ms']/1000
            url=f"http://127.0.0.1:8765/videos/{clip['video_id']}/source"
            lines.append(f'|{rid}|{start:.2f}–{end:.2f}|[播放]({url}#t={start},{end})|[前后文]({url}#t={max(0,start-2)},{end+2})|')
            labels.append({'id':rid,'video_id':clip['video_id'],'transcript_id':clip['transcript_id'],
                           'start_ms':clip['start_ms'],'end_ms':clip['end_ms'],
                           'listened':False,'start_complete':None,'end_complete':None,'meaning_preserved':None,
                           'evidence_source_ms':None,'notes':'','reviewer':None,'reviewed_at':None})
        lines.append('')
    packet={'schema':1,'rubric_version':'boundary-review-v1','status':'PENDING_HUMAN_REVIEW',
            'allowed_labels':['通过','有问题','不确定'],'items':labels}
    (args.output/'review.md').write_text('\n'.join(lines)+'\n')
    (args.output/'annotations.json').write_text(json.dumps(packet,ensure_ascii=False,indent=2))
    (args.output/'mapping.json').write_text(json.dumps(key,ensure_ascii=False,indent=2))
    print(f'{len(runs)} plans, {len(labels)} clips; all labels pending')


if __name__ == '__main__':
    main()
