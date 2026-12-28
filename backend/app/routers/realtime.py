"""
Real-Time Event Stream Router for AQS.
Streams live database mutation notifications to connected clients via SSE.
"""

import re
from typing import Optional
from fastapi import APIRouter, Depends, Query, Header, HTTPException, status
from fastapi.responses import StreamingResponse, JSONResponse
from app.core.config import settings
from app.core.realtime import realtime_broadcaster
from app.core.dependencies import (
    get_current_user_context,
    require_admin_only,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/realtime", tags=["Realtime"])


@router.get("/stream")
async def realtime_event_stream(
    token: Optional[str] = Query(default=None),
    authorization: Optional[str] = Header(default=None),
):
    """
    Subscribes to live Server-Sent Events (SSE).
    Strictly requires a valid Bearer token in 'Authorization' header or '?token=' query parameter.
    Rejects missing, malformed, or non-Bearer credentials with 401.
    """
    auth_header = authorization.strip() if authorization else None
    if not auth_header and token and token.strip():
        auth_header = f"Bearer {token.strip()}"

    if not auth_header or not re.match(r"^Bearer\s+\S+", auth_header, re.IGNORECASE):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Expected 'Authorization: Bearer <token>' or '?token=<token>'.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_ctx: AuthContext = await get_current_user_context(authorization=auth_header)
    if not auth_ctx.is_authenticated:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to connect to real-time event stream.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if settings.is_serverless:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "mode": "polling",
                "poll_interval_ms": 30000,
                "message": "SSE streaming is disabled in serverless mode; using bounded polling fallback.",
            },
            headers={"Cache-Control": "no-store"},
        )

    return StreamingResponse(
        realtime_broadcaster.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/broadcast-test")
async def broadcast_test_event(
    event_type: str = Query(default="TEST_EVENT", min_length=2, max_length=64, pattern=r"^[A-Z0-9_]+$"),
    entity_id: str = Query(default="test_01", min_length=1, max_length=128),
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Fires a test event to all active real-time subscribers. Restricted to institutional administrators."""
    realtime_broadcaster.broadcast(event_type, entity_id, {"triggered_by": auth_ctx.email})
    return {"status": "broadcast_sent", "event": event_type, "entity_id": entity_id}
