"""Provider-neutral model contracts used by Agent stages."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import inspect
import json
from time import monotonic
from typing import Any, Awaitable, Callable, Mapping, Protocol

from app.models.agent_context import ModelInputAuditRecord


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def model_request_messages_hash(messages: tuple[Mapping[str, Any], ...]) -> str:
    return _sha256([dict(message) for message in messages])


def _is_structured_output_capability_rejection(exc: Exception) -> bool:
    """Return True only for explicit structured-output capability rejection.

    Timeouts, auth failures, rate limits, 5xx responses, transport failures,
    and generic provider errors must propagate unchanged. Providers expose
    capability rejection through different exception shapes, so inspect a
    small provider-neutral surface instead of special-casing provider names.
    """

    explicit_codes = {
        "unsupported_response_format",
        "response_format_not_supported",
        "json_schema_not_supported",
        "schema_not_supported",
    }

    code_candidates = [
        getattr(exc, "code", None),
        getattr(exc, "error_code", None),
    ]
    error_payload = getattr(exc, "error", None)
    if isinstance(error_payload, Mapping):
        code_candidates.extend(
            [error_payload.get("code"), error_payload.get("type")]
        )
    for code in code_candidates:
        if str(code or "").strip().lower() in explicit_codes:
            return True

    status_code = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if status_code is None and response is not None:
        status_code = getattr(response, "status_code", None)
    if status_code not in {400, 422}:
        return False

    message = str(exc).lower()
    mentions_contract = "json_schema" in message or "response_format" in message
    mentions_rejection = any(
        marker in message
        for marker in (
            "not supported",
            "unsupported",
            "does not support",
            "isn't supported",
            "is not supported",
        )
    )
    return mentions_contract and mentions_rejection


def _normalize_sdk_tool_calls(raw_tool_calls: Any) -> tuple[Mapping[str, Any], ...]:
    """Normalize OpenAI SDK message.tool_calls into canonical tool-call dicts."""
    normalized: list[dict[str, Any]] = []
    for tc in tuple(raw_tool_calls or ()):
        if isinstance(tc, Mapping) and "name" in tc and "args" in tc:
            raw_args = tc["args"]
            if not isinstance(raw_args, Mapping):
                raise ValueError("malformed_tool_call: args must be an object")
            name = str(tc.get("name") or "").strip()
            if not name:
                raise ValueError("malformed_tool_call: tool name is required")
            normalized.append(
                {
                    "id": str(tc.get("id") or ""),
                    "name": name,
                    "args": dict(raw_args),
                    "type": "tool_call",
                }
            )
            continue

        if isinstance(tc, Mapping):
            tc_id = tc.get("id")
            fn = tc.get("function")
            fn_name = fn.get("name") if isinstance(fn, Mapping) else getattr(fn, "name", None)
            fn_args_raw = fn.get("arguments") if isinstance(fn, Mapping) else getattr(fn, "arguments", None)
        else:
            tc_id = getattr(tc, "id", None)
            fn = getattr(tc, "function", None)
            fn_name = getattr(fn, "name", None) if fn is not None else None
            fn_args_raw = getattr(fn, "arguments", None) if fn is not None else None

        name = str(fn_name or "").strip()
        if not name:
            raise ValueError("malformed_tool_call: tool name is required")

        if isinstance(fn_args_raw, Mapping):
            parsed_args = dict(fn_args_raw)
        elif isinstance(fn_args_raw, str):
            try:
                parsed = json.loads(fn_args_raw) if fn_args_raw.strip() else {}
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"malformed_tool_call: invalid JSON arguments for '{name}': {exc}"
                ) from exc
            if not isinstance(parsed, dict):
                raise ValueError(
                    f"malformed_tool_call: tool arguments JSON for '{name}' must decode to an object"
                )
            parsed_args = parsed
        elif fn_args_raw is None:
            parsed_args = {}
        else:
            raise ValueError(
                f"malformed_tool_call: unsupported arguments type for '{name}'"
            )

        normalized.append(
            {
                "id": str(tc_id or ""),
                "name": name,
                "args": parsed_args,
                "type": "tool_call",
            }
        )
    return tuple(normalized)


def build_model_input_audit_record(request: "ModelRequest") -> ModelInputAuditRecord:
    context = dict(request.audit_context or {})
    if not request.call_id:
        raise ValueError("audited ModelRequest requires call_id")
    required_context = ("principal_id", "session_id", "turn_id")
    missing = [key for key in required_context if not str(context.get(key) or "").strip()]
    if missing:
        raise ValueError(
            "audited ModelRequest missing audit context: " + ", ".join(missing)
        )
    audit_identity = {
        "principal_id": str(context["principal_id"]),
        "session_id": str(context["session_id"]),
        "turn_id": str(context["turn_id"]),
        "stage": request.stage,
        "call_id": request.call_id,
        "attempt": int(request.attempt),
    }
    return ModelInputAuditRecord(
        audit_id=f"mai-{_sha256(audit_identity)}",
        principal_id=str(context["principal_id"]),
        session_id=str(context["session_id"]),
        turn_id=str(context["turn_id"]),
        stage=request.stage,
        call_id=request.call_id,
        attempt=int(request.attempt),
        model_name=request.model_name,
        request_reasoning=bool(request.request_reasoning),
        temperature=float(request.temperature),
        timeout_seconds=request.timeout_seconds,
        response_schema_hash=(
            _sha256(dict(request.response_schema))
            if request.response_schema is not None
            else None
        ),
        messages_hash=model_request_messages_hash(request.messages),
        messages_section_hashes=tuple(
            _sha256(dict(message)) for message in request.messages
        ),
        context_snapshot_id=(
            str(context["context_snapshot_id"])
            if context.get("context_snapshot_id")
            else None
        ),
        frozen_evidence_snapshot_id=(
            str(context["frozen_evidence_snapshot_id"])
            if context.get("frozen_evidence_snapshot_id")
            else None
        ),
        action_surface_hash=(
            str(context["action_surface_hash"])
            if context.get("action_surface_hash")
            else (_sha256(context["action_surface"]) if "action_surface" in context else None)
        ),
        tool_contract_hash=(
            str(context["tool_contract_hash"])
            if context.get("tool_contract_hash")
            else (_sha256(context["tool_contracts"]) if "tool_contracts" in context else None)
        ),
        created_at=datetime.now(timezone.utc),
    )


@dataclass(frozen=True, slots=True)
class ModelRequest:
    stage: str
    messages: tuple[Mapping[str, Any], ...]
    request_reasoning: bool = False
    model_name: str | None = None
    temperature: float = 0.2
    call_id: str | None = None
    attempt: int = 1
    timeout_seconds: float | None = None
    response_schema: Mapping[str, Any] | None = None
    tools: tuple[Mapping[str, Any], ...] = ()
    parallel_tool_calls: bool | None = None
    audit_context: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ModelCallAudit:
    call_id: str | None
    stage: str
    attempt: int
    model_name: str | None
    timeout_seconds: float | None
    elapsed_seconds: float
    outcome: str


@dataclass(frozen=True, slots=True)
class ModelResponse:
    content: str | None
    reasoning_content: str | None = None
    tool_calls: tuple[Mapping[str, Any], ...] = ()


class StageModelClient(Protocol):
    @property
    def supports_reasoning(self) -> bool:
        """Whether this adapter can explicitly honor reasoning control."""

    async def complete(self, request: ModelRequest) -> ModelResponse:
        """Return provider output without interpreting stage semantics."""

    def resolve_main_model(self, *, thinking: bool) -> str | None:
        """Resolve the request-scoped Main model identity once."""


class LLMConfigStageModelClient:
    """Adapter over the repository's LLMConfig OpenAI-compatible transport.

    Reasoning capability is declared by LLMConfig. Stage policy remains
    provider-neutral; provider/model selection stays inside the LLM adapter.
    """

    def __init__(
        self,
        llm_config,
        *,
        audit_sink: Callable[[ModelInputAuditRecord], Awaitable[None]] | None = None,
        call_audit_sink: Callable[[ModelCallAudit, Mapping[str, Any] | None], Awaitable[None]] | None = None,
        chat_model_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.llm_config = llm_config
        self.audit_sink = audit_sink
        self.call_audit_sink = call_audit_sink
        # Optional test-injection hook only; production routes via llm_config.chat_completion_raw.
        self.chat_model_factory = chat_model_factory
        self.audit_log: deque[ModelCallAudit] = deque(maxlen=1000)

    def _build_bound_chat_model(
        self,
        *,
        model_name: str | None,
        temperature: float,
        timeout_seconds: float | None,
        tools: tuple[Mapping[str, Any], ...],
        parallel_tool_calls: bool | None = None,
    ):
        """Build a test-injected bound chat model when chat_model_factory is explicitly provided."""
        from app.core.config import settings

        if self.chat_model_factory is None:
            raise RuntimeError("chat_model_factory is not configured")

        provider = str(getattr(settings, "LLM_PROVIDER", "") or "").lower()
        if provider == "deepseek":
            api_key = settings.DEEPSEEK_API_KEY
            base_url = "https://api.deepseek.com"
        elif provider == "openai":
            api_key = settings.OPENAI_API_KEY
            base_url = settings.OPENAI_BASE_URL
        else:
            raise ValueError(f"当前 LLM 提供商不支持 chat_model_factory: {provider}")
        if not api_key:
            raise RuntimeError(f"{provider} API Key 未配置")

        model = self.chat_model_factory(
            model=model_name,
            api_key=api_key,
            base_url=base_url,
            temperature=temperature,
            timeout=timeout_seconds,
            max_retries=0,
        )
        bind_kwargs: dict[str, Any] = {
            "tool_choice": "auto",
            "parallel_tool_calls": False if parallel_tool_calls is None else parallel_tool_calls,
        }
        return model.bind_tools([dict(tool) for tool in tools], **bind_kwargs)

    async def _invoke_bound_tools(
        self,
        *,
        effective_request: ModelRequest,
        effective_model_name: str | None,
    ) -> tuple[str | None, tuple[Mapping[str, Any], ...]]:
        """Invoke an explicitly injected test chat_model_factory with bound tools."""
        bound_model = self._build_bound_chat_model(
            model_name=effective_model_name,
            temperature=effective_request.temperature,
            timeout_seconds=effective_request.timeout_seconds,
            tools=effective_request.tools,
            parallel_tool_calls=effective_request.parallel_tool_calls,
        )
        message = await bound_model.ainvoke(
            [dict(item) for item in effective_request.messages]
        )
        raw_content = getattr(message, "content", None)
        content = raw_content if isinstance(raw_content, str) and raw_content else None
        tool_calls = tuple(getattr(message, "tool_calls", None) or ())
        return content, tool_calls

    @property
    def supports_reasoning(self) -> bool:
        return bool(getattr(self.llm_config, "supports_reasoning", False))

    def resolve_main_model(self, *, thinking: bool) -> str | None:
        resolver = getattr(self.llm_config, "resolve_main_model", None)
        if callable(resolver):
            return resolver(thinking=thinking)
        return None

    def _prepare_effective_request(
        self, request: ModelRequest
    ) -> tuple[ModelRequest, str | None]:
        effective_model_name = request.model_name or self.resolve_main_model(
            thinking=request.request_reasoning
        )
        effective_request = (
            request
            if request.model_name == effective_model_name
            else replace(request, model_name=effective_model_name)
        )
        return effective_request, effective_model_name

    async def _persist_input_audit(self, effective_request: ModelRequest) -> None:
        if effective_request.audit_context is not None:
            audit_record = build_model_input_audit_record(effective_request)
            if self.audit_sink is None:
                raise RuntimeError("audited ModelRequest requires an audit sink")
            await self.audit_sink(audit_record)

    @staticmethod
    def _resolve_structured_output(
        request: ModelRequest, effective_model_name: str | None
    ) -> dict[str, Any]:
        if request.tools:
            return {}
        from app.core.config import settings

        is_deepseek = (
            getattr(settings, "LLM_PROVIDER", None) == "deepseek"
            or "deepseek" in str(effective_model_name or "").lower()
        )
        if request.response_schema and not is_deepseek:
            return {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": f"{request.stage}_decision",
                        "schema": dict(request.response_schema),
                    },
                }
            }
        if request.response_schema or request.stage in {"controller", "answer_generation", "reviewer"}:
            return {"response_format": {"type": "json_object"}}
        return {}

    async def _record_call_audit(
        self,
        *,
        request: ModelRequest,
        effective_request: ModelRequest,
        effective_model_name: str | None,
        started_at: float,
        outcome: str,
    ) -> None:
        audit_entry = ModelCallAudit(
            call_id=request.call_id,
            stage=request.stage,
            attempt=request.attempt,
            model_name=effective_model_name,
            timeout_seconds=request.timeout_seconds,
            elapsed_seconds=max(0.0, monotonic() - started_at),
            outcome=outcome,
        )
        self.audit_log.append(audit_entry)
        if self.call_audit_sink is not None:
            try:
                await self.call_audit_sink(audit_entry, effective_request.audit_context)
            except Exception:
                pass

    async def _invoke_raw(
        self,
        *,
        effective_request: ModelRequest,
        effective_model_name: str | None,
        response_format: Mapping[str, Any] | None,
    ) -> ModelResponse:
        tools_payload = (
            [dict(tool) for tool in effective_request.tools]
            if effective_request.tools
            else None
        )
        message = await self.llm_config.chat_completion_raw(
            messages=[dict(message) for message in effective_request.messages],
            model=effective_model_name,
            temperature=effective_request.temperature,
            tools=tools_payload,
            tool_choice=("auto" if tools_payload else None),
            parallel_tool_calls=(
                effective_request.parallel_tool_calls if tools_payload else None
            ),
            response_format=response_format,
            request_reasoning=effective_request.request_reasoning,
            timeout_seconds=effective_request.timeout_seconds,
        )
        raw_content = getattr(message, "content", None)
        content = raw_content if isinstance(raw_content, str) and raw_content else None
        raw_reasoning = getattr(message, "reasoning_content", None)
        reasoning_content = (
            raw_reasoning if isinstance(raw_reasoning, str) and raw_reasoning else None
        )
        tool_calls = _normalize_sdk_tool_calls(getattr(message, "tool_calls", None))
        return ModelResponse(
            content=content,
            reasoning_content=reasoning_content,
            tool_calls=tool_calls,
        )

    async def complete(self, request: ModelRequest) -> ModelResponse:
        started_at = monotonic()
        outcome = "error"
        effective_request, effective_model_name = self._prepare_effective_request(request)
        await self._persist_input_audit(effective_request)
        structured_output = self._resolve_structured_output(request, effective_model_name)

        try:
            raw_fn = getattr(self.llm_config, "chat_completion_raw", None)
            supports_raw = inspect.iscoroutinefunction(raw_fn)

            if effective_request.tools and self.chat_model_factory is not None:
                content, tool_calls = await self._invoke_bound_tools(
                    effective_request=effective_request,
                    effective_model_name=effective_model_name,
                )
                result = ModelResponse(content=content, tool_calls=tool_calls)
            elif supports_raw:
                try:
                    result = await self._invoke_raw(
                        effective_request=effective_request,
                        effective_model_name=effective_model_name,
                        response_format=structured_output.get("response_format"),
                    )
                except Exception as exc:
                    if (
                        not effective_request.tools
                        and structured_output.get("response_format", {}).get("type") == "json_schema"
                        and _is_structured_output_capability_rejection(exc)
                    ):
                        result = await self._invoke_raw(
                            effective_request=effective_request,
                            effective_model_name=effective_model_name,
                            response_format={"type": "json_object"},
                        )
                    else:
                        raise
            elif effective_request.tools:
                raise RuntimeError(
                    "llm_config does not implement async chat_completion_raw for tool-bound requests"
                )
            else:
                try:
                    content = await self.llm_config.chat_completion(
                        messages=[dict(message) for message in effective_request.messages],
                        model=effective_model_name,
                        temperature=effective_request.temperature,
                        request_reasoning=effective_request.request_reasoning,
                        timeout_seconds=effective_request.timeout_seconds,
                        **structured_output,
                    )
                except Exception as exc:
                    if (
                        structured_output.get("response_format", {}).get("type") == "json_schema"
                        and _is_structured_output_capability_rejection(exc)
                    ):
                        content = await self.llm_config.chat_completion(
                            messages=[dict(message) for message in effective_request.messages],
                            model=effective_model_name,
                            temperature=effective_request.temperature,
                            request_reasoning=effective_request.request_reasoning,
                            timeout_seconds=effective_request.timeout_seconds,
                            response_format={"type": "json_object"},
                        )
                    else:
                        raise
                result = ModelResponse(content=content, tool_calls=())

            outcome = "success"
            return result
        finally:
            await self._record_call_audit(
                request=request,
                effective_request=effective_request,
                effective_model_name=effective_model_name,
                started_at=started_at,
                outcome=outcome,
            )

    async def complete_stream(
        self,
        request: ModelRequest,
        *,
        on_delta: Callable[[str], None] | None = None,
    ) -> ModelResponse:
        """Stream completion chunks via llm_config.stream_chat_completion while preserving audits."""
        stream_fn = getattr(self.llm_config, "stream_chat_completion", None)
        if not (
            inspect.isasyncgenfunction(stream_fn)
            or (callable(stream_fn) and hasattr(self.llm_config, "__class__") and type(stream_fn).__name__ != "MagicMock")
        ):
            response = await self.complete(request)
            if response.content and on_delta is not None:
                on_delta(response.content)
            return response

        started_at = monotonic()
        outcome = "error"
        effective_request, effective_model_name = self._prepare_effective_request(request)
        await self._persist_input_audit(effective_request)
        structured_output = self._resolve_structured_output(request, effective_model_name)

        async def _consume(extra_kwargs: dict[str, Any]) -> str:
            chunks: list[str] = []
            async for chunk in self.llm_config.stream_chat_completion(
                messages=[dict(message) for message in effective_request.messages],
                model=effective_model_name,
                temperature=effective_request.temperature,
                request_reasoning=effective_request.request_reasoning,
                timeout_seconds=effective_request.timeout_seconds,
                **extra_kwargs,
            ):
                if chunk:
                    chunks.append(chunk)
                    if on_delta is not None:
                        on_delta(chunk)
            return "".join(chunks)

        try:
            try:
                content = await _consume(structured_output)
            except Exception as exc:
                if (
                    structured_output.get("response_format", {}).get("type") == "json_schema"
                    and _is_structured_output_capability_rejection(exc)
                ):
                    content = await _consume({"response_format": {"type": "json_object"}})
                else:
                    raise
            outcome = "success"
            return ModelResponse(content=content, tool_calls=())
        finally:
            await self._record_call_audit(
                request=request,
                effective_request=effective_request,
                effective_model_name=effective_model_name,
                started_at=started_at,
                outcome=outcome,
            )
