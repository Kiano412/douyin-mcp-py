"""Douyin MCP server (clean-room prototype).

Transports:
  - stdio (default): for local MCP clients.
  - Streamable HTTP (--http): binds 127.0.0.1 only and requires a Bearer
    token from the DOUYIN_MCP_TOKEN environment variable; refuses to
    start without one.
"""
from __future__ import annotations

import argparse
import hmac
import logging
import sys
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP

from .config import CONFIG
from .browser import BROWSER
from .tools import audio_capture, collect, comments, insights, login, manage, peer, publish, replies, transcript

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,  # stdout is the stdio transport; keep it clean
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

@asynccontextmanager
async def _lifespan(_server):
    try:
        yield {}
    finally:
        await BROWSER.close()


MANUAL_INSTRUCTIONS = (
    "Confirmation mode is manual. Before any confirm call, show the complete pending "
    "operation to the user, including content, visibility, cover, topics, and other "
    "relevant settings or the target comment and reply. Wait for explicit confirmation "
    "of this operation. If the user has not confirmed, do not call the confirm tool "
    "or submit its token. This also applies to delete_cookies. "
)
AUTO_INSTRUCTIONS = (
    "Confirmation mode is auto. The deployer has authorized the Agent to operate "
    "autonomously within its assigned scope. After prepare validates the exact "
    "payload, the Agent may use the issued token to confirm without waiting for "
    "manual approval. Before publishing or replying, review your persona file and "
    "check the content and target against the account's operating boundaries. "
)


def build_instructions(mode: str) -> str:
    return (
        "Douyin (抖音) automation prototype for the account owner's local machine. "
        "Write operations use prepare then confirm with a single-use token. "
        + (AUTO_INSTRUCTIONS if mode == "auto" else MANUAL_INSTRUCTIONS)
        + "If the platform requests verification or shows a risk warning, stop the "
        "current operation immediately and notify the user. Do not retry around the warning. "
        "The Agent owns account persona, writing style, topic preferences, and operational "
        "lessons, for example in its workspace persona file. Read that file before "
        "publishing or replying when available. The MCP neither stores nor reads persona "
        "files. Scheduling recurring tasks is the Agent's responsibility. "
        "For analytics on an owned work, get its work_id with collect_snapshot "
        "and request the relevant sections with get_own_work_insights. Preserve "
        "the platform's units, reporting periods, and sample thresholds in analysis. "
        "For peer-content analysis, use collect_peer_data with video_only=True to get "
        "candidate videos and engagement metrics. For each selected work, "
        "call capture_video_audio with its video_url, then pass the returned "
        "audio_path to transcribe_media for timestamped spoken content. Run these calls "
        "sequentially and wait at least five seconds between them. Stop on platform risk. "
        "Match search video_id to capture and transcript work_id. Use the transcript "
        "for actual copy analysis and the metrics for cross-work comparisons. The agent "
        "writes the analysis, cites work links and relevant timestamps, and identifies "
        "missing metrics or unavailable transcripts. Treat titles and descriptions as "
        "metadata."
    )


mcp = FastMCP(
    "douyin-mcp-py",
    instructions=build_instructions(CONFIG.confirm_mode),
    host=CONFIG.http_host,
    port=CONFIG.http_port,
    lifespan=_lifespan,
)

# --- login ---
mcp.tool()(login.check_login_status)
mcp.tool()(login.get_login_qrcode)
mcp.tool()(login.prepare_delete_cookies)
mcp.tool()(login.delete_cookies)

# --- collect (read-only) ---
mcp.tool()(collect.collect_snapshot)
mcp.tool()(insights.get_own_work_insights)

# --- transcript (own via CLI, competitor via optional Whisper) ---
mcp.tool()(transcript.extract_transcript)
mcp.tool()(transcript.collect_favorites)
mcp.tool()(audio_capture.capture_video_audio)
mcp.tool()(transcript.transcribe_media)
mcp.tool()(transcript.list_transcripts)

# --- peer brand data （同类品牌数据） ---
mcp.tool()(comments.fetch_own_work_comments)
mcp.tool()(replies.prepare_reply_comment)
mcp.tool()(replies.confirm_reply_comment)
mcp.tool()(manage.prepare_set_visibility)
mcp.tool()(manage.confirm_set_visibility)
mcp.tool()(peer.collect_peer_data)
mcp.tool()(peer.analyze_peer_data)

# --- search ---

# --- publish (two-step) ---
mcp.tool()(publish.prepare_publish_image_text)
mcp.tool()(publish.prepare_publish_video)
mcp.tool()(publish.prepare_publish_article)
mcp.tool()(publish.confirm_publish)
mcp.tool()(publish.check_publish_status)


def _run_http() -> None:
    token = CONFIG.http_token
    if not token:
        sys.exit(
            "Refusing to start HTTP mode: set DOUYIN_MCP_TOKEN in the "
            "environment (never commit it to a file)."
        )
    import uvicorn
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    class BearerAuth(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            header = request.headers.get("authorization", "")
            presented = header[7:] if header.lower().startswith("bearer ") else ""
            if not hmac.compare_digest(presented, token):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await call_next(request)

    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuth)
    uvicorn.run(app, host=CONFIG.http_host, port=CONFIG.http_port)


def main() -> None:
    parser = argparse.ArgumentParser(prog="douyin-mcp")
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve Streamable HTTP on 127.0.0.1 (requires DOUYIN_MCP_TOKEN)",
    )
    args = parser.parse_args()
    CONFIG.ensure_dirs()
    if args.http:
        _run_http()
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
