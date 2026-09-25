"""Write docs/openapi.json from the application, without starting a server.

    python tools/export_openapi.py
"""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from arbiter.config import Settings  # noqa: E402
from arbiter.main import create_app  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    app = create_app(Settings(data_dir=Path(d), database_url="", seed_on_boot=False))
    spec = app.openapi()
out = ROOT / "docs" / "openapi.json"
out.write_text(json.dumps(spec, indent=4) + "\n")
print(f"wrote {out} ({len(spec['paths'])} paths)")
