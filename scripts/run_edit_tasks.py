"""Run the 10 end-to-end Agent edit tasks and record tool traces, tokens and outcomes.

Creates plans only. Confirmation and export stay a separate, explicit user decision.
"""
import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASKS_FILE = ROOT / 'evals' / 'edit_tasks_v1' / 'tasks.json'
RESULTS_DIR = ROOT / 'data' / 'edit_task_runs'
API = 'http://127.0.0.1:8765'


def post(path, payload):
    request = urllib.request.Request(API + path, data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or '{}')


def get(path):
    with urllib.request.urlopen(API + path, timeout=60) as response:
        return json.load(response)


def summarize(run):
    """Aggregate rounds, tool calls and provider-reported token usage from stored events."""
    rounds, tools, tokens, prompts, completions = 0, [], 0, 0, 0
    tool_sequence = []
    for event in run.get('events', []):
        usage = event.get('usage') or {}
        if usage:
            rounds += 1
            tokens += usage.get('total_tokens', 0) or 0
            prompts += usage.get('prompt_tokens', 0) or 0
            completions += usage.get('completion_tokens', 0) or 0
        output = event.get('model_output') or {}
        for call in output.get('tool_calls') or []:
            name = call.get('function', {}).get('name')
            tools.append(name)
            tool_sequence.append({'round': event.get('round'), 'tool': name,
                                  'arguments': call.get('function', {}).get('arguments')})
    return {'rounds': rounds, 'tool_calls': len(tools), 'tool_names': tools,
            'tool_sequence': tool_sequence, 'total_tokens': tokens,
            'prompt_tokens': prompts, 'completion_tokens': completions}


def run_task(task, project_id, poll_seconds=900):
    payload = {'instruction': task['instruction'],
               'target_duration_ms': task['target_duration_ms'],
               'max_duration_ms': task['max_duration_ms']}
    if task.get('base_plan_id'):
        payload['base_plan_id'] = task['base_plan_id']
        payload['base_version'] = task['base_version']
    started = time.perf_counter()
    status, body = post(f'/projects/{project_id}/agent-runs', payload)
    record = {'task_id': task['id'], 'title': task['title'], 'expectation': task['expectation'],
              'request': payload, 'submit_status': status, 'submitted_at':
              datetime.now(timezone.utc).isoformat()}
    if status != 202:
        record.update({'outcome': 'submit_rejected', 'error': body, 'seconds': time.perf_counter() - started})
        return record
    run_id = body['id']
    record['run_id'] = run_id
    deadline = time.time() + poll_seconds
    while time.time() < deadline:
        run = get(f'/agent-runs/{run_id}')
        if run['status'] in ('succeeded', 'failed', 'needs_material'):
            break
        time.sleep(3)
    else:
        record.update({'outcome': 'timeout_waiting'})
        return record
    record['seconds'] = round(time.perf_counter() - started, 2)
    record['status'] = run['status']
    record['error'] = run.get('error')
    record['model'] = run.get('model')
    record.update(summarize(run))
    result = run.get('result') or {}
    record['plan_id'] = result.get('plan_id')
    record['plan_version'] = result.get('version')
    validation = result.get('validation') or {}
    record['validation_valid'] = validation.get('valid')
    record['total_duration_ms'] = validation.get('total_duration_ms')
    record['warnings'] = [w.get('code') for w in validation.get('warnings') or []]
    record['errors'] = [e.get('code') if isinstance(e, dict) else e for e in validation.get('errors') or []]
    record['plan'] = result
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--only', nargs='*', help='仅运行指定任务编号')
    parser.add_argument('--project', default=None)
    parser.add_argument('--dry-run', action='store_true', help='只打印任务定义，不调用模型')
    args = parser.parse_args()
    tasks = json.loads(TASKS_FILE.read_text())['tasks']
    selected = [t for t in tasks if not args.only or t['id'] in args.only]
    if args.dry_run:
        for task in selected:
            base = f" base={task['base_plan_id'][:8]}@{task['base_version']}" if task.get('base_plan_id') else ''
            print(f"[{task['id']}] {task['title']}｜目标 {task['target_duration_ms']}ms / 上限 "
                  f"{task['max_duration_ms']}ms{base}\n    期望：{task['expectation']}\n    需求：{task['instruction']}")
        print(f'\n共 {len(selected)} 个任务（dry-run，未调用模型）')
        return
    project_id = args.project or get('/projects')[0]['id']
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    for task in selected:
        print(f"→ 运行 [{task['id']}] {task['title']}")
        record = run_task(task, project_id)
        path = RESULTS_DIR / f"{task['id']}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        print(f"   状态={record.get('status') or record.get('outcome')} "
              f"轮次={record.get('rounds')} 工具={record.get('tool_calls')} "
              f"tokens={record.get('total_tokens')} 耗时={record.get('seconds')}s "
              f"时长={record.get('total_duration_ms')} 方案={str(record.get('plan_id'))[:8]}"
              f"@{record.get('plan_version')}")


if __name__ == '__main__':
    main()
