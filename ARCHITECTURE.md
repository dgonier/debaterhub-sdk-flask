# debate-flask-package-test — Architecture & Network Diagrams

Reference Flask application demonstrating how to integrate `debaterhub-sdk` into a Python backend. Supports two modes: **token-only** (Mode 1) and **server-managed** (Mode 2).

---

## High-Level System Overview

```mermaid
graph TB
    subgraph Browser
        UI[index.html<br/>Test Page]
    end

    subgraph Flask Backend
        APP[Flask App<br/>main.py]
        ROUTES[REST Routes<br/>debates.py]
        WS_ROUTE[WebSocket Route<br/>ws.py]
        HANDLER[WebSocketDebateHandler<br/>handler.py]
        STORE[Session Store<br/>store.py]
        LOOP[Background asyncio<br/>Event Loop Thread]
    end

    subgraph debaterhub-sdk
        CLIENT[DebateClient]
        SESSION[ManagedDebateSession]
        DATA[DataOnlyParticipant]
        EVENTS[Event Parser]
    end

    subgraph LiveKit Cloud
        ROOM[LiveKit Room]
        LK_API[LiveKit Server API]
    end

    subgraph Modal Cloud
        AGENT[human-debate-agent<br/>AI Debater]
    end

    UI -- HTTP POST --> ROUTES
    UI -- WebSocket --> WS_ROUTE
    ROUTES --> CLIENT
    ROUTES --> STORE
    WS_ROUTE --> SESSION
    WS_ROUTE --> HANDLER
    CLIENT --> LK_API
    LK_API -- create room --> ROOM
    LK_API -- dispatch agent --> AGENT
    AGENT -- joins room --> ROOM
    DATA -- joins room --> ROOM
    SESSION --> DATA
    ROOM -- data channel --> DATA
    DATA --> EVENTS
    EVENTS --> HANDLER
    HANDLER -- queue --> WS_ROUTE
    WS_ROUTE -- JSON events --> UI
```

---

## Mode 1: Token-Only Flow

The backend creates the room and returns connection details. The **frontend** connects to LiveKit directly.

```mermaid
sequenceDiagram
    participant Browser
    participant Flask
    participant SDK as debaterhub-sdk
    participant LK as LiveKit API
    participant Room as LiveKit Room
    participant Agent as AI Agent (Modal)

    Browser->>Flask: POST /debates/token-only<br/>{topic, human_side}
    Flask->>SDK: DebateClient.create_session(config)

    SDK->>LK: create_room("debate-xxxx")
    LK-->>SDK: room created

    SDK->>LK: dispatch_agent("human-debate-agent", metadata)
    LK-->>SDK: dispatch acknowledged
    LK->>Agent: launch agent into room

    SDK->>SDK: create_participant_token(JWT)
    SDK-->>Flask: ConnectionDetails{server_url, room_name, token}

    Flask-->>Browser: {server_url, room_name, participant_token}

    Note over Browser,Room: Frontend connects directly to LiveKit
    Browser->>Room: connect(url, token)
    Agent->>Room: joins room
    Browser<-->Room: data channel (topic: "debate")
    Room<-->Agent: data channel (topic: "debate")
```

**Use case**: When you have a LiveKit-capable frontend (e.g., React with `@livekit/components-react`).

---

## Mode 2: Server-Managed Flow

The SDK joins the room **on the backend** as a data-only participant. Events are forwarded to the browser via WebSocket.

