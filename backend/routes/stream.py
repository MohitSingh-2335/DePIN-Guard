import asyncio
import time
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

try:
    from routes.auth import verify_access_token_payload
except ImportError:
    from backend.routes.auth import verify_access_token_payload

router = APIRouter()
active_connections = []
latest_telemetry = None
last_viewer_activity = 0.0
_wakeup_loop = None
_wakeup_event = None


def mark_viewer_activity():
    global last_viewer_activity
    last_viewer_activity = time.monotonic()
    if _wakeup_loop is not None and _wakeup_event is not None and not _wakeup_loop.is_closed():
        try:
            _wakeup_loop.call_soon_threadsafe(_wakeup_event.set)
        except Exception:
            pass


def register_feeder_wakeup(loop, event):
    global _wakeup_loop, _wakeup_event
    _wakeup_loop = loop
    _wakeup_event = event


def is_viewer_active(active_window_seconds: float = 300.0) -> bool:
    if active_connections:
        return True
    if last_viewer_activity <= 0.0:
        return False
    return (time.monotonic() - last_viewer_activity) < active_window_seconds


@router.websocket("/ws/live")
async def websocket_endpoint(websocket: WebSocket):
    token = websocket.query_params.get("token", "").strip()
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()

    if not token:
        await websocket.close(code=1008)
        return

    try:
        verify_access_token_payload(token)
    except HTTPException:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    active_connections.append(websocket)
    mark_viewer_activity()

    # Send latest telemetry immediately upon connecting
    if latest_telemetry:
        try:
            await websocket.send_json(latest_telemetry)
        except Exception:
            pass

    try:
        while True:
            await asyncio.sleep(1)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        if websocket in active_connections:
            active_connections.remove(websocket)


async def broadcast_data(data: dict):
    global latest_telemetry
    latest_telemetry = data

    dead = []
    for connection in active_connections:
        try:
            await connection.send_json(data)
        except Exception:
            dead.append(connection)

    for conn in dead:
        if conn in active_connections:
            active_connections.remove(conn)
