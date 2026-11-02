import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_importing_the_app_opens_no_database_connection():
    code = (
        "import app.core.record_db as r, app.core.stage_db as s, app.core.visit_db as v\n"
        "calls = []\n"
        "def no(self): calls.append(type(self).__name__); raise RuntimeError('no db at import')\n"
        "r.RecordDatabase._connect = no; s.StageDatabase._connect = no; v.VisitDatabase._connect = no\n"
        "import app.main\n"
        "print('CALLS', len(calls), calls)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         env={**os.environ, "CONFIG_FROM_ENV": "true"},
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "CALLS 0 []" in out.stdout.splitlines(), out.stdout + out.stderr


def test_the_prompt_is_still_importable():
    from app.core.image_fields import PROMPT, RESPONSE_SCHEMA
    assert "data entry" in PROMPT and RESPONSE_SCHEMA["type"]