```mermaid
sequenceDiagram
    participant Browser
    participant Flask
    participant WS as WebSocket<br/>(flask-sock)
    participant Handler as WebSocketDebateHandler
    participant Session as ManagedDebateSession
    participant Data as DataOnlyParticipant
    participant Room as LiveKit Room
    participant Agent as AI Agent (Modal)

    Browser->>Flask: POST /debates/managed<br/>{topic, human_side}
    Flask->>Flask: DebateClient.create_managed_session()

    Note over Flask,Room: SDK creates room + dispatches agent
    Flask->>Room: create room
    Flask->>Agent: dispatch agent
    Agent->>Room: joins room

    Note over Flask,Room: SDK joins as data-only participant
    Flask->>Data: connect(url, sdk-token)
    Data->>Room: joins room (no audio/video)

    Flask-->>Browser: {debate_id, ws_url}

    Browser->>WS: connect /debates/{id}/ws
    WS->>Handler: handler.attach()
    Note over WS,Handler: Buffered events flushed to queue

    loop Debate Events (async → sync bridge)
        Agent->>Room: publish_data(JSON, topic="debate")
        Room->>Data: data_received callback
        Data->>Session: raw bytes → parse event
        Session->>Handler: on_turn_signal(), on_speech_text(), etc.
        Handler->>Handler: queue.put(event_dict)
        WS->>Handler: handler.get_event() (polling)
        WS->>Browser: ws.send(JSON)
    end

    loop Human Actions (sync → async bridge)
        Browser->>WS: {action: "submit_speech", ...}
        WS->>Session: _run_async(session.submit_speech())
        Session->>Data: send(JSON, topic="debate")
        Data->>Room: publish_data()
        Room->>Agent: data_received
    end
```

**Use case**: When your frontend is a simple webpage (no LiveKit SDK needed), or when you want the backend to observe/log all events.

---

## Threading & Async Bridge

Flask is synchronous. The debaterhub-sdk is async. The app bridges these two worlds:

```mermaid
graph LR
    subgraph "Main Thread (Flask/WSGI)"
        REQ[HTTP Request] --> ROUTE[Route Handler]
        ROUTE --> RUN_ASYNC["_run_async(coro)"]
    end

    subgraph "Asyncio Thread (daemon)"
        LOOP["asyncio.Event Loop<br/>(runs forever)"]
        SDK_OPS["SDK async operations<br/>create_session, submit_speech, etc."]
    end

    subgraph "WS Send Thread (daemon, per connection)"
        SEND["send_loop()<br/>polls queue every 0.5s"]
    end

    subgraph "WS Receive (flask-sock thread)"
        RECV["ws.receive()<br/>blocking wait"]
        RECV --> RUN_ASYNC2["_run_async(coro)"]
    end

    RUN_ASYNC -- "run_coroutine_threadsafe()" --> LOOP
    LOOP --> SDK_OPS
    RUN_ASYNC2 -- "run_coroutine_threadsafe()" --> LOOP

    SDK_OPS -- "handler callback (async)" --> QUEUE["thread-safe<br/>queue.Queue"]
    QUEUE --> SEND
    SEND -- "ws.send()" --> WS_CLIENT[Browser WS]
```

### Thread inventory per debate session:

| Thread | Lifecycle | Purpose |
|--------|-----------|---------|
| **Main (WSGI)** | App lifetime | Handles HTTP requests |
| **Asyncio loop** | App lifetime (daemon) | Runs all SDK async operations |
| **WS send loop** | Per WS connection (daemon) | Drains event queue → WebSocket |
| **flask-sock** | Per WS connection | Receives client messages (blocking) |

---

## Event Flow Detail

All communication between the AI agent and the SDK happens over LiveKit **data channels** (topic: `"debate"`). Messages are JSON-encoded.

```mermaid
graph TD
    subgraph "Agent → Client Events"
        E1[debate_initializing] --> E2[debate_ready]
        E2 --> E3[turn_signal<br/>speaker=human, status=active]
        E3 --> E4["(human submits speech)"]
        E4 --> E5[flow_update]
        E4 --> E6[speech_scored]
        E4 --> E7[coaching_hint]
        E5 --> E8[turn_signal<br/>speaker=ai, status=active]
        E8 --> E9[speech_progress<br/>stage=flow→skeleton→audio]
        E9 --> E10[speech_text<br/>AI's completed speech]
        E10 --> E3
    end

    subgraph "End of Debate"
        E10 --> E11[judging_started]
        E11 --> E12[judge_result<br/>winner, scores, decision]
    end

    subgraph "Optional Events"
        E13[belief_tree<br/>pre-debate research]
        E14[evidence_result<br/>on-demand card search]
        E15[cx_question / cx_answer<br/>cross-examination exchanges]
        E16[error<br/>recoverable or fatal]
    end
```

### IPDA Speech Order

The debate follows the **International Public Debate Association** format:

```
AC → AC-CX → NC → NC-CX → 1AR → NR → 2AR → Judging
```

