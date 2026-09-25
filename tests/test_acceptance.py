"""Run the official Dogfood checker (tools/acceptance/run.py) against a live server."""

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def serve(app):
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return server, t, port


def config_for(port, tmp_path):
    cfg = (ROOT / ".dogfood.toml").read_text().replace("http://localhost:8080", f"http://127.0.0.1:{port}")
    (tmp_path / ".dogfood.toml").write_text(cfg)
    return tmp_path / ".dogfood.toml"


def test_official_checker_passes_t1_t2(app, tmp_path):
    server, t, port = serve(app)
    cfg = config_for(port, tmp_path)
    out = subprocess.run([sys.executable, str(ROOT / "tools/acceptance/run.py"), str(cfg),
                          "--fixtures", str(ROOT / "data/fixtures.json")], capture_output=True, text=True, timeout=60)
    server.should_exit = True
    t.join(5)
    assert out.stdout.count("PASS") == 7, out.stdout
    assert "verified T1 T2" in out.stdout


def test_extended_t3_t4_probes_pass(app, tmp_path):
    app.state.limiter.enabled = True  # the brute force probe needs the real limiter
    server, t, port = serve(app)
    cfg = config_for(port, tmp_path)
    out = subprocess.run([sys.executable, str(ROOT / "tools/extended_checks.py"), str(cfg)],
                         capture_output=True, text=True, timeout=60)
    server.should_exit = True
    t.join(5)
    assert out.returncode == 0 and "FAIL" not in out.stdout, out.stdout + out.stderr
    assert "T3: 9/9 passed" in out.stdout and "T4: 9/9 passed" in out.stdout


def test_committed_openapi_matches_the_app(app):
    import json

    committed = json.loads((ROOT / "docs" / "openapi.json").read_text())
    assert sorted(committed["paths"]) == sorted(app.openapi()["paths"]), "run: python tools/export_openapi.py"
