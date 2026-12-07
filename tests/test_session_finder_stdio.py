"""Exercise the MCP stdio adapter with a controlled child CLI."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SERVER_DIR = Path(__file__).resolve().parents[1] / 'servers'


class HandoffStdioTests(unittest.TestCase):
    def test_handoff_forwards_flag_and_reports_child_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / 'fixture_cli.py'
            cli.write_text(
                'import sys\n'
                'assert sys.argv[1:-1] == ["show", "--host", "local", "--handoff", "--"]\n'
                'ok = sys.argv[-1] == "cl|12345678"\n'
                'print("PENDING: approval" if ok else "no session matched")\n'
                'sys.exit(0 if ok else 1)\n', encoding='utf-8')
            entry = (
                'import sys\nfrom pathlib import Path\nimport session_finder_stdio as m\n'
                'm.SF_PYTHON = Path(sys.executable)\nm.SF_SCRIPT = Path(sys.argv[1])\nm.main()\n')
            frames = [dict(jsonrpc='2.0', id=1, method='tools/list')]
            for i, tag in enumerate(('cl|12345678', 'cl|deadbeef'), 2):
                frames.append(dict(jsonrpc='2.0', id=i, method='tools/call', params=dict(
                    name='show_session', arguments=dict(session=tag, host='local', handoff=True))))
            proc = subprocess.run([sys.executable, '-c', entry, str(cli)], cwd=SERVER_DIR,
                                  input=''.join(json.dumps(f) + '\n' for f in frames),
                                  capture_output=True, text=True, encoding='utf-8', check=True, timeout=20)
        tools, ok, missing = [json.loads(s)['result'] for s in proc.stdout.splitlines()]
        show = next(t for t in tools['tools'] if t['name'] == 'show_session')
        self.assertIn('handoff', show['inputSchema']['properties'])
        self.assertFalse(ok['isError'])
        self.assertIn('PENDING: approval', ok['content'][0]['text'])
        self.assertTrue(missing['isError'])
        self.assertIn('no session matched', missing['content'][0]['text'])