| Speech | Speaker | CX? | Time Limit |
|--------|---------|-----|------------|
| AC (Affirmative Constructive) | AFF | No | 5 min |
| AC-CX (Cross-Examination) | NEG asks, AFF answers | Yes | 3 min |
| NC (Negative Constructive) | NEG | No | 5 min |
| NC-CX (Cross-Examination) | AFF asks, NEG answers | Yes | 3 min |
| 1AR (First Affirmative Rebuttal) | AFF | No | 3 min |
| NR (Negative Rebuttal) | NEG | No | 5 min |
| 2AR (Second Affirmative Rebuttal) | AFF | No | 3 min |

---

## WebSocket Message Protocol

### Server → Client (events)

Every message has a `type` field:

```json
{"type": "debate_ready", "topic": "...", "human_side": "aff", "speech_order": [...]}
{"type": "turn_signal", "speech_type": "AC", "speaker": "human", "status": "active"}
{"type": "speech_text", "speech_type": "NC", "text": "...", "word_count": 518}
{"type": "speech_progress", "speech_type": "NC", "stage": "skeleton"}
{"type": "flow_update", "speech_type": "AC", "flow": {...}}
{"type": "coaching_hint", "for_speech": "1AR", "hints": [...]}
{"type": "speech_scored", "speech_type": "AC", "score": 7.5, "dimensions": [...]}
{"type": "cx_question", "question": "...", "turn_number": 1}
{"type": "cx_answer", "answer": "...", "question_ref": "..."}
{"type": "evidence_result", "query": "...", "cards": [...], "total_results": 5}
{"type": "judging_started", "message": "...", "estimated_seconds": 60}
{"type": "judge_result", "winner": "aff", "aff_score": 85, "neg_score": 78}
{"type": "belief_tree", "tree": {...}}
{"type": "error", "message": "...", "code": "...", "recoverable": true}
{"type": "disconnect", "reason": "..."}
```

### Client → Server (actions)

Every message has an `action` field:

```json
{"action": "submit_speech", "speech_type": "AC", "transcript": "..."}
{"action": "cx_question", "question": "..."}
{"action": "cx_answer", "answer": "..."}
{"action": "end_cx", "speech_type": "AC-CX"}
{"action": "skip_cx", "speech_type": "AC-CX"}
{"action": "end_prep_time"}
{"action": "request_coaching", "for_speech": "1AR"}
{"action": "request_evidence", "query": "UBI poverty reduction", "limit": 5}
```

---

## Project Structure

```
debate-flask-package-test/
├── app/
│   ├── __init__.py
│   ├── main.py              # Flask app factory, blueprints, static routes
│   ├── config.py             # Settings from env vars (LiveKit creds, agent name)
│   ├── handler.py            # WebSocketDebateHandler — async→sync event bridge
│   ├── store.py              # In-memory dict: debate_id → ManagedDebateSession
│   └── routes/
│       ├── __init__.py
│       ├── debates.py        # POST /debates/token-only, POST /debates/managed
│       └── ws.py             # WS /debates/{id}/ws — event stream + action dispatch
├── static/
│   └── index.html            # Test UI (vanilla JS, no build step)
├── pyproject.toml
├── .env.example
└── ARCHITECTURE.md           # ← you are here
```

---

## Key Design Decisions

1. **Thread-safe queue bridge**: The SDK delivers events via async callbacks (on the asyncio thread). The WebSocket runs on a flask-sock thread. A `queue.Queue` bridges them safely.

2. **Event buffering**: If the SDK fires events before the browser connects the WebSocket, they're buffered in a list and flushed when `handler.attach()` is called. No events are lost.

3. **Single shared event loop**: All async SDK operations share one `asyncio.EventLoop` running on a daemon thread. `_run_async()` uses `run_coroutine_threadsafe()` to submit work from sync Flask routes.

4. **Data-only participant**: In Mode 2, the SDK joins LiveKit with no audio/video — only data channel access. This keeps resource usage minimal on the backend.

5. **Stateless REST + Stateful WS**: Session creation is a REST call. Ongoing interaction is WebSocket. The session store maps `debate_id` → `ManagedDebateSession` so the WS route can find the right session.
