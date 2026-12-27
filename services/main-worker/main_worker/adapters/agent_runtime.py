"""``AgentRuntime`` on Vertex AI Agent Engine (Agent Runtime).

Sessions go through ADK's ``VertexAiSessionService`` (initial state on create, state
deltas as appended events). Turns go through the deployed ``AdkApp``'s
``async_stream_query``, whose events are ADK events serialised as dicts.

The engine sits behind an ingress Agent Gateway that screens every query and reply
with Model Armor; a blocked turn fails with a 403 that names Model Armor, mapped here
to ``TurnBlocked``.
"""

import asyncio
import time
import uuid
from typing import Any

import vertexai
from google.adk.events import Event, EventActions
from google.adk.sessions import Session, VertexAiSessionService
from google.genai import errors as genai_errors

from main_worker.domain.errors import SessionNotFound, TurnBlocked

_STATE_AUTHOR = "main-worker"
# In the message of the 403 the ingress gateway returns when Model Armor blocks a
# turn ("Model Armor: Prompt violates content security configurations"). Other 403s,
# such as a missing permission, are not blocks.
_MODEL_ARMOR_MARKER = "Model Armor"


class VertexAgentRuntime:
    def __init__(self, *, resource_name: str, project: str, location: str) -> None:
        self._resource_name = resource_name
        self._sessions = VertexAiSessionService(
            project=project, location=location, agent_engine_id=resource_name.rsplit("/", 1)[-1]
        )
        self._client = vertexai.Client(project=project, location=location)
        self._engine: Any = None

    async def create_session(self, user_id: str, state: dict[str, Any]) -> str:
        session = await self._sessions.create_session(
            app_name=self._resource_name, user_id=user_id, state=state
        )
        return session.id

    async def update_state(self, user_id: str, session_id: str, delta: dict[str, Any]) -> None:
        session = await self._session(user_id, session_id)
        event = Event(
            invocation_id=f"state-{uuid.uuid4()}",
            author=_STATE_AUTHOR,
            actions=EventActions(state_delta=delta),
            timestamp=time.time(),
        )
        await self._sessions.append_event(session, event)

    async def get_state(self, user_id: str, session_id: str) -> dict[str, Any]:
        return dict((await self._session(user_id, session_id)).state)

    async def run_turn(self, user_id: str, session_id: str, message: str) -> str:
        engine = await self._remote_engine()
        reply = ""
        try:
            async for event in engine.async_stream_query(
                user_id=user_id, session_id=session_id, message=message
            ):
                text = _final_text(event)
                if text:
                    reply = text
        except genai_errors.ClientError as exc:
            if _blocked_by_model_armor(exc):
                raise TurnBlocked("Model Armor blocked the turn") from exc
            raise
        return reply.strip()

    async def _session(self, user_id: str, session_id: str) -> Session:
        session = await self._sessions.get_session(
            app_name=self._resource_name, user_id=user_id, session_id=session_id
        )
        if session is None:
            raise SessionNotFound(session_id)
        return session

    async def _remote_engine(self) -> Any:
        if self._engine is None:
            self._engine = await asyncio.to_thread(
                self._client.agent_engines.get, name=self._resource_name
            )
        return self._engine


def _blocked_by_model_armor(exc: genai_errors.ClientError) -> bool:
    # The marker may sit in .message or nested in the error details; str() has both.
    return exc.code == 403 and _MODEL_ARMOR_MARKER in f"{exc.message or ''} {exc}"


def _final_text(event: dict[str, Any]) -> str:
    """Text written by the agent in a complete (non-partial) event, without thoughts."""
    if event.get("partial") or event.get("author") == "user":
        return ""
    parts = (event.get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if p.get("text") and not p.get("thought"))
