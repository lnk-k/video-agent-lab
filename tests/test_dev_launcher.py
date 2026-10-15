import json
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SCRIPT=Path(__file__).resolve().parents[1]/'scripts/dev.py'


def test_occupied_port_does_not_start_or_stop_services(tmp_path):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0));listener.listen()
        port=listener.getsockname()[1]
        result=subprocess.run([sys.executable,str(SCRIPT),'--port',str(port),'--data-dir',str(tmp_path)],capture_output=True,text=True,timeout=5)
        assert result.returncode==1 and '已占用' in result.stderr
        assert not (tmp_path/'app.sqlite3').exists()
        assert listener.getsockname()[1]==port


def test_launch_doctor_and_shutdown_empty_project(tmp_path):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    logfile=tmp_path/'launcher.log'
    with logfile.open('w') as output:
        proc=subprocess.Popen([sys.executable,str(SCRIPT),'--port',str(port),'--data-dir',str(tmp_path)],stdout=output,stderr=output)
        try:
            deadline=time.monotonic()+20
            while '就绪' not in logfile.read_text():
                assert proc.poll() is None,logfile.read_text()
                assert time.monotonic()<deadline,logfile.read_text()
                time.sleep(.1)
            result=subprocess.run([sys.executable,str(SCRIPT),'doctor','--port',str(port),'--data-dir',str(tmp_path)],capture_output=True,text=True,timeout=5)
            state=json.loads(result.stdout)
            assert state['api_health']['status']=='ok' and state['worker_active']
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
    assert proc.returncode==0
    result=subprocess.run([sys.executable,str(SCRIPT),'doctor','--port',str(port),'--data-dir',str(tmp_path)],capture_output=True,text=True,timeout=5)
    state=json.loads(result.stdout)
    assert state['api_health'] is None and not state['worker_active']
