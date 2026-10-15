"""Foreground local API + worker launcher; Ctrl+C stops only its own children."""
import argparse
import fcntl
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def health(port):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                f'http://127.0.0.1:{port}/health',timeout=1) as response:
            body=json.load(response)
            return body if body.get('status')=='ok' else None
    except (OSError,ValueError,urllib.error.URLError):
        return None


def worker_active(data):
    path=data/'worker.lock'
    if not path.exists():return False
    with path.open('r') as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return True
        fcntl.flock(f,fcntl.LOCK_UN)
    return False


def shutdown(children):
    for child in children:
        if child.poll() is None:
            try:os.killpg(child.pid,signal.SIGTERM)
            except ProcessLookupError:pass
    deadline=time.monotonic()+5
    for child in children:
        try:child.wait(timeout=max(0.01,deadline-time.monotonic()))
        except subprocess.TimeoutExpired:
            try:os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            child.wait()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',nargs='?',choices=['start','doctor'],default='start')
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--data-dir',type=Path,default=Path(os.getenv('VIDEO_AGENT_DATA_DIR',str(ROOT/'data'))))
    args=parser.parse_args()
    if not 1<=args.port<=65535:parser.error('port 必须为 1–65535')
    data=args.data_dir.resolve()
    if args.command=='doctor':
        print(json.dumps({'python':sys.version.split()[0],'project':str(ROOT),'data_dir':str(data),
                          'ffmpeg':bool(shutil.which('ffmpeg')),'ffprobe':bool(shutil.which('ffprobe')),
                          'database_exists':(data/'app.sqlite3').exists(),'worker_active':worker_active(data),
                          'api_health':health(args.port),'url':f'http://127.0.0.1:{args.port}/'},ensure_ascii=False,indent=2))
        return 0
    if not all(shutil.which(cmd) for cmd in ('ffmpeg','ffprobe')):
        print('缺少 ffmpeg/ffprobe，请先安装并加入 PATH',file=sys.stderr);return 1
    if worker_active(data):
        print('该数据目录已有 Worker，请使用 doctor 检查现有服务',file=sys.stderr);return 1
    with socket.socket() as sock:
        try:sock.bind(('127.0.0.1',args.port))
        except OSError:
            print(f'端口 {args.port} 已占用，请使用 doctor 或指定其他 --port',file=sys.stderr);return 1
    children=[]
    env={**os.environ,'VIDEO_AGENT_DATA_DIR':str(data),'PYTHONUNBUFFERED':'1'}
    # Handle terminal interrupt and termination identically; children have their own sessions.
    def interrupted(signum,frame):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,interrupted)
    try:
        children.append(subprocess.Popen([sys.executable,'-m','uvicorn','video_agent.api:app',
                         '--host','127.0.0.1','--port',str(args.port)],cwd=ROOT,env=env,start_new_session=True))
        deadline=time.monotonic()+15
        while not health(args.port):
            if children[0].poll() is not None or time.monotonic()>deadline:
                raise RuntimeError('API 启动失败，查看终端日志')
            time.sleep(.15)
        children.append(subprocess.Popen([sys.executable,'-m','video_agent.worker'],cwd=ROOT,env=env,start_new_session=True))
        time.sleep(.3)
        if children[1].poll() is not None:raise RuntimeError('Worker 启动失败，查看终端日志')
        print(f'就绪：http://127.0.0.1:{args.port}/；数据：{data}；Ctrl+C 停止本次启动的服务',flush=True)
        while all(child.poll() is None for child in children):time.sleep(.25)
        raise RuntimeError('服务意外退出；已停止本次启动的其他服务，请查看日志')
    except KeyboardInterrupt:
        return 0
    except RuntimeError as exc:
        print(str(exc),file=sys.stderr);return 1
    finally:
        shutdown(children)


if __name__=='__main__':raise SystemExit(main())
