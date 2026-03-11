"""Flask app demonstrating debaterhub-sdk Mode 1 and Mode 2."""

import atexit
import asyncio
from pathlib import Path

from flask import Flask, send_from_directory
from flask_cors import CORS

from . import store
from .routes.debates import bp as debates_bp, _loop, _run_async
from .routes.ws import bp as ws_bp, init_sock

app = Flask(__name__)
CORS(app)

# Register blueprints
app.register_blueprint(debates_bp)
app.register_blueprint(ws_bp)

# Initialize flask-sock
init_sock(app)

# Static files
static_dir = Path(__file__).parent.parent / "static"


@app.route("/")
def index():
    return send_from_directory(str(static_dir), "index.html")


@app.route("/static/<path:filename>")
def serve_static(filename):
    return send_from_directory(str(static_dir), filename)


# Cleanup on shutdown
def _cleanup():
    for debate_id in store.all_ids():
        session = store.get(debate_id)
        if session and session.connected:
            try:
                _run_async(session.disconnect())
            except Exception:
                pass
        client = getattr(session, "_client_ref", None)
        if client:
            try:
                _run_async(client.close())
            except Exception:
                pass
    _loop.call_soon_threadsafe(_loop.stop)


atexit.register(_cleanup)
