"""Debate creation endpoints: Mode 1 (token-only) and Mode 2 (managed)."""

from __future__ import annotations

import asyncio
import uuid

from flask import Blueprint, jsonify, request

from debaterhub import DebateClient, DebateConfig

from ..config import settings
from ..handler import WebSocketDebateHandler
from .. import store

bp = Blueprint("debates", __name__, url_prefix="/debates")

# Shared event loop for async SDK calls from sync Flask routes
_loop = asyncio.new_event_loop()

import threading
_thread = threading.Thread(target=_loop.run_forever, daemon=True)
_thread.start()


def _run_async(coro):
    """Run an async coroutine from a sync Flask route."""
    return asyncio.run_coroutine_threadsafe(coro, _loop).result()


def _make_client() -> DebateClient:
    return DebateClient(
        livekit_url=settings.livekit_url,
        livekit_api_key=settings.livekit_api_key,
        livekit_api_secret=settings.livekit_api_secret,
        agent_name=settings.debate_agent_name,
        warmup_url=settings.warmup_url or None,
    )


# -- Mode 1: Token-Only --

@bp.route("/token-only", methods=["POST"])
def create_token_only():
    """Create a debate and return LiveKit connection details.

    The frontend connects to LiveKit directly with the returned token.
    """
    data = request.get_json()
    if not data or not data.get("topic"):
        return jsonify({"error": "topic is required"}), 400

    topic = data["topic"]
    human_side = data.get("human_side", "aff")
    if human_side not in ("aff", "neg"):
        return jsonify({"error": "human_side must be 'aff' or 'neg'"}), 400

    client = _make_client()
    try:
        config = DebateConfig(
            topic=topic,
            human_side=human_side,
            coaching_enabled=data.get("coaching_enabled", True),
            evidence_enabled=data.get("evidence_enabled", True),
        )
        details = _run_async(client.create_session(config))
        return jsonify({
            "server_url": details.server_url,
            "room_name": details.room_name,
            "participant_token": details.participant_token,
        })
    finally:
        _run_async(client.close())


# -- Mode 2: Server-Managed --

@bp.route("/managed", methods=["POST"])
def create_managed():
    """Create a server-managed debate session.

    The SDK joins the LiveKit room on the backend. Connect via WebSocket
    at /debates/{debate_id}/ws to receive events and send actions.
    """
    data = request.get_json()
    if not data or not data.get("topic"):
        return jsonify({"error": "topic is required"}), 400

    debate_id = uuid.uuid4().hex[:12]
    client = _make_client()
    handler = WebSocketDebateHandler()

    config = DebateConfig(
        topic=data["topic"],
        human_side=data.get("human_side", "aff"),
        coaching_enabled=data.get("coaching_enabled", True),
        evidence_enabled=data.get("evidence_enabled", True),
    )
    session = _run_async(client.create_managed_session(config, handler))
    session._handler_ref = handler  # type: ignore[attr-defined]
    session._client_ref = client    # type: ignore[attr-defined]
    store.add(debate_id, session)

    return jsonify({
        "debate_id": debate_id,
        "message": f"Session created. Connect via WebSocket at /debates/{debate_id}/ws",
    })


# -- Status --

@bp.route("/<debate_id>/status", methods=["GET"])
def get_status(debate_id: str):
    """Get the current state of a managed debate session."""
    session = store.get(debate_id)
    if session is None:
        return jsonify({"error": f"Debate {debate_id} not found"}), 404

    t = session.tracker
    return jsonify({
        "debate_id": debate_id,
        "connected": session.connected,
        "current_speech": t.current_speech,
        "current_speaker": t.current_speaker,
        "phase": t.phase,
        "is_human_turn": t.is_human_turn,
        "is_cx": t.is_cx,
        "is_complete": t.is_complete,
        "completed_speeches": t.completed_speeches,
    })
