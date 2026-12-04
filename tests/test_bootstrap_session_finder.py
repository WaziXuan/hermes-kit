import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap.ps1"
POWERSHELL = shutil.which("powershell.exe")

RUN_BOOTSTRAP = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Set-Variable HOME $env:USERPROFILE -Force
function hermes {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'config' -and $args[1] -eq 'path') { return $env:KIT_TEST_CONFIG }
    if ($args[0] -eq 'config' -and $args[1] -eq 'set') {
        $line = ConvertTo-Json -InputObject @($args) -Compress
        [IO.File]::AppendAllText($env:KIT_TEST_LOG, "$line`n", [Text.UTF8Encoding]::new($false))
    }
    if ($args[0] -eq 'mcp' -and $args[1] -eq 'test') { 'Connected' }
}
function Get-Command { param([string]$Name) }
function Get-ScheduledTask { param([string]$TaskName) }
function New-Item {
    param([string]$Path, [string]$ItemType, [string]$Target, [switch]$Force)
    if ($ItemType -ne 'Junction') {
        Microsoft.PowerShell.Management\New-Item -Path $Path -ItemType $ItemType -Force:$Force
    }
}
& $env:KIT_TEST_BOOTSTRAP
"""


@unittest.skipUnless(POWERSHELL, "requires Windows PowerShell")
class BootstrapSessionFinderTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(prefix="hermes friend's install "))
        self.root = Path(root)
        self.home = self.root / "user"
        self.hermes = self.root / "hermes"
        self.plugin = self.hermes / "plugins" / "hermes-kit"
        self.plugin.mkdir(parents=True)
        (self.plugin / "plugin.yaml").write_text("name: hermes-kit\n", encoding="utf-8")
        self.config = self.hermes / "config.yaml"
        self.config.write_text("{}\n", encoding="utf-8")
        self.log = self.root / "calls.jsonl"
        self.driver = self.root / "run.ps1"
        self.driver.write_text(RUN_BOOTSTRAP, encoding="utf-8")

    def install_finder(self, location, complete=True):
        skill = self.home / location / "skills" / "session-finder"
        interpreter = skill / ".venv" / "Scripts" / "python.exe"
        interpreter.parent.mkdir(parents=True)
        interpreter.touch()
        if complete:
            (skill / "scripts").mkdir()
            (skill / "scripts" / "find_session.py").touch()
        return skill, interpreter

    def settings(self, override=""):
        env = {**os.environ, "USERPROFILE": str(self.home), "SF_DIR": str(override),
               "LOCALAPPDATA": str(self.home / "AppData" / "Local"),
               "KIT_TEST_CONFIG": str(self.config), "KIT_TEST_LOG": str(self.log),
               "KIT_TEST_BOOTSTRAP": str(BOOTSTRAP)}
        proc = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(self.driver)], env=env, capture_output=True, timeout=25)
        self.assertEqual(proc.returncode, 0, proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace"))
        return {args[2]: args[3] for line in self.log.read_text(encoding="utf-8").splitlines()
                if (args := json.loads(line))[2].startswith("mcp_servers.session-finder.")}

    def assert_installed(self, settings, skill, interpreter):
        prefix = "mcp_servers.session-finder."
        self.assertEqual(Path(settings[prefix + "command"]), interpreter)
        self.assertEqual(Path(settings[prefix + "env.SF_DIR"]), skill)
        server = str(self.plugin / "servers" / "session_finder_stdio.py").replace("'", "''")
        self.assertEqual(settings[prefix + "args"], f"['{server}']")

    def test_discovers_a_complete_hermes_only_install(self):
        skill, interpreter = self.install_finder(".hermes")
        self.assert_installed(self.settings(), skill, interpreter)

    def test_falls_through_an_incomplete_install_to_codex(self):
        self.install_finder(".workbuddy", complete=False)
        skill, interpreter = self.install_finder(".codex")
        self.assert_installed(self.settings(), skill, interpreter)

    def test_respects_override_and_serializes_apostrophes_in_the_path(self):
        self.install_finder(".hermes")
        skill, interpreter = self.install_finder("custom skill")
        self.assert_installed(self.settings(skill), skill, interpreter)

    def test_no_complete_install_leaves_mcp_alone(self):
        self.install_finder(".hermes", complete=False)
        self.assertEqual(self.settings(), {})
