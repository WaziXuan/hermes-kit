import importlib.util
import json
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / 'providers' / 'codebuddy' / 'connection.py'

class Owner:
    label = 'CodeBuddy'
    _acp_cwd = 'workspace'
    def __init__(self, mode='normal'):
        self.mode, self.released, self.messages = mode, 0, []
    def _spawn(self):
        code = r'''import json,sys,time
mode=sys.argv[1]
if mode=='blocked_stdin': time.sleep(10)
for line in sys.stdin:
 m=json.loads(line); method=m['method']
 if method=='hang': time.sleep(10); continue
 if method=='exit': sys.stderr.write('crashed\n'); sys.stderr.flush(); sys.exit(3)
 if method=='notify':
  print(json.dumps({'method':'session/update','params':{'text':'hello'}}),flush=True)
 if method=='error': result={'error':{'message':'bad','code':-1}}
 elif method=='session/new': result={'result': {} if mode=='bad_session' else {'sessionId':'s1'}}
 else: result={'result':{'method':method,'id':m['id'],'params':m['params']}}
 print(json.dumps(dict(jsonrpc='2.0',id=m['id'],**result)),flush=True)
'''
        return subprocess.Popen([sys.executable, '-u', '-c', code, self.mode], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    def _release_process(self, proc):
        self.released += 1
        proc.terminate()
        try: proc.wait(timeout=2)
        except subprocess.TimeoutExpired: proc.kill(); proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe: pipe.close()
    def _request_error(self, method, err): return f'{method}: {err["message"]}'
    def early_exit_error(self, text): return None
    def _handle_server_message(self, msg, **kwargs):
        if 'method' not in msg: return False
        self.messages.append(kwargs)
        if kwargs['text_parts'] is not None: kwargs['text_parts'].append(msg['params']['text'])
        return True

def connection(owner):
    agent = types.ModuleType('agent')
    acp = types.ModuleType('agent.acp_client')
    acp._INITIALIZE_PARAMS = {'protocolVersion': 1}
    agent.acp_client = acp
    with patch.dict(sys.modules, {'agent': agent, 'agent.acp_client': acp}):
        spec = importlib.util.spec_from_file_location('test_connection_impl', PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module.CodeBuddyConnection(owner)

class ConnectionTests(unittest.TestCase):
    def test_initialize_reuses_process_and_delivers_notification(self):
        owner = Owner(); conn = connection(owner)
        self.addCleanup(conn.close)
        self.assertEqual(conn.initialize(time.monotonic()+3)['sessionId'], 's1')
        parts=[]
        response=conn.request('notify', {}, deadline=time.monotonic()+3, text_parts=parts)
        self.assertEqual(parts, ['hello'])
        self.assertEqual(response['id'], 3)
        self.assertFalse(owner.messages[0]['allow_file_requests'])
        self.assertEqual(owner.messages[0]['cwd'], 'workspace')
        self.assertTrue(conn.alive)
        conn.close(); conn.close()
        self.assertFalse(conn.alive); self.assertEqual(owner.released, 1)
    def test_invalid_session_and_rpc_error(self):
        owner=Owner('bad_session'); conn=connection(owner); self.addCleanup(conn.close)
        with self.assertRaisesRegex(RuntimeError, 'sessionId'): conn.initialize(time.monotonic()+3)
        with self.assertRaisesRegex(RuntimeError, 'error: bad'): conn.request('error', {}, deadline=time.monotonic()+3)
    def test_timeout_and_early_exit(self):
        owner=Owner(); conn=connection(owner); self.addCleanup(conn.close)
        with self.assertRaises(TimeoutError): conn.request('hang', {}, deadline=time.monotonic()+0.2)
        conn.close()
        owner=Owner(); conn=connection(owner); self.addCleanup(conn.close)
        with self.assertRaisesRegex(RuntimeError, 'crashed'): conn.request('exit', {}, deadline=time.monotonic()+3)
    def test_close_interrupts_wait(self):
        conn=connection(Owner()); errors=[]
        def run():
            try: conn.request('hang', {}, deadline=time.monotonic()+10)
            except Exception as exc: errors.append(exc)
        thread=threading.Thread(target=run); thread.start(); time.sleep(.2); conn.close(); thread.join(3)
        self.assertFalse(thread.is_alive()); self.assertTrue(errors)

    def test_deadline_also_interrupts_a_blocked_write(self):
        conn = connection(Owner('blocked_stdin'))
        self.addCleanup(conn.close)
        errors = []

        def send_large_prompt():
            try:
                conn.request('session/prompt', {'text': 'x' * (2 * 1024 * 1024)},
                             deadline=time.monotonic() + 0.3)
            except (OSError, RuntimeError) as exc:
                errors.append(exc)

        sender = threading.Thread(target=send_large_prompt, daemon=True)
        sender.start()
        sender.join(timeout=2)
        self.assertFalse(sender.is_alive(), 'an unread stdin pipe must respect the request deadline')
        self.assertIsInstance(errors[0], TimeoutError)
        self.assertFalse(conn.alive)

if __name__ == '__main__': unittest.main()
