"""`python -m arbiter` starts the server (what the container runs)."""

import os

import uvicorn

from .main import create_app

if __name__ == "__main__":
    app = create_app()
    uvicorn.run(app, host=os.environ.get("ARBITER_HOST", "0.0.0.0"), port=int(os.environ.get("ARBITER_PORT", "8080")),
                proxy_headers=True, log_level=os.environ.get("ARBITER_LOG_LEVEL", "info"))
