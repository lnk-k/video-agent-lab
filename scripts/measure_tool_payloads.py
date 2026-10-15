"""Replay saved events for payload size, not model tokens or quality."""
import argparse
import json
from pathlib import Path
from video_agent.tool_payloads import model_payload


def measure(path):
    run = json.loads(path.read_text())
    events = run['events']
    before = after = repeated_before = repeated_after = 0
    by_tool = {}
    for index, event in enumerate(events):
        if 'tool' not in event:
            continue
        # A terminal result is never sent back. Later model rounds indicate sends.
        sends = sum('round' in e for e in events[index+1:])
        if not sends:
            continue
        old = json.dumps(event['result'], ensure_ascii=False).encode()
        new = json.dumps(model_payload(event['tool'], event['result']),
                         ensure_ascii=False, separators=(',', ':')).encode()
        before += len(old); after += len(new)
        repeated_before += len(old)*sends; repeated_after += len(new)*sends
        bucket = by_tool.setdefault(event['tool'], {'before_bytes': 0, 'after_bytes': 0})
        bucket['before_bytes'] += len(old); bucket['after_bytes'] += len(new)
    return {'source':str(path.resolve()), 'before_bytes':before,'after_bytes':after,
            'repeated_before_bytes':repeated_before,'repeated_after_bytes':repeated_after,
            'repeated_reduction_percent':round(100*(1-repeated_after/repeated_before),2) if repeated_before else 0,
            'by_tool':by_tool}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('records', nargs='+', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = {'metric':'UTF-8 bytes of tool-result content only, not tokenizer/API cost',
              'assumption':'Fixed historical tool calls and number of rounds; hypothetical replay, no new model run',
              'runs':[measure(p) for p in args.records]}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('x') as f:
        json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
