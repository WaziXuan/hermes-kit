"""Refresh the CodeBuddy per-model effort table: probe `codebuddy --acp`, update the cache, print JSON.

Output: {"models": {"<id>": {"reasoning_efforts": [...]}}, "desktop": {...}} — bootstrap.ps1 writes
`models` to config.yaml providers.codebuddy.models (hermes-webui / Hermex read it) and `desktop`
(normalized id/name -> efforts) into the desktop effort-filter plugin. Stdlib only.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cb_util  # noqa: E402

table = cb_util.efforts_table(cb_util.probe_session())
if not table:
    sys.exit("codebuddy returned no models (signed in? run `codebuddy` once)")
cb_util.save_table(table)
desktop = {}
for mid, v in table.items():
    if v["efforts"]:
        for label in (mid, v["name"]):
            desktop[cb_util.norm_key(label)] = v["efforts"]
print(json.dumps({"models": {m: {"reasoning_efforts": v["efforts"]} for m, v in table.items() if v["efforts"]},
                  "desktop": desktop}, ensure_ascii=False))
