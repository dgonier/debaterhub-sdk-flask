"""WebSocket endpoint for Mode 2 event streaming and action dispatch.

Uses flask-sock which provides a synchronous WebSocket API via
simple-websocket. The SDK's async methods are called via the shared
event loop from the debates blueprint.
"""

from __future__ import annotations

import json
import logging

from flask import Blueprint
from flask_sock import Sock

from .. import store

logger = logging.getLogger(__name__)
bp = Blueprint("ws", __name__)
sock = Sock()


def init_sock(app):
    """Initialize flask-sock with the Flask app."""
    sock.init_app(app)


@sock.route("/debates/<debate_id>/ws")
def debate_websocket(ws, debate_id: str):
    """Stream debate events to the client and accept actions.

    **Receiving events:** The server pushes JSON event objects as they arrive
    from the debate agent. Each has a ``type`` field.

    **Sending actions:** The client sends JSON with an ``action`` field:

    - ``{"action": "submit_speech", "speech_type": "AC", "transcript": "..."}``
    - ``{"action": "cx_question", "question": "...", "turn_number": 1}``
    - ``{"action": "cx_answer", "answer": "...", "question_ref": "..."}``
    - ``{"action": "end_cx", "speech_type": "AC-CX"}``
    - ``{"action": "skip_cx", "speech_type": "AC-CX"}``
    - ``{"action": "end_prep_time"}``
    - ``{"action": "request_coaching", "for_speech": "1AR"}``
    - ``{"action": "request_evidence", "query": "...", "limit": 5}``
    """
    from .debates import _run_async

    session = store.get(debate_id)
    if session is None:
        ws.close(reason=f"Debate {debate_id} not found")
        return

    handler = session._handler_ref  # type: ignore[attr-defined]
    handler.attach()
    logger.info("WebSocket attached for debate %s", debate_id)

    import threading

    # Send loop: drain handler queue and push to WebSocket
    stop_event = threading.Event()

    def send_loop():
        while not stop_event.is_set():
            event = handler.get_event(timeout=0.5)
            if event is not None:
                try:
                    ws.send(json.dumps(event))
                except Exception:
                    logger.warning("Failed to send event to WebSocket")
                    break

    sender = threading.Thread(target=send_loop, daemon=True)
    sender.start()

    try:
        while True:
            raw = ws.receive(timeout=None)
            if raw is None:
                break

            data = json.loads(raw)
            action = data.get("action", "")

            if action == "submit_speech":
                _run_async(session.submit_speech(
                    speech_type=data["speech_type"],
                    transcript=data["transcript"],
                    duration_seconds=data.get("duration_seconds", 0.0),
                    word_count=data.get("word_count"),
                ))
            elif action == "cx_question":
                _run_async(session.submit_cx_question(
                    question=data["question"],
                    turn_number=data.get("turn_number", 0),
                ))
            elif action == "cx_answer":
                _run_async(session.submit_cx_answer(
                    answer=data["answer"],
                    question_ref=data.get("question_ref"),
                ))
            elif action == "end_cx":
                _run_async(session.end_cx(data["speech_type"]))
            elif action == "skip_cx":
                _run_async(session.skip_cx(data["speech_type"]))
            elif action == "end_prep_time":
                _run_async(session.end_prep_time())
            elif action == "request_coaching":
                _run_async(session.request_coaching(data["for_speech"]))
            elif action == "request_evidence":
                _run_async(session.request_evidence(
                    query=data["query"],
                    limit=data.get("limit", 5),
                ))
            else:
                ws.send(json.dumps({"type": "error", "message": f"Unknown action: {action}"}))

    except Exception:
        logger.info("WebSocket disconnected for debate %s", debate_id)
    finally:
        stop_event.set()
        sender.join(timeout=2)
        handler.detach()
