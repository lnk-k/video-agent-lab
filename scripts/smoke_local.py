import argparse
import importlib.metadata
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
import httpx

parser=argparse.ArgumentParser(description='Run real local upload/preparation smoke in an empty database; no models/API calls')
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
root=Path(__file__).resolve().parents[1];out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
data=out/'empty-data';log=out/'service.log'
video=out/'synthetic.mp4'
subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=blue:s=160x90:d=1',
                '-f','lavfi','-i','sine=frequency=440:duration=1','-c:v','libx264','-c:a','aac','-shortest',str(video)],check=True)
with log.open('w') as stream:
 proc=subprocess.Popen([sys.executable,str(root/'scripts/dev.py'),'--port',str(port),'--data-dir',str(data)],stdout=stream,stderr=stream)
 try:
  with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=5) as c:
   deadline=time.monotonic()+20
   while True:
    assert proc.poll() is None,'launcher stopped'
    try:
     response=c.get('/health')
     if response.status_code==200:break
    except httpx.HTTPError:pass
    assert time.monotonic()<deadline
    time.sleep(.1)
   assert c.get('/').status_code==200
   assert c.get('/docs').status_code==200
   project=c.post('/projects',json={'name':'clean-venv-smoke'});project.raise_for_status()
   with video.open('rb') as f:r=c.post('/projects/'+project.json()['id']+'/videos',files={'file':('synthetic.mp4',f,'video/mp4')})
   r.raise_for_status();task=r.json()['task_id'];vid=r.json()['video_id']
   deadline=time.monotonic()+20
   while True:
    state=c.get('/tasks/'+task).json()
    if state['status'] in ('succeeded','failed'):break
    assert time.monotonic()<deadline
    time.sleep(.1)
   assert state['status']=='succeeded',state
   result=c.get('/videos/'+vid).json();assert result['status']=='awaiting_transcription'
   source=c.get('/videos/'+vid+'/source',headers={'Range':'bytes=0-127'});assert source.status_code==206
   checks={'health':200,'workspace':200,'docs':200,'prepare_media':'succeeded','video_status':result['status'],'source_range':206}
 finally:
  proc.send_signal(signal.SIGTERM);proc.wait(timeout=10)
assert proc.returncode==0
try:
 with httpx.Client(trust_env=False,timeout=1) as c:c.get(f'http://127.0.0.1:{port}/health')
except httpx.ConnectError:checks['temporary_service_stopped']=True
else:raise AssertionError('service still running')
summary={'python':sys.version,'platform':platform.platform(),'interpreter':sys.executable,
         'system_site_packages':('include-system-site-packages = true' in (Path(sys.prefix)/'pyvenv.cfg').read_text()) if (Path(sys.prefix)/'pyvenv.cfg').exists() else None,'checks':checks,'data_dir':str(data),
         'ffmpeg':subprocess.check_output(['ffmpeg','-version'],text=True).splitlines()[0],
         'packages':{d.metadata['Name']:d.version for d in importlib.metadata.distributions()},
         'limits':'same computer/new venv and empty database; existing pip wheel cache and system FFmpeg; no ASR weights or paid API'}
(out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2));print(json.dumps(checks,ensure_ascii=False))
