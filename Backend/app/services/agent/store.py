"""Agent context, event sourcing, and session persistence store.

Provides abstract AgentStore, InMemoryAgentStore for unit testing, and
PostgresAgentStore for production PostgreSQL storage.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
import copy
from dataclasses import fields, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
import json
import logging
from typing import Any, Mapping, Sequence

from sqlalchemy import text

from app.core.database import db_manager
from app.models.agent_context import (
    ContextSnapshotRecord,
    ConversationMemoryStateRecord,
    ModelInputAuditRecord,
)
from app.services.agent.contracts import EvidenceItem
from app.services.agent.events import AgentEvent
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.geometry_store import GeometryRefStore
from app.services.agent.session import AgentSession, PendingBrowserExecution
from app.services.agent.tool_runtime import RetrievalRequestConstraints, ToolObservation
from app.models.search_models import MetadataFilter, SpatialFilter

logger = logging.getLogger(__name__)

_GEOMETRY_STORE_CONTEXT_KEY = "__geometry_store__"


class AgentStoreUnavailableError(RuntimeError):
    """Raised when the production durable Agent store is unavailable.

    Production must fail closed instead of silently switching to process-local
    memory, otherwise sessions, traces, pending executions, and evidence can
    diverge across API entry points or disappear after restart.
    """


def _json_dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, default=str, sort_keys=True)


def _pending_json_dumps(val: Any) -> str:
    return json.dumps(_pending_json_value(val), ensure_ascii=False, allow_nan=False, sort_keys=True)


def _json_loads(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        return val
    try:
        return json.loads(val)
    except Exception:
        return val


def _pending_json_value(value: Any) -> Any:
    """Convert pending state values to JSON-safe primitives without stringifying objects."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return _pending_json_value(value.value)
    if isinstance(value, Mapping):
        return {str(key): _pending_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_pending_json_value(item) for item in value]
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return _pending_json_value(value.model_dump(mode="python"))
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _pending_json_value(getattr(value, item.name))
            for item in fields(value)
        }
    raise TypeError(f"unsupported pending execution JSON value: {type(value).__name__}")


def _serialize_pending_observation(value: Any) -> dict[str, Any]:
    if not isinstance(value, ToolObservation):
        raise TypeError("pending observations must be ToolObservation instances")
    serialized: dict[str, Any] = {
        "__pending_type__": "ToolObservation",
        "tool_call_id": value.tool_call_id,
        "tool_name": value.tool_name,
        "status": value.status,
        "payload": _pending_json_value(value.payload),
        "is_terminal": value.is_terminal,
    }
    if value.arguments:
        serialized["arguments"] = _pending_json_value(dict(value.arguments))
    if value.batch_id is not None:
        serialized["batch_id"] = str(value.batch_id)
    return serialized


def _deserialize_pending_observation(value: Any) -> ToolObservation:
    if not isinstance(value, Mapping) or value.get("__pending_type__") != "ToolObservation":
        raise ValueError("pending execution contains an invalid observation")
    payload = value.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("pending execution observation payload is invalid")
    raw_arguments = value.get("arguments")
    arguments = dict(raw_arguments) if isinstance(raw_arguments, Mapping) else {}
    raw_batch_id = value.get("batch_id")
    batch_id = str(raw_batch_id) if raw_batch_id is not None else None
    return ToolObservation(
        tool_call_id=str(value["tool_call_id"]),
        tool_name=str(value["tool_name"]),
        status=str(value["status"]),
        payload=dict(payload),
        is_terminal=bool(value.get("is_terminal", False)),
        arguments=arguments,
        batch_id=batch_id,
    )


def _pack_pending_request_context(pending: PendingBrowserExecution) -> dict[str, Any]:
    request_context = dict(pending.request_context)
    if pending.geometry_state:
        request_context[_GEOMETRY_STORE_CONTEXT_KEY] = copy.deepcopy(dict(pending.geometry_state))
    else:
        request_context.pop(_GEOMETRY_STORE_CONTEXT_KEY, None)
    return request_context


