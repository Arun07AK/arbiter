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


def test_official_checker_passes_t1_t2(app, tmp_path):
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    cfg = (ROOT / ".dogfood.toml").read_text().replace("http://localhost:8080", f"http://127.0.0.1:{port}")
    (tmp_path / ".dogfood.toml").write_text(cfg)
    out = subprocess.run([sys.executable, str(ROOT / "tools/acceptance/run.py"), str(tmp_path / ".dogfood.toml"),
                          "--fixtures", str(ROOT / "data/fixtures.json")], capture_output=True, text=True, timeout=60)
    server.should_exit = True
    t.join(5)
    assert out.stdout.count("PASS") == 7, out.stdout
    assert "verified T1 T2" in out.stdout