def _unpack_pending_request_context(
    raw_request_context: Any,
    fallback_geometry_state: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    request_context = dict(raw_request_context) if isinstance(raw_request_context, Mapping) else {}
    raw_geometry_state = request_context.pop(_GEOMETRY_STORE_CONTEXT_KEY, None)
    if isinstance(raw_geometry_state, Mapping) and raw_geometry_state:
        geometry_state = copy.deepcopy(dict(raw_geometry_state))
    elif isinstance(fallback_geometry_state, Mapping) and fallback_geometry_state:
        geometry_state = copy.deepcopy(dict(fallback_geometry_state))
    else:
        geometry_state = {}
    return request_context, geometry_state


def _serialize_retrieval_constraints(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, RetrievalRequestConstraints):
        raise TypeError("pending retrieval_constraints must be RetrievalRequestConstraints")
    return {
        "__pending_type__": "RetrievalRequestConstraints",
        "top_k": value.top_k,
        "threshold": value.threshold,
        "search_mode": value.search_mode,
        "use_rerank": value.use_rerank,
        "metadata_filter": _pending_json_value(value.metadata_filter) if value.metadata_filter else None,
        "spatial_filter": _pending_json_value(value.spatial_filter) if value.spatial_filter else None,
    }


def _deserialize_retrieval_constraints(value: Any) -> RetrievalRequestConstraints | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or value.get("__pending_type__") != "RetrievalRequestConstraints":
        raise ValueError("pending execution retrieval constraints are invalid")
    metadata_filter = value.get("metadata_filter")
    spatial_filter = value.get("spatial_filter")
    return RetrievalRequestConstraints(
        top_k=int(value["top_k"]),
        threshold=float(value["threshold"]),
        search_mode=str(value["search_mode"]),
        use_rerank=bool(value["use_rerank"]),
        metadata_filter=MetadataFilter.model_validate(metadata_filter) if metadata_filter is not None else None,
        spatial_filter=SpatialFilter.model_validate(spatial_filter) if spatial_filter is not None else None,
    )
class AgentStore(ABC):
    """Abstract persistence contract for Agent sessions, events, evidence, and snapshots."""

    @abstractmethod
    async def get_or_create_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> AgentSession:
        raise NotImplementedError

    @abstractmethod
    async def get_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> AgentSession | None:
        raise NotImplementedError

    @abstractmethod
    async def save_session(self, session: AgentSession) -> None:
        raise NotImplementedError

    @abstractmethod
    async def list_sessions(
        self,
        principal_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    async def delete_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def allocate_turn_id(
        self,
        principal_id: str,
        session_id: str,
    ) -> str:
        raise NotImplementedError

    @abstractmethod
    async def append_event(
        self,
        principal_id: str,
        event: AgentEvent,
    ) -> AgentEvent:
        raise NotImplementedError

    @abstractmethod
    async def list_events(
        self,
        principal_id: str,
        session_id: str,
        from_sequence: int = 0,
    ) -> list[AgentEvent]:
        raise NotImplementedError

    @abstractmethod
    async def save_evidence_items(
        self,
        principal_id: str,
        session_id: str,
        items: Sequence[EvidenceItem],
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    async def list_evidence_items(
        self,
        principal_id: str,
        session_id: str,
        active_only: bool = True,
    ) -> list[EvidenceItem]:
        raise NotImplementedError

    @abstractmethod
    async def save_evidence_activations(
        self,
        principal_id: str,
        session_id: str,
        working_by_turn: Mapping[str, Sequence[str]],
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    async def list_evidence_activations(
        self,
        principal_id: str,
        session_id: str,
    ) -> dict[str, tuple[str, ...]]:
        raise NotImplementedError

    @abstractmethod
    async def save_snapshot(self, record: ContextSnapshotRecord) -> None:
        raise NotImplementedError

    @abstractmethod
    async def get_latest_snapshot(
        self,
        principal_id: str,
        session_id: str,
        stage: str | None = None,
    ) -> ContextSnapshotRecord | None:
        raise NotImplementedError

    @abstractmethod
    async def save_model_input_audit(self, record: ModelInputAuditRecord) -> None:
        raise NotImplementedError

    @abstractmethod
    async def list_model_input_audits(
        self,
        principal_id: str,
        session_id: str,
        turn_id: str | None = None,
    ) -> list[ModelInputAuditRecord]:
        raise NotImplementedError

    @abstractmethod
    async def save_conversation_memory(
        self,
        record: ConversationMemoryStateRecord,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    async def get_latest_conversation_memory(
        self,
        principal_id: str,
        session_id: str,
    ) -> ConversationMemoryStateRecord | None:
        raise NotImplementedError

    @abstractmethod
    async def save_pending_execution(
        self,
        principal_id: str,
        pending: PendingBrowserExecution,
        ttl_seconds: float = 3600.0,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    async def get_pending_execution(
        self,
        principal_id: str,
        session_id: str,
    ) -> PendingBrowserExecution | None:
        raise NotImplementedError

    @abstractmethod
    async def claim_pending_execution(
        self,
        principal_id: str,
        session_id: str,
        token: str,
    ) -> PendingBrowserExecution | None:
        raise NotImplementedError

    @abstractmethod
    async def clear_pending_execution(
        self,
        principal_id: str,
        session_id: str,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    async def has_pending_cancellation(
        self,
        principal_id: str,
        session_id: str,
        turn_id: str,
    ) -> bool:
        raise NotImplementedError


class InMemoryAgentStore(AgentStore):
    """In-memory agent store implementation for testing and development."""

    def __init__(self, *, max_sessions: int = 1000) -> None:
        if max_sessions <= 0:
            raise ValueError("max_sessions must be positive")
        self.max_sessions = max_sessions
        self._lock = asyncio.Lock()
        self._sessions: dict[tuple[str, str], AgentSession] = {}
        self._events: dict[tuple[str, str], list[AgentEvent]] = {}
        self._evidence: dict[tuple[str, str], dict[str, EvidenceItem]] = {}
        self._evidence_activations: dict[tuple[str, str], dict[str, tuple[str, ...]]] = {}
        self._snapshots: dict[tuple[str, str], list[ContextSnapshotRecord]] = {}
        self._model_input_audits: dict[tuple[str, str], list[ModelInputAuditRecord]] = {}
        self._conversation_memory: dict[
            tuple[str, str], list[ConversationMemoryStateRecord]
        ] = {}
        self._pending: dict[tuple[str, str], tuple[PendingBrowserExecution, datetime]] = {}

    async def get_or_create_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> AgentSession:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            session = self._sessions.get(key)
            if session is None:
                if len(self._sessions) >= self.max_sessions:
                    oldest_key = next(iter(self._sessions))
                    self._sessions.pop(oldest_key, None)
                    self._events.pop(oldest_key, None)
                    self._evidence.pop(oldest_key, None)
                    self._evidence_activations.pop(oldest_key, None)
                    self._snapshots.pop(oldest_key, None)
                    self._model_input_audits.pop(oldest_key, None)
                    self._conversation_memory.pop(oldest_key, None)
                    self._pending.pop(oldest_key, None)
                ledger = EvidenceLedger(session_id=key[1])
                session = AgentSession(
                    principal_id=key[0],
                    session_id=key[1],
                    evidence_ledger=ledger,
                )
                self._sessions[key] = session
                self._events[key] = []
                self._evidence[key] = {}
                self._evidence_activations[key] = {}
                self._snapshots[key] = []
                self._model_input_audits[key] = []
                self._conversation_memory[key] = []
            return session

    async def get_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> AgentSession | None:
        async with self._lock:
            return self._sessions.get((principal_id.strip(), session_id.strip()))

    async def save_session(self, session: AgentSession) -> None:
        async with self._lock:
            key = (session.principal_id.strip(), session.session_id.strip())
            self._sessions[key] = session
            if session.events:
                event_list = self._events.setdefault(key, [])
                for ev in session.events:
                    if ev not in event_list:
                        seq = len(event_list) + 1
                        if ev.sequence != seq:
                            ev = AgentEvent(
                                event_type=ev.event_type,
                                session_id=ev.session_id,
                                turn_id=ev.turn_id,
                                trace_id=ev.trace_id,
                                payload=ev.payload,
                                event_id=ev.event_id,
                                sequence=seq,
                                created_at=ev.created_at,
                            )
                        event_list.append(ev)
            items = session.evidence_ledger.export_items()
            if items:
                ev_dict = self._evidence.setdefault(key, {})
                for it in items:
                    ev_dict[it.evidence_id] = it
            self._evidence_activations[key] = session.evidence_ledger.export_working_by_turn()
            if session.pending_browser_execution:
                expires_at = datetime.now(timezone.utc) + timedelta(seconds=3600)
                packed_pending = replace(
                    session.pending_browser_execution,
                    request_context=_pack_pending_request_context(session.pending_browser_execution),
                    geometry_state={},
                )
                self._pending[key] = (packed_pending, expires_at)
            else:
                self._pending.pop(key, None)

    async def list_sessions(
        self,
        principal_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        principal = principal_id.strip()
        results: list[dict[str, Any]] = []
        async with self._lock:
            for (pid, sid), sess in self._sessions.items():
                if pid == principal:
                    results.append({
                        "session_id": sid,
                        "turn_count": len({e.turn_id for e in sess.events if e.turn_id}),
                        "status": "active",
                    })
        return results[:limit]

    async def delete_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> bool:
        principal = principal_id.strip()
        sid = session_id.strip()
        key = (principal, sid)
        async with self._lock:
            removed = self._sessions.pop(key, None) is not None
            self._pending.pop(key, None)
            self._events.pop(key, None)
            self._evidence.pop(key, None)
            self._evidence_activations.pop(key, None)
            self._snapshots.pop(key, None)
        return removed

    async def allocate_turn_id(
        self,
        principal_id: str,
        session_id: str,
    ) -> str:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            session = self._sessions.get(key)
            if session is None:
                ledger = EvidenceLedger(session_id=key[1])
                session = AgentSession(
                    principal_id=key[0],
                    session_id=key[1],
                    evidence_ledger=ledger,
                )
                self._sessions[key] = session
                self._events.setdefault(key, [])
                self._evidence.setdefault(key, {})
                self._snapshots.setdefault(key, [])
                self._model_input_audits.setdefault(key, [])
            turn_number = session.next_turn_number
            session.next_turn_number += 1
            return f"turn-{turn_number}"


    async def append_event(
        self,
        principal_id: str,
        event: AgentEvent,
    ) -> AgentEvent:
        async with self._lock:
            key = (principal_id.strip(), event.session_id.strip())
            event_list = self._events.setdefault(key, [])
            for existing in event_list:
                if existing.event_id == event.event_id:
                    return existing
            sequence = len(event_list) + 1
            if event.sequence != sequence:
                persisted_event = AgentEvent(
                    event_type=event.event_type,
                    session_id=event.session_id,
                    turn_id=event.turn_id,
                    trace_id=event.trace_id,
                    payload=event.payload,
                    event_id=event.event_id,
                    sequence=sequence,
                    created_at=event.created_at,
                )
            else:
                persisted_event = event
            event_list.append(persisted_event)
            return persisted_event

    async def list_events(
        self,
        principal_id: str,
        session_id: str,
        from_sequence: int = 0,
    ) -> list[AgentEvent]:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            events = self._events.get(key, [])
            return [ev for ev in events if ev.sequence >= from_sequence]

    async def save_evidence_items(
        self,
        principal_id: str,
        session_id: str,
        items: Sequence[EvidenceItem],
    ) -> None:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            ev_dict = self._evidence.setdefault(key, {})
            for item in items:
                ev_dict[item.evidence_id] = item

    async def list_evidence_items(
        self,
        principal_id: str,
        session_id: str,
        active_only: bool = True,
    ) -> list[EvidenceItem]:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            ev_dict = self._evidence.get(key, {})
            return list(ev_dict.values())

    async def save_evidence_activations(
        self,
        principal_id: str,
        session_id: str,
        working_by_turn: Mapping[str, Sequence[str]],
    ) -> None:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            self._evidence_activations[key] = {
                str(turn_id): tuple(str(evidence_id) for evidence_id in evidence_ids)
                for turn_id, evidence_ids in working_by_turn.items()
            }

    async def list_evidence_activations(
        self,
        principal_id: str,
        session_id: str,
    ) -> dict[str, tuple[str, ...]]:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            return dict(self._evidence_activations.get(key, {}))

    async def save_snapshot(self, record: ContextSnapshotRecord) -> None:
        async with self._lock:
            key = (record.principal_id.strip(), record.session_id.strip())
            self._snapshots.setdefault(key, []).append(record)

    async def get_latest_snapshot(
        self,
        principal_id: str,
        session_id: str,
        stage: str | None = None,
    ) -> ContextSnapshotRecord | None:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            snapshots = self._snapshots.get(key, [])
            for sn in reversed(snapshots):
                if stage is None or sn.stage == stage:
                    return sn
            return None

    async def save_model_input_audit(self, record: ModelInputAuditRecord) -> None:
        key = (record.principal_id.strip(), record.session_id.strip())
        async with self._lock:
            rows = self._model_input_audits.setdefault(key, [])
            existing = next((row for row in rows if row.audit_id == record.audit_id), None)
            if existing is not None:
                if existing != record:
                    raise RuntimeError(
                        f"model input audit conflict for audit_id={record.audit_id}"
                    )
                return
            rows.append(record)

    async def list_model_input_audits(
        self,
        principal_id: str,
        session_id: str,
        turn_id: str | None = None,
    ) -> list[ModelInputAuditRecord]:
        key = (principal_id.strip(), session_id.strip())
        async with self._lock:
            rows = list(self._model_input_audits.get(key, ()))
        if turn_id is not None:
            rows = [row for row in rows if row.turn_id == turn_id]
        return rows

    async def save_conversation_memory(
        self,
        record: ConversationMemoryStateRecord,
    ) -> None:
        key = (record.principal_id.strip(), record.session_id.strip())
        async with self._lock:
            rows = self._conversation_memory.setdefault(key, [])
            existing = next(
                (row for row in rows if row.summary_version == record.summary_version),
                None,
            )
            if existing is not None:
                if existing != record:
                    raise RuntimeError(
                        "conversation memory version conflict: "
                        f"version={record.summary_version}"
                    )
                return
            if rows and record.summary_version != rows[-1].summary_version + 1:
                raise RuntimeError("conversation memory summary_version must advance by one")
            rows.append(record)
            session = self._sessions.get(key)
            if session is not None:
                session.conversation_memory = record

    async def get_latest_conversation_memory(
        self,
        principal_id: str,
        session_id: str,
    ) -> ConversationMemoryStateRecord | None:
        key = (principal_id.strip(), session_id.strip())
        async with self._lock:
            rows = self._conversation_memory.get(key, ())
            return rows[-1] if rows else None

    async def save_pending_execution(
        self,
        principal_id: str,
        pending: PendingBrowserExecution,
        ttl_seconds: float = 3600.0,
    ) -> None:
        async with self._lock:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
            normalized_session_id = pending.session_id.strip()
            if not normalized_session_id:
                for sess_key, sess in self._sessions.items():
                    if (
                        sess_key[0] == principal_id.strip()
                        and sess.pending_browser_execution
                        and sess.pending_browser_execution.token == pending.token
                    ):
                        normalized_session_id = sess_key[1]
                        break
            if not normalized_session_id:
                raise ValueError("pending execution requires session_id")
            packed_pending = replace(
                pending,
                request_context=_pack_pending_request_context(pending),
                geometry_state={},
            )
            self._pending[(principal_id.strip(), normalized_session_id)] = (
                packed_pending,
                expires_at,
            )

    async def get_pending_execution(
        self,
        principal_id: str,
        session_id: str,
    ) -> PendingBrowserExecution | None:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            val = self._pending.get(key)
            if not val:
                return None
            pending, expires_at = val
            if datetime.now(timezone.utc) > expires_at:
                self._pending.pop(key, None)
                return None
            request_context, geometry_state = _unpack_pending_request_context(
                pending.request_context,
                pending.geometry_state,
            )
            return replace(
                pending,
                request_context=request_context,
                geometry_state=geometry_state,
            )

    async def claim_pending_execution(
        self,
        principal_id: str,
        session_id: str,
        token: str,
    ) -> PendingBrowserExecution | None:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            val = self._pending.get(key)
            if not val:
                return None
            pending, expires_at = val
            if datetime.now(timezone.utc) > expires_at:
                self._pending.pop(key, None)
                return None
            if pending.token != token:
                return None
            self._pending.pop(key, None)
            session = self._sessions.get(key)
            if session is not None and session.pending_browser_execution is not None:
                if session.pending_browser_execution.token == token:
                    session.pending_browser_execution = None
            request_context, geometry_state = _unpack_pending_request_context(
                pending.request_context,
                pending.geometry_state,
            )
            return replace(
                pending,
                request_context=request_context,
                geometry_state=geometry_state,
            )

    async def clear_pending_execution(
        self,
        principal_id: str,
        session_id: str,
    ) -> None:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            self._pending.pop(key, None)

    async def has_pending_cancellation(
        self,
        principal_id: str,
        session_id: str,
        turn_id: str,
    ) -> bool:
        async with self._lock:
            key = (principal_id.strip(), session_id.strip())
            events = self._events.get(key, ())
            requested_sequence = max(
                (
                    ev.sequence
                    for ev in events
                    if ev.turn_id == turn_id and ev.event_type == "run_cancel_requested"
                ),
                default=0,
            )
            cancelled_sequence = max(
                (
                    ev.sequence
                    for ev in events
                    if ev.turn_id == turn_id and ev.event_type == "run_cancelled"
                ),
                default=0,
            )
            return requested_sequence > cancelled_sequence


class PostgresAgentStore(AgentStore):
    """PostgreSQL-backed persistence for Agent sessions, events, evidence, and snapshots."""

    def __init__(self, manager=None, fallback: AgentStore | None = None) -> None:
        self._manager = manager or db_manager
        # A fallback must be injected explicitly (tests only).  Production
        # callers use the PostgreSQL store as the single durable truth source.
        self._fallback = fallback

    @property
    def _is_postgres_available(self) -> bool:
        return bool(self._manager and getattr(self._manager, "postgres_sessionmaker", None))

    def _fallback_store(self) -> AgentStore:
        if self._fallback is not None:
            return self._fallback
        raise AgentStoreUnavailableError(
            "PostgreSQL AgentStore is unavailable; refusing process-local fallback"
        )

    async def get_or_create_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> AgentSession:
        if not self._is_postgres_available:
            return await self._fallback_store().get_or_create_session(principal_id, session_id)

        principal = principal_id.strip()
        normalized_sess = session_id.strip()
        record_id = f"{principal}:{normalized_sess}"

        async with self._manager.get_postgres_session() as session:
            select_sql = text(
                """
                SELECT id, principal_id, session_id, status, next_turn_number, metadata
                FROM geoai_agent_sessions
                WHERE principal_id = :principal_id AND session_id = :session_id
                LIMIT 1
                """
            )
            res = await session.execute(
                select_sql,
                {"principal_id": principal, "session_id": normalized_sess},
            )
            row = res.mappings().first()

            if not row:
                insert_sql = text(
                    """
                    INSERT INTO geoai_agent_sessions (
                        id, principal_id, session_id, status, next_turn_number, metadata
                    )
                    VALUES (:id, :principal_id, :session_id, 'active', 1, '{}'::jsonb)
                    ON CONFLICT (principal_id, session_id) DO UPDATE SET updated_at = NOW()
                    RETURNING id, principal_id, session_id, status, next_turn_number, metadata
                    """
                )
                res = await session.execute(
                    insert_sql,
                    {
                        "id": record_id,
                        "principal_id": principal,
                        "session_id": normalized_sess,
                    },
                )
                row = res.mappings().first()

        next_turn = int(row.get("next_turn_number") or 1)
        ledger = EvidenceLedger(session_id=normalized_sess)

        # Restore evidence and events
        events = await self.list_events(principal, normalized_sess)
        ev_items = await self.list_evidence_items(principal, normalized_sess, active_only=True)
        activations = await self.list_evidence_activations(principal, normalized_sess)
        if ev_items:
            ledger.restore_items(ev_items, working_by_turn=activations)

        pending = await self.get_pending_execution(principal, normalized_sess)
        conversation_memory = await self.get_latest_conversation_memory(
            principal,
            normalized_sess,
        )
        geometry_store = GeometryRefStore.from_state(
            pending.geometry_state if pending is not None else None
        )

        return AgentSession(
            principal_id=principal,
            session_id=normalized_sess,
            evidence_ledger=ledger,
            events=events,
            next_turn_number=next_turn,
            pending_browser_execution=pending,
            conversation_memory=conversation_memory,
            geometry_store=geometry_store,
        )

    async def get_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> AgentSession | None:
        if not self._is_postgres_available:
            return await self._fallback_store().get_session(principal_id, session_id)

        principal = principal_id.strip()
        normalized_sess = session_id.strip()

        async with self._manager.get_postgres_session() as session:
            select_sql = text(
                """
                SELECT id, principal_id, session_id, status, next_turn_number, metadata
                FROM geoai_agent_sessions
                WHERE principal_id = :principal_id AND session_id = :session_id
                LIMIT 1
                """
            )
            res = await session.execute(
                select_sql,
                {"principal_id": principal, "session_id": normalized_sess},
            )
            row = res.mappings().first()

        if not row:
            return None

        next_turn = int(row.get("next_turn_number") or 1)
        ledger = EvidenceLedger(session_id=normalized_sess)
        events = await self.list_events(principal, normalized_sess)
        ev_items = await self.list_evidence_items(principal, normalized_sess, active_only=True)
        activations = await self.list_evidence_activations(principal, normalized_sess)
        if ev_items:
            ledger.restore_items(ev_items, working_by_turn=activations)
        pending = await self.get_pending_execution(principal, normalized_sess)
        conversation_memory = await self.get_latest_conversation_memory(
            principal,
            normalized_sess,
        )
        geometry_store = GeometryRefStore.from_state(
            pending.geometry_state if pending is not None else None
        )

        return AgentSession(
            principal_id=principal,
            session_id=normalized_sess,
            evidence_ledger=ledger,
            events=events,
            next_turn_number=next_turn,
            pending_browser_execution=pending,
            conversation_memory=conversation_memory,
            geometry_store=geometry_store,
        )

    async def save_session(self, session: AgentSession) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_session(session)

        principal = session.principal_id.strip()
        normalized_sess = session.session_id.strip()
        record_id = f"{principal}:{normalized_sess}"

        async with self._manager.get_postgres_session() as db_session:
            upsert_sql = text(
                """
                INSERT INTO geoai_agent_sessions (
                    id, principal_id, session_id, next_turn_number, updated_at
                )
                VALUES (:id, :principal_id, :session_id, :next_turn_number, NOW())
                ON CONFLICT (principal_id, session_id) DO UPDATE SET
                    next_turn_number = GREATEST(
                        geoai_agent_sessions.next_turn_number,
                        EXCLUDED.next_turn_number
                    ),
                    updated_at = NOW()
                """
            )
            await db_session.execute(
                upsert_sql,
                {
                    "id": record_id,
                    "principal_id": principal,
                    "session_id": normalized_sess,
                    "next_turn_number": session.next_turn_number,
                },
            )

        if session.events:
            for ev in session.events:
                if ev.sequence == 0:
                    await self.append_event(principal, ev)
        items = session.evidence_ledger.export_items()
        if items:
            await self.save_evidence_items(principal, normalized_sess, items)
        await self.save_evidence_activations(
            principal,
            normalized_sess,
            session.evidence_ledger.export_working_by_turn(),
        )

        if session.pending_browser_execution:
            await self.save_pending_execution(principal, session.pending_browser_execution)
        else:
            await self.clear_pending_execution(principal, normalized_sess)
        if session.conversation_memory is not None:
            await self.save_conversation_memory(session.conversation_memory)

    async def list_sessions(
        self,
        principal_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        if not self._is_postgres_available:
            return await self._fallback_store().list_sessions(principal_id, limit)

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                SELECT session_id, status, next_turn_number, updated_at
                FROM geoai_agent_sessions
                WHERE principal_id = :principal_id AND status != 'deleted'
                ORDER BY updated_at DESC
                LIMIT :limit
                """
            )
            res = await db_session.execute(
                sql,
                {"principal_id": principal_id.strip(), "limit": limit},
            )
            rows = res.mappings().all()
            return [
                {
                    "session_id": row["session_id"],
                    "status": row["status"],
                    "turn_count": max(0, row["next_turn_number"] - 1),
                    "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
                }
                for row in rows
            ]

    async def delete_session(
        self,
        principal_id: str,
        session_id: str,
    ) -> bool:
        if not self._is_postgres_available:
            return await self._fallback_store().delete_session(principal_id, session_id)

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                UPDATE geoai_agent_sessions
                SET status = 'deleted', updated_at = NOW()
                WHERE principal_id = :principal_id AND session_id = :session_id AND status != 'deleted'
                RETURNING session_id
                """
            )
            res = await db_session.execute(
                sql,
                {"principal_id": principal_id.strip(), "session_id": session_id.strip()},
            )
            row = res.mappings().first()
            if row is not None:
                await db_session.execute(
                    text(
                        """
                        UPDATE geoai_pending_browser_executions
                        SET status = 'cancelled'
                        WHERE principal_id = :principal_id AND session_id = :session_id
                        """
                    ),
                    {"principal_id": principal_id.strip(), "session_id": session_id.strip()},
                )
                return True
            return False

    async def allocate_turn_id(
        self,
        principal_id: str,
        session_id: str,
    ) -> str:
        if not self._is_postgres_available:
            return await self._fallback_store().allocate_turn_id(principal_id, session_id)

        principal = principal_id.strip()
        normalized_sess = session_id.strip()
        record_id = f"{principal}:{normalized_sess}"
        async with self._manager.get_postgres_session() as db_session:
            await db_session.execute(
                text(
                    """
                    INSERT INTO geoai_agent_sessions (
                        id, principal_id, session_id, next_turn_number, updated_at
                    )
                    VALUES (:id, :principal_id, :session_id, 1, NOW())
                    ON CONFLICT (principal_id, session_id) DO NOTHING
                    """
                ),
                {
                    "id": record_id,
                    "principal_id": principal,
                    "session_id": normalized_sess,
                },
            )
            result = await db_session.execute(
                text(
                    """
                    SELECT next_turn_number
                    FROM geoai_agent_sessions
                    WHERE principal_id = :principal_id AND session_id = :session_id
                    FOR UPDATE
                    """
                ),
                {"principal_id": principal, "session_id": normalized_sess},
            )
            row = result.mappings().first()
            if row is None:
                raise RuntimeError("failed to allocate agent turn")
            turn_number = int(row["next_turn_number"])
            await db_session.execute(
                text(
                    """
                    UPDATE geoai_agent_sessions
                    SET next_turn_number = :next_turn_number, updated_at = NOW()
                    WHERE principal_id = :principal_id AND session_id = :session_id
                    """
                ),
                {
                    "principal_id": principal,
                    "session_id": normalized_sess,
                    "next_turn_number": turn_number + 1,
                },
            )
        return f"turn-{turn_number}"


    async def append_event(
        self,
        principal_id: str,
        event: AgentEvent,
    ) -> AgentEvent:
        if not self._is_postgres_available:
            return await self._fallback_store().append_event(principal_id, event)

        principal = principal_id.strip()
        session_id = event.session_id.strip()
        record_id = f"{principal}:{session_id}"

        async with self._manager.get_postgres_session() as db_session:
            # Serialize all sequence allocation for one session on the session row.
            await db_session.execute(
                text(
                    """
                    INSERT INTO geoai_agent_sessions (
                        id, principal_id, session_id, next_turn_number, updated_at
                    )
                    VALUES (:id, :principal_id, :session_id, 1, NOW())
                    ON CONFLICT (principal_id, session_id) DO NOTHING
                    """
                ),
                {
                    "id": record_id,
                    "principal_id": principal,
                    "session_id": session_id,
                },
            )
            await db_session.execute(
                text(
                    """
                    SELECT id
                    FROM geoai_agent_sessions
                    WHERE principal_id = :principal_id AND session_id = :session_id
                    FOR UPDATE
                    """
                ),
                {"principal_id": principal, "session_id": session_id},
            )
            existing_result = await db_session.execute(
                text(
                    """
                    SELECT event_id, principal_id, session_id, turn_id, trace_id, sequence,
                           event_type, payload, created_at
                    FROM geoai_agent_events
                    WHERE event_id = :event_id
                    LIMIT 1
                    """
                ),
                {"event_id": event.event_id},
            )
            existing = existing_result.mappings().first()
            if existing is not None:
                if (
                    existing["principal_id"] != principal
                    or existing["session_id"] != session_id
                ):
                    raise ValueError("event_id belongs to a different session owner")
                return AgentEvent(
                    event_type=existing["event_type"],
                    session_id=existing["session_id"],
                    turn_id=existing["turn_id"],
                    trace_id=existing.get("trace_id") or "",
                    payload=_json_loads(existing["payload"]) or {},
                    event_id=existing["event_id"],
                    sequence=int(existing["sequence"]),
                    created_at=existing["created_at"],
                )

            seq_sql = text(
                """
                SELECT COALESCE(MAX(sequence), 0) + 1 AS next_seq
                FROM geoai_agent_events
                WHERE principal_id = :principal_id AND session_id = :session_id
                """
            )
            res = await db_session.execute(
                seq_sql,
                {"principal_id": principal, "session_id": session_id},
            )
            row = res.mappings().first()
            seq = int(row.get("next_seq") or 1)

            insert_sql = text(
                """
                INSERT INTO geoai_agent_events (
                    event_id, principal_id, session_id, turn_id, trace_id, sequence, event_type, payload, created_at
                )
                VALUES (
                    :event_id, :principal_id, :session_id, :turn_id, :trace_id, :sequence, :event_type, CAST(:payload AS jsonb), :created_at
                )
                """
            )
            payload_json = _json_dumps(dict(event.payload))
            await db_session.execute(
                insert_sql,
                {
                    "event_id": event.event_id,
                    "principal_id": principal,
                    "session_id": session_id,
                    "turn_id": event.turn_id,
                    "trace_id": event.trace_id,
                    "sequence": seq,
                    "event_type": event.event_type,
                    "payload": payload_json,
                    "created_at": event.created_at,
                },
            )

        return AgentEvent(
            event_type=event.event_type,
            session_id=session_id,
            turn_id=event.turn_id,
            trace_id=event.trace_id,
            payload=event.payload,
            event_id=event.event_id,
            sequence=seq,
            created_at=event.created_at,
        )

    async def list_events(
        self,
        principal_id: str,
        session_id: str,
        from_sequence: int = 0,
    ) -> list[AgentEvent]:
        if not self._is_postgres_available:
            return await self._fallback_store().list_events(principal_id, session_id, from_sequence)

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                SELECT event_id, session_id, turn_id, trace_id, sequence, event_type, payload, created_at
                FROM geoai_agent_events
                WHERE principal_id = :principal_id AND session_id = :session_id AND sequence >= :from_sequence
                ORDER BY sequence ASC
                """
            )
            res = await db_session.execute(
                sql,
                {
                    "principal_id": principal_id.strip(),
                    "session_id": session_id.strip(),
                    "from_sequence": from_sequence,
                },
            )
            rows = res.mappings().fetchall()

        events: list[AgentEvent] = []
        for r in rows:
            events.append(
                AgentEvent(
                    event_type=r["event_type"],
                    session_id=r["session_id"],
                    turn_id=r["turn_id"],
                    trace_id=r.get("trace_id") or "",
                    payload=_json_loads(r["payload"]) or {},
                    event_id=r["event_id"],
                    sequence=int(r["sequence"]),
                    created_at=r["created_at"],
                )
            )
        return events

    async def save_evidence_items(
        self,
        principal_id: str,
        session_id: str,
        items: Sequence[EvidenceItem],
    ) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_evidence_items(principal_id, session_id, items)

        if not items:
            return

        principal = principal_id.strip()
        normalized_sess = session_id.strip()

        async with self._manager.get_postgres_session() as db_session:
            upsert_sql = text(
                """
                INSERT INTO geoai_agent_evidence (
                    id, principal_id, session_id, evidence_id, citation_id, first_turn_id,
                    chunk_id, document_id, text, title, score, metadata, source, match_type, content_hash, is_active
                )
                VALUES (
                    :id, :principal_id, :session_id, :evidence_id, :citation_id, :first_turn_id,
                    :chunk_id, :document_id, :text, :title, :score, CAST(:metadata AS jsonb), :source, :match_type, :content_hash, TRUE
                )
                ON CONFLICT (principal_id, session_id, evidence_id) DO UPDATE SET
                    citation_id = EXCLUDED.citation_id,
                    score = EXCLUDED.score,
                    is_active = TRUE
                """
            )
            for it in items:
                rec_id = f"{principal}:{normalized_sess}:{it.evidence_id}"
                await db_session.execute(
                    upsert_sql,
                    {
                        "id": rec_id,
                        "principal_id": principal,
                        "session_id": normalized_sess,
                        "evidence_id": it.evidence_id,
                        "citation_id": it.citation_id,
                        "first_turn_id": it.first_turn_id,
                        "chunk_id": it.chunk_id,
                        "document_id": it.document_id,
                        "text": it.text,
                        "title": it.title,
                        "score": it.score,
                        "metadata": _json_dumps(dict(it.metadata)),
                        "source": it.source,
                        "match_type": it.match_type,
                        "content_hash": it.content_hash,
                    },
                )

    async def list_evidence_items(
        self,
        principal_id: str,
        session_id: str,
        active_only: bool = True,
    ) -> list[EvidenceItem]:
        if not self._is_postgres_available:
            return await self._fallback_store().list_evidence_items(principal_id, session_id, active_only)

        condition = "AND is_active = TRUE" if active_only else ""
        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                f"""
                SELECT evidence_id, citation_id, session_id, first_turn_id, chunk_id,
                       document_id, text, title, score, metadata, source, match_type, content_hash
                FROM geoai_agent_evidence
                WHERE principal_id = :principal_id AND session_id = :session_id {condition}
                ORDER BY created_at ASC
                """
            )
            res = await db_session.execute(
                sql,
                {"principal_id": principal_id.strip(), "session_id": session_id.strip()},
            )
            rows = res.mappings().fetchall()

        items: list[EvidenceItem] = []
        for r in rows:
            items.append(
                EvidenceItem(
                    evidence_id=r["evidence_id"],
                    citation_id=r["citation_id"],
                    session_id=r["session_id"],
                    first_turn_id=r["first_turn_id"],
                    chunk_id=r["chunk_id"],
                    document_id=r["document_id"],
                    text=r["text"],
                    title=r["title"],
                    score=float(r["score"]),
                    metadata=_json_loads(r["metadata"]) or {},
                    source=r["source"],
                    match_type=r["match_type"],
                    content_hash=r["content_hash"],
                )
            )
        return items

    async def save_evidence_activations(
        self,
        principal_id: str,
        session_id: str,
        working_by_turn: Mapping[str, Sequence[str]],
    ) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_evidence_activations(
                principal_id,
                session_id,
                working_by_turn,
            )

        principal = principal_id.strip()
        normalized_sess = session_id.strip()
        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                INSERT INTO geoai_agent_evidence_activations (
                    principal_id, session_id, turn_id, evidence_id, ordinal
                )
                VALUES (
                    :principal_id, :session_id, :turn_id, :evidence_id, :ordinal
                )
                ON CONFLICT (principal_id, session_id, turn_id, evidence_id) DO UPDATE SET
                    ordinal = EXCLUDED.ordinal
                """
            )
            for turn_id, evidence_ids in working_by_turn.items():
                for ordinal, evidence_id in enumerate(evidence_ids, start=1):
                    await db_session.execute(
                        sql,
                        {
                            "principal_id": principal,
                            "session_id": normalized_sess,
                            "turn_id": str(turn_id),
                            "evidence_id": str(evidence_id),
                            "ordinal": ordinal,
                        },
                    )

    async def list_evidence_activations(
        self,
        principal_id: str,
        session_id: str,
    ) -> dict[str, tuple[str, ...]]:
        if not self._is_postgres_available:
            return await self._fallback_store().list_evidence_activations(principal_id, session_id)

        async with self._manager.get_postgres_session() as db_session:
            result = await db_session.execute(
                text(
                    """
                    SELECT turn_id, evidence_id, ordinal
                    FROM geoai_agent_evidence_activations
                    WHERE principal_id = :principal_id AND session_id = :session_id
                    ORDER BY turn_id ASC, ordinal ASC
                    """
                ),
                {
                    "principal_id": principal_id.strip(),
                    "session_id": session_id.strip(),
                },
            )
            rows = result.mappings().fetchall()

        grouped: dict[str, list[str]] = {}
        for row in rows:
            grouped.setdefault(str(row["turn_id"]), []).append(str(row["evidence_id"]))
        return {turn_id: tuple(evidence_ids) for turn_id, evidence_ids in grouped.items()}

    async def save_snapshot(self, record: ContextSnapshotRecord) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_snapshot(record)

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                INSERT INTO geoai_context_snapshots (
                    snapshot_id, principal_id, session_id, turn_id, stage,
                    projection_hash, snapshot_payload, token_usage_estimate, source_event_ids, created_at
                )
                VALUES (
                    :snapshot_id, :principal_id, :session_id, :turn_id, :stage,
                    :projection_hash, CAST(:snapshot_payload AS jsonb), :token_usage_estimate, CAST(:source_event_ids AS jsonb), :created_at
                )
                ON CONFLICT (snapshot_id) DO NOTHING
                """
            )
            await db_session.execute(
                sql,
                {
                    "snapshot_id": record.snapshot_id,
                    "principal_id": record.principal_id,
                    "session_id": record.session_id,
                    "turn_id": record.turn_id,
                    "stage": record.stage,
                    "projection_hash": record.projection_hash,
                    "snapshot_payload": _json_dumps(dict(record.snapshot_payload)),
                    "token_usage_estimate": record.token_usage_estimate,
                    "source_event_ids": _json_dumps(list(record.source_event_ids)),
                    "created_at": record.created_at,
                },
            )

    async def get_latest_snapshot(
        self,
        principal_id: str,
        session_id: str,
        stage: str | None = None,
    ) -> ContextSnapshotRecord | None:
        if not self._is_postgres_available:
            return await self._fallback_store().get_latest_snapshot(principal_id, session_id, stage)

        condition = "AND stage = :stage" if stage else ""
        params: dict[str, Any] = {
            "principal_id": principal_id.strip(),
            "session_id": session_id.strip(),
        }
        if stage:
            params["stage"] = stage

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                f"""
                SELECT snapshot_id, principal_id, session_id, turn_id, stage,
                       projection_hash, snapshot_payload, token_usage_estimate, source_event_ids, created_at
                FROM geoai_context_snapshots
                WHERE principal_id = :principal_id AND session_id = :session_id {condition}
                ORDER BY created_at DESC
                LIMIT 1
                """
            )
            res = await db_session.execute(sql, params)
            row = res.mappings().first()

        if not row:
            return None

        return ContextSnapshotRecord(
            snapshot_id=row["snapshot_id"],
            principal_id=row["principal_id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            stage=row["stage"],
            projection_hash=row["projection_hash"],
            snapshot_payload=_json_loads(row["snapshot_payload"]) or {},
            token_usage_estimate=int(row["token_usage_estimate"] or 0),
            source_event_ids=tuple(_json_loads(row["source_event_ids"]) or ()),
            created_at=row["created_at"],
        )

    async def save_model_input_audit(self, record: ModelInputAuditRecord) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_model_input_audit(record)

        async with self._manager.get_postgres_session() as db_session:
            result = await db_session.execute(
                text(
                    """
                    INSERT INTO geoai_model_input_audits (
                        audit_id, principal_id, session_id, turn_id, stage,
                        call_id, attempt, model_name, request_reasoning, temperature,
                        timeout_seconds, response_schema_hash, messages_hash,
                        messages_section_hashes, context_snapshot_id,
                        frozen_evidence_snapshot_id, action_surface_hash,
                        tool_contract_hash, created_at
                    )
                    VALUES (
                        :audit_id, :principal_id, :session_id, :turn_id, :stage,
                        :call_id, :attempt, :model_name, :request_reasoning, :temperature,
                        :timeout_seconds, :response_schema_hash, :messages_hash,
                        CAST(:messages_section_hashes AS jsonb), :context_snapshot_id,
                        :frozen_evidence_snapshot_id, :action_surface_hash,
                        :tool_contract_hash, :created_at
                    )
                    ON CONFLICT (audit_id) DO NOTHING
                    RETURNING audit_id
                    """
                ),
                {
                    "audit_id": record.audit_id,
                    "principal_id": record.principal_id,
                    "session_id": record.session_id,
                    "turn_id": record.turn_id,
                    "stage": record.stage,
                    "call_id": record.call_id,
                    "attempt": record.attempt,
                    "model_name": record.model_name,
                    "request_reasoning": record.request_reasoning,
                    "temperature": record.temperature,
                    "timeout_seconds": record.timeout_seconds,
                    "response_schema_hash": record.response_schema_hash,
                    "messages_hash": record.messages_hash,
                    "messages_section_hashes": _json_dumps(list(record.messages_section_hashes)),
                    "context_snapshot_id": record.context_snapshot_id,
                    "frozen_evidence_snapshot_id": record.frozen_evidence_snapshot_id,
                    "action_surface_hash": record.action_surface_hash,
                    "tool_contract_hash": record.tool_contract_hash,
                    "created_at": record.created_at,
                },
            )
            inserted = result.mappings().first()
            if inserted is not None:
                return

            existing_result = await db_session.execute(
                text(
                    """
                    SELECT audit_id, principal_id, session_id, turn_id, stage,
                           call_id, attempt, model_name, request_reasoning, temperature,
                           timeout_seconds, response_schema_hash, messages_hash,
                           messages_section_hashes, context_snapshot_id,
                           frozen_evidence_snapshot_id, action_surface_hash,
                           tool_contract_hash, created_at
                    FROM geoai_model_input_audits
                    WHERE audit_id = :audit_id
                    LIMIT 1
                    """
                ),
                {"audit_id": record.audit_id},
            )
            row = existing_result.mappings().first()
            if row is None:
                raise RuntimeError(
                    f"model input audit insert lost for audit_id={record.audit_id}"
                )
            existing = self._model_input_audit_from_row(row)
            if existing != record:
                raise RuntimeError(
                    f"model input audit conflict for audit_id={record.audit_id}"
                )

    async def list_model_input_audits(
        self,
        principal_id: str,
        session_id: str,
        turn_id: str | None = None,
    ) -> list[ModelInputAuditRecord]:
        if not self._is_postgres_available:
            return await self._fallback_store().list_model_input_audits(
                principal_id,
                session_id,
                turn_id,
            )

        condition = "AND turn_id = :turn_id" if turn_id is not None else ""
        params: dict[str, Any] = {
            "principal_id": principal_id.strip(),
            "session_id": session_id.strip(),
        }
        if turn_id is not None:
            params["turn_id"] = turn_id
        async with self._manager.get_postgres_session() as db_session:
            result = await db_session.execute(
                text(
                    f"""
                    SELECT audit_id, principal_id, session_id, turn_id, stage,
                           call_id, attempt, model_name, request_reasoning, temperature,
                           timeout_seconds, response_schema_hash, messages_hash,
                           messages_section_hashes, context_snapshot_id,
                           frozen_evidence_snapshot_id, action_surface_hash,
                           tool_contract_hash, created_at
                    FROM geoai_model_input_audits
                    WHERE principal_id = :principal_id AND session_id = :session_id {condition}
                    ORDER BY created_at ASC, attempt ASC
                    """
                ),
                params,
            )
            rows = result.mappings().fetchall()
        return [self._model_input_audit_from_row(row) for row in rows]

    @staticmethod
    def _model_input_audit_from_row(row: Mapping[str, Any]) -> ModelInputAuditRecord:
        return ModelInputAuditRecord(
            audit_id=row["audit_id"],
            principal_id=row["principal_id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            stage=row["stage"],
            call_id=row["call_id"],
            attempt=int(row["attempt"]),
            model_name=row["model_name"],
            request_reasoning=bool(row["request_reasoning"]),
            temperature=float(row["temperature"]),
            timeout_seconds=(
                float(row["timeout_seconds"])
                if row["timeout_seconds"] is not None
                else None
            ),
            response_schema_hash=row["response_schema_hash"],
            messages_hash=row["messages_hash"],
            messages_section_hashes=tuple(
                str(value) for value in (_json_loads(row["messages_section_hashes"]) or ())
            ),
            context_snapshot_id=row["context_snapshot_id"],
            frozen_evidence_snapshot_id=row["frozen_evidence_snapshot_id"],
            action_surface_hash=row["action_surface_hash"],
            tool_contract_hash=row["tool_contract_hash"],
            created_at=row["created_at"],
        )

    async def save_conversation_memory(
        self,
        record: ConversationMemoryStateRecord,
    ) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_conversation_memory(record)

        async with self._manager.get_postgres_session() as db_session:
            result = await db_session.execute(
                text(
                    """
                    INSERT INTO geoai_conversation_memory_states (
                        memory_id, principal_id, session_id, summary_version,
                        covered_from_sequence, covered_to_sequence,
                        rolling_summary, active_goal, user_constraints,
                        explicit_ui_selections, authoritative_runtime_facts,
                        source_event_ids, source_hash, created_at
                    )
                    VALUES (
                        :memory_id, :principal_id, :session_id, :summary_version,
                        :covered_from_sequence, :covered_to_sequence,
                        :rolling_summary, :active_goal, CAST(:user_constraints AS jsonb),
                        CAST(:explicit_ui_selections AS jsonb),
                        CAST(:authoritative_runtime_facts AS jsonb),
                        CAST(:source_event_ids AS jsonb), :source_hash, :created_at
                    )
                    ON CONFLICT (principal_id, session_id, summary_version) DO NOTHING
                    RETURNING memory_id
                    """
                ),
                {
                    "memory_id": record.memory_id,
                    "principal_id": record.principal_id,
                    "session_id": record.session_id,
                    "summary_version": record.summary_version,
                    "covered_from_sequence": record.covered_from_sequence,
                    "covered_to_sequence": record.covered_to_sequence,
                    "rolling_summary": record.rolling_summary,
                    "active_goal": record.active_goal,
                    "user_constraints": _json_dumps(list(record.user_constraints)),
                    "explicit_ui_selections": _json_dumps(dict(record.explicit_ui_selections)),
                    "authoritative_runtime_facts": _json_dumps(dict(record.authoritative_runtime_facts)),
                    "source_event_ids": _json_dumps(list(record.source_event_ids)),
                    "source_hash": record.source_hash,
                    "created_at": record.created_at,
                },
            )
            inserted = result.mappings().first()
            if inserted is not None:
                return

            existing_result = await db_session.execute(
                text(
                    """
                    SELECT memory_id, principal_id, session_id, summary_version,
                           covered_from_sequence, covered_to_sequence,
                           rolling_summary, active_goal, user_constraints,
                           explicit_ui_selections, authoritative_runtime_facts,
                           source_event_ids, source_hash, created_at
                    FROM geoai_conversation_memory_states
                    WHERE principal_id = :principal_id
                      AND session_id = :session_id
                      AND summary_version = :summary_version
                    LIMIT 1
                    """
                ),
                {
                    "principal_id": record.principal_id,
                    "session_id": record.session_id,
                    "summary_version": record.summary_version,
                },
            )
            row = existing_result.mappings().first()
            if row is None:
                raise RuntimeError("conversation memory insert lost")
            if self._conversation_memory_from_row(row) != record:
                raise RuntimeError(
                    "conversation memory version conflict: "
                    f"version={record.summary_version}"
                )

    async def get_latest_conversation_memory(
        self,
        principal_id: str,
        session_id: str,
    ) -> ConversationMemoryStateRecord | None:
        if not self._is_postgres_available:
            return await self._fallback_store().get_latest_conversation_memory(
                principal_id,
                session_id,
            )
        async with self._manager.get_postgres_session() as db_session:
            result = await db_session.execute(
                text(
                    """
                    SELECT memory_id, principal_id, session_id, summary_version,
                           covered_from_sequence, covered_to_sequence,
                           rolling_summary, active_goal, user_constraints,
                           explicit_ui_selections, authoritative_runtime_facts,
                           source_event_ids, source_hash, created_at
                    FROM geoai_conversation_memory_states
                    WHERE principal_id = :principal_id AND session_id = :session_id
                    ORDER BY summary_version DESC
                    LIMIT 1
                    """
                ),
                {
                    "principal_id": principal_id.strip(),
                    "session_id": session_id.strip(),
                },
            )
            row = result.mappings().first()
        return self._conversation_memory_from_row(row) if row is not None else None

    @staticmethod
    def _conversation_memory_from_row(
        row: Mapping[str, Any],
    ) -> ConversationMemoryStateRecord:
        return ConversationMemoryStateRecord(
            memory_id=row["memory_id"],
            principal_id=row["principal_id"],
            session_id=row["session_id"],
            summary_version=int(row["summary_version"]),
            covered_from_sequence=int(row["covered_from_sequence"]),
            covered_to_sequence=int(row["covered_to_sequence"]),
            rolling_summary=row["rolling_summary"],
            active_goal=row["active_goal"],
            user_constraints=tuple(_json_loads(row["user_constraints"]) or ()),
            explicit_ui_selections=dict(
                _json_loads(row["explicit_ui_selections"]) or {}
            ),
            authoritative_runtime_facts=dict(
                _json_loads(row["authoritative_runtime_facts"]) or {}
            ),
            source_event_ids=tuple(_json_loads(row["source_event_ids"]) or ()),
            source_hash=row["source_hash"],
            created_at=row["created_at"],
        )

    async def save_pending_execution(
        self,
        principal_id: str,
        pending: PendingBrowserExecution,
        ttl_seconds: float = 3600.0,
    ) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().save_pending_execution(principal_id, pending, ttl_seconds)

        principal = principal_id.strip()
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)

        async with self._manager.get_postgres_session() as db_session:
            upsert_sql = text(
                """
                INSERT INTO geoai_pending_browser_executions (
                    token, principal_id, session_id, question, turn_id, trace_id, tool_call_id, tool_name,
                    observations, request_context, reviewer_enabled, thinking, max_steps, steps_used,
                    max_elapsed_seconds, retrieval_constraints, main_model_name, status, expires_at
                )
                VALUES (
                    :token, :principal_id, :session_id, :question, :turn_id, :trace_id, :tool_call_id, :tool_name,
                    CAST(:observations AS jsonb), CAST(:request_context AS jsonb), :reviewer_enabled, :thinking, :max_steps, :steps_used,
                    :max_elapsed_seconds, CAST(:retrieval_constraints AS jsonb), :main_model_name, 'awaiting_browser', :expires_at
                )
                ON CONFLICT (token) DO UPDATE SET
                    status = 'awaiting_browser',
                    expires_at = EXCLUDED.expires_at
                """
            )
            # Find session_id from turn_id if not directly present
            session_id = getattr(pending, "session_id", "")
            await db_session.execute(
                upsert_sql,
                {
                    "token": pending.token,
                    "principal_id": principal,
                    "session_id": session_id,
                    "question": pending.question,
                    "turn_id": pending.turn_id,
                    "trace_id": pending.trace_id,
                    "tool_call_id": pending.tool_call_id,
                    "tool_name": pending.tool_name,
                    "observations": _pending_json_dumps(
                        [_serialize_pending_observation(item) for item in pending.observations]
                    ),
                    "request_context": _pending_json_dumps(_pack_pending_request_context(pending)),
                    "reviewer_enabled": pending.reviewer_enabled,
                    "thinking": pending.thinking,
                    "max_steps": pending.max_steps,
                    "steps_used": pending.steps_used,
                    "max_elapsed_seconds": pending.max_elapsed_seconds,
                    "retrieval_constraints": (
                        _pending_json_dumps(_serialize_retrieval_constraints(pending.retrieval_constraints))
                        if pending.retrieval_constraints is not None
                        else None
                    ),
                    "main_model_name": pending.main_model_name,
                    "expires_at": expires_at,
                },
            )

    async def get_pending_execution(
        self,
        principal_id: str,
        session_id: str,
    ) -> PendingBrowserExecution | None:
        if not self._is_postgres_available:
            return await self._fallback_store().get_pending_execution(principal_id, session_id)

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                SELECT token, session_id, question, turn_id, trace_id, tool_call_id, tool_name,
                       observations, request_context, reviewer_enabled, thinking, max_steps,
                       steps_used, max_elapsed_seconds, retrieval_constraints, main_model_name, expires_at
                FROM geoai_pending_browser_executions
                WHERE principal_id = :principal_id AND session_id = :session_id AND status = 'awaiting_browser'
                ORDER BY created_at DESC
                LIMIT 1
                """
            )
            res = await db_session.execute(
                sql,
                {"principal_id": principal_id.strip(), "session_id": session_id.strip()},
            )
            row = res.mappings().first()

        if not row:
            return None

        # Check expiry
        expires_at = row["expires_at"]
        if expires_at and datetime.now(timezone.utc) > expires_at:
            return None

        try:
            observations = tuple(
                _deserialize_pending_observation(item)
                for item in (_json_loads(row["observations"]) or ())
            )
            retrieval_constraints = _deserialize_retrieval_constraints(
                _json_loads(row["retrieval_constraints"])
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("Ignoring invalid persisted browser continuation for session %s: %s", session_id, exc)
            return None

        request_context, geometry_state = _unpack_pending_request_context(
            _json_loads(row["request_context"])
        )

        return PendingBrowserExecution(
            token=row["token"],
            session_id=row.get("session_id") or session_id.strip(),
            question=row["question"],
            turn_id=row["turn_id"],
            trace_id=row["trace_id"],
            tool_call_id=row["tool_call_id"],
            tool_name=row["tool_name"],
            observations=observations,
            request_context=request_context,
            reviewer_enabled=bool(row["reviewer_enabled"]),
            thinking=bool(row["thinking"]),
            max_steps=int(row["max_steps"]),
            steps_used=int(row["steps_used"]),
            max_elapsed_seconds=float(row["max_elapsed_seconds"]),
            retrieval_constraints=retrieval_constraints,
            main_model_name=row["main_model_name"],
            geometry_state=geometry_state,
        )

    async def claim_pending_execution(
        self,
        principal_id: str,
        session_id: str,
        token: str,
    ) -> PendingBrowserExecution | None:
        if not self._is_postgres_available:
            return await self._fallback_store().claim_pending_execution(
                principal_id,
                session_id,
                token,
            )

        pending = await self.get_pending_execution(principal_id, session_id)
        if pending is None or pending.token != token:
            return None

        async with self._manager.get_postgres_session() as db_session:
            result = await db_session.execute(
                text(
                    """
                    UPDATE geoai_pending_browser_executions
                    SET status = 'resumed'
                    WHERE principal_id = :principal_id
                      AND session_id = :session_id
                      AND token = :token
                      AND status = 'awaiting_browser'
                      AND expires_at > NOW()
                    RETURNING token
                    """
                ),
                {
                    "principal_id": principal_id.strip(),
                    "session_id": session_id.strip(),
                    "token": token,
                },
            )
            claimed = result.mappings().first()
        return pending if claimed is not None else None

    async def clear_pending_execution(
        self,
        principal_id: str,
        session_id: str,
    ) -> None:
        if not self._is_postgres_available:
            return await self._fallback_store().clear_pending_execution(principal_id, session_id)

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                UPDATE geoai_pending_browser_executions
                SET status = 'resumed'
                WHERE principal_id = :principal_id AND session_id = :session_id AND status = 'awaiting_browser'
                """
            )
            await db_session.execute(
                sql,
                {"principal_id": principal_id.strip(), "session_id": session_id.strip()},
            )

    async def has_pending_cancellation(
        self,
        principal_id: str,
        session_id: str,
        turn_id: str,
    ) -> bool:
        if not self._is_postgres_available:
            return await self._fallback_store().has_pending_cancellation(
                principal_id,
                session_id,
                turn_id,
            )

        async with self._manager.get_postgres_session() as db_session:
            sql = text(
                """
                SELECT
                    COALESCE(MAX(sequence) FILTER (WHERE event_type = 'run_cancel_requested'), 0) AS requested_seq,
                    COALESCE(MAX(sequence) FILTER (WHERE event_type = 'run_cancelled'), 0) AS cancelled_seq
                FROM geoai_agent_events
                WHERE principal_id = :principal_id
                  AND session_id = :session_id
                  AND turn_id = :turn_id
                  AND event_type IN ('run_cancel_requested', 'run_cancelled')
                """
            )
            res = await db_session.execute(
                sql,
                {
                    "principal_id": principal_id.strip(),
                    "session_id": session_id.strip(),
                    "turn_id": turn_id,
                },
            )
            row = res.mappings().first()

        if not row:
            return False
        return int(row.get("requested_seq") or 0) > int(row.get("cancelled_seq") or 0)
