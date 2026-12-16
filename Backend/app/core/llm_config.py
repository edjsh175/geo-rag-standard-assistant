"""
大语言模型配置管理器
支持 OpenAI、智谱AI、DeepSeek 等
"""

from collections.abc import Mapping, Sequence
import inspect
import json
import logging
from typing import Optional, Dict, Any, AsyncGenerator
from enum import Enum
import asyncio

from openai import AsyncOpenAI
import httpx

from .config import settings, validate_embedding_dimension_invariants

logger = logging.getLogger(__name__)


class LLMProvider(str, Enum):
    """大模型提供商枚举"""
    OPENAI = "openai"
    ZHIPU = "zhipu"
    DEEPSEEK = "deepseek"


class EmbeddingProvider(str, Enum):
    """Embedding 模型提供商枚举"""
    OPENAI = "openai"
    ZHIPU = "zhipu"
    OLLAMA = "ollama"
    SENTENCE_TRANSFORMERS = "sentence_transformers"


class LLMConfig:
    """大语言模型配置管理器"""

    def __init__(self):
        self.openai_client: Optional[AsyncOpenAI] = None
        self._provider_clients: Dict[str, AsyncOpenAI] = {}
        self._ollama_embed_client: Optional[httpx.AsyncClient] = None
        self._ollama_embed_client_base_url: Optional[str] = None
        self._ollama_embed_client_loop: Optional[asyncio.AbstractEventLoop] = None
        self.embedding_provider: EmbeddingProvider = EmbeddingProvider.OPENAI
        self._initialize()

    @staticmethod
    def _build_http_client(*, proxy: Optional[str], timeout: Any) -> httpx.AsyncClient:
        """Create an httpx AsyncClient with connection pooling and explicit proxy handling."""
        client_kwargs: dict[str, Any] = {
            "timeout": timeout,
            "limits": httpx.Limits(max_connections=100, max_keepalive_connections=20),
            "trust_env": False,
        }
        if proxy:
            if "proxy" in inspect.signature(httpx.AsyncClient.__init__).parameters:
                client_kwargs["proxy"] = proxy
            else:
                client_kwargs["proxies"] = proxy
        return httpx.AsyncClient(**client_kwargs)

    def _initialize(self):
        """初始化大模型客户端"""
        # 初始化 OpenAI 客户端
        if settings.OPENAI_API_KEY:
            proxy = (settings.OPENAI_PROXY or "").strip() or None
            self.openai_client = AsyncOpenAI(
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_BASE_URL,
                http_client=self._build_http_client(proxy=proxy, timeout=60.0),
            )
            self._provider_clients[LLMProvider.OPENAI.value] = self.openai_client
            logger.info("OpenAI 客户端初始化成功")
        else:
            logger.warning("OpenAI API Key 未配置，部分功能可能不可用")

        # 显式配置 Embedding 提供商时优先使用它，否则保持按 LLM_PROVIDER 推断的旧行为。
        configured_embedding_provider = (settings.EMBEDDING_PROVIDER or "").strip().lower()
        if configured_embedding_provider:
            try:
                self.embedding_provider = EmbeddingProvider(configured_embedding_provider)
            except ValueError as exc:
                supported = ", ".join(provider.value for provider in EmbeddingProvider)
                raise ValueError(
                    f"不支持的 Embedding 提供商: {settings.EMBEDDING_PROVIDER}，可选值: {supported}"
                ) from exc
        elif settings.LLM_PROVIDER == LLMProvider.ZHIPU:
            self.embedding_provider = EmbeddingProvider.ZHIPU
        elif settings.LLM_PROVIDER == LLMProvider.DEEPSEEK:
            self.embedding_provider = EmbeddingProvider.OPENAI  # DeepSeek 使用 OpenAI 兼容接口
        else:
            self.embedding_provider = EmbeddingProvider.OPENAI

        validate_embedding_dimension_invariants()

    def get_openai_client(self) -> AsyncOpenAI:
        """获取 OpenAI 客户端"""
        if not self.openai_client:
            raise RuntimeError("OpenAI 客户端未初始化")
        return self.openai_client

    @property
    def supports_reasoning(self) -> bool:
        """Whether a dedicated reasoning-capable model is explicitly configured."""
        return bool(settings.LLM_REASONING_MODEL)

    def resolve_main_model(self, *, thinking: bool) -> str:
        if thinking and settings.LLM_REASONING_MODEL:
            return settings.LLM_REASONING_MODEL
        provider = settings.LLM_PROVIDER
        if provider == LLMProvider.OPENAI:
            return settings.OPENAI_MODEL
        if provider == LLMProvider.ZHIPU:
            return settings.ZHIPU_MODEL
        if provider == LLMProvider.DEEPSEEK:
            return settings.DEEPSEEK_MODEL
        raise ValueError(f"不支持的 LLM 提供商: {provider}")

    async def get_embeddings(self, texts: list[str]) -> list[list[float]]:
        """
        获取文本的向量嵌入

        Args:
            texts: 文本列表

        Returns:
            向量嵌入列表
        """
        if self.embedding_provider == EmbeddingProvider.OPENAI:
            return await self._get_openai_embeddings(texts)
        elif self.embedding_provider == EmbeddingProvider.ZHIPU:
            return await self._get_zhipu_embeddings(texts)
        elif self.embedding_provider == EmbeddingProvider.OLLAMA:
            return await self._get_ollama_embeddings(texts)
        else:
            raise NotImplementedError(f"不支持的 Embedding 提供商: {self.embedding_provider}")

    async def _get_openai_embeddings(self, texts: list[str]) -> list[list[float]]:
        """使用 OpenAI 获取向量嵌入"""
        if not self.openai_client:
            raise RuntimeError("OpenAI 客户端未初始化")

        try:
            logger.debug(f"请求Embedding，模型: {settings.EMBEDDING_MODEL}, 文本数量: {len(texts)}, 第一段文本前100字符: {texts[0][:100]}...")
            response = await self.openai_client.embeddings.create(
                model=settings.EMBEDDING_MODEL,
                input=texts,
                encoding_format="float"
            )
            embeddings = [item.embedding for item in response.data]
            logger.debug(f"Embedding返回成功，数量: {len(embeddings)}, 维度: {len(embeddings[0]) if embeddings else 0}")
            return embeddings
        except Exception as e:
            logger.error(f"OpenAI Embedding 请求失败: {e}", exc_info=True)
            raise

    async def _get_zhipu_embeddings(self, texts: list[str]) -> list[list[float]]:
        """使用智谱AI获取向量嵌入"""
        if not settings.ZHIPU_API_KEY:
            raise RuntimeError("智谱AI API Key 未配置")

        # 智谱AI Embedding API 调用
        # 这里需要根据实际 API 实现
        raise NotImplementedError("智谱AI Embedding 功能待实现")

    async def _get_ollama_embed_client(self, base_url: str) -> httpx.AsyncClient:
        """Lazily obtain and reuse a pooled httpx.AsyncClient bound to the current event loop."""
        current_loop = asyncio.get_running_loop()
        client = getattr(self, "_ollama_embed_client", None)
        client_base_url = getattr(self, "_ollama_embed_client_base_url", None)
        client_loop = getattr(self, "_ollama_embed_client_loop", None)

        if (
            client is not None
            and not getattr(client, "is_closed", False)
            and client_base_url == base_url
            and client_loop is current_loop
            and not client_loop.is_closed()
        ):
            return client

        self._ollama_embed_client = None
        self._ollama_embed_client_base_url = None
        self._ollama_embed_client_loop = None

        if (
            client is not None
            and not getattr(client, "is_closed", False)
            and client_loop is current_loop
        ):
            aclose_fn = getattr(client, "aclose", None)
            if callable(aclose_fn):
                await aclose_fn()

        new_client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(60.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            trust_env=False,
        )
        self._ollama_embed_client = new_client
        self._ollama_embed_client_base_url = base_url
        self._ollama_embed_client_loop = current_loop
        return new_client

    async def _get_ollama_embeddings(self, texts: list[str]) -> list[list[float]]:
        """使用本地 Ollama 获取批量文本向量。"""
        if not texts:
            return []
        if settings.OLLAMA_EMBEDDING_DIMENSIONS <= 0:
            raise RuntimeError("OLLAMA_EMBEDDING_DIMENSIONS 必须为正整数")

        base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        payload = {
            "model": settings.OLLAMA_EMBEDDING_MODEL,
            "input": texts,
            "dimensions": settings.OLLAMA_EMBEDDING_DIMENSIONS,
        }
        try:
            client = await self._get_ollama_embed_client(base_url)
            response = await client.post("/api/embed", json=payload)
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPError as exc:
            logger.error("Ollama Embedding 请求失败: %s", exc, exc_info=True)
            raise RuntimeError(
                f"Ollama Embedding 请求失败（{base_url}/api/embed，模型 {settings.OLLAMA_EMBEDDING_MODEL}）: {exc}"
            ) from exc
        except ValueError as exc:
            raise RuntimeError("Ollama Embedding 返回了无效 JSON") from exc

        embeddings = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(embeddings, list):
            raise RuntimeError("Ollama Embedding 响应缺少 embeddings 数组")
        if len(embeddings) != len(texts):
            raise RuntimeError(
                f"Ollama Embedding 返回数量不匹配: 期望 {len(texts)}，实际 {len(embeddings)}"
            )

        expected_dimensions = settings.OLLAMA_EMBEDDING_DIMENSIONS
        for index, embedding in enumerate(embeddings):
            if not isinstance(embedding, list) or len(embedding) != expected_dimensions:
                actual_dimensions = len(embedding) if isinstance(embedding, list) else "非数组"
                raise RuntimeError(
                    f"Ollama Embedding 第 {index} 项维度不匹配: "
                    f"期望 {expected_dimensions}，实际 {actual_dimensions}"
                )
        return embeddings

    def _get_provider_client(self, provider: LLMProvider | str) -> AsyncOpenAI:
        """Lazily obtain and cache a pooled AsyncOpenAI client for the given provider."""
        provider_key = provider.value if isinstance(provider, LLMProvider) else str(provider).strip().lower()
        if provider_key == LLMProvider.OPENAI.value:
            if self.openai_client is not None:
                return self.openai_client
            cached = self._provider_clients.get(LLMProvider.OPENAI.value)
            if cached is not None:
                return cached
            if not settings.OPENAI_API_KEY:
                raise RuntimeError("OpenAI 客户端未初始化")
            proxy = (settings.OPENAI_PROXY or "").strip() or None
            client = AsyncOpenAI(
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_BASE_URL,
                http_client=self._build_http_client(proxy=proxy, timeout=60.0),
            )
            self._provider_clients[LLMProvider.OPENAI.value] = client
            self.openai_client = client
            return client
        if provider_key == LLMProvider.DEEPSEEK.value:
            cached = self._provider_clients.get(LLMProvider.DEEPSEEK.value)
            if cached is not None:
                return cached
            if not settings.DEEPSEEK_API_KEY:
                raise RuntimeError("DeepSeek API Key 未配置")
            client = self._create_deepseek_client()
            self._provider_clients[LLMProvider.DEEPSEEK.value] = client
            return client
        raise ValueError(f"不支持的 LLM 提供商: {provider}")

    async def close(self) -> None:
        """Close all pooled AsyncOpenAI / httpx.AsyncClient instances."""
        clients: list[AsyncOpenAI] = list(self._provider_clients.values())
        if self.openai_client is not None:
            clients.append(self.openai_client)
        self._provider_clients.clear()
        self.openai_client = None

        seen: set[int] = set()
        for client in clients:
            if id(client) in seen:
                continue
            seen.add(id(client))
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                await close_fn()

        ollama_client = getattr(self, "_ollama_embed_client", None)
        ollama_loop = getattr(self, "_ollama_embed_client_loop", None)
        self._ollama_embed_client = None
        self._ollama_embed_client_base_url = None
        self._ollama_embed_client_loop = None
        if ollama_client is not None and not getattr(ollama_client, "is_closed", False):
            try:
                current_loop = asyncio.get_running_loop()
            except RuntimeError:
                current_loop = None
            if ollama_loop is None or ollama_loop is current_loop:
                aclose_fn = getattr(ollama_client, "aclose", None)
                if callable(aclose_fn):
                    await aclose_fn()

    async def chat_completion_raw(
        self,
        *,
        messages: Sequence[Mapping[str, Any]],
        model: Optional[str] = None,
        temperature: float = 0.2,
        tools: Optional[Sequence[Mapping[str, Any]]] = None,
        tool_choice: Any = None,
        parallel_tool_calls: Optional[bool] = None,
        response_format: Optional[Mapping[str, Any]] = None,
        request_reasoning: bool = False,
        timeout_seconds: Optional[float] = None,
    ) -> Any:
        """Execute a chat completion and return the raw OpenAI ChatCompletionMessage."""
        if request_reasoning and not self.supports_reasoning:
            raise RuntimeError("reasoning was requested but no reasoning model is configured")

        provider = settings.LLM_PROVIDER
        selected_model = model or self.resolve_main_model(thinking=request_reasoning)

        if provider == LLMProvider.ZHIPU:
            if not settings.ZHIPU_API_KEY:
                raise RuntimeError("智谱AI API Key 未配置")
            raise NotImplementedError("智谱AI 聊天功能待实现")

        client = self._get_provider_client(provider)
        create_kwargs: dict[str, Any] = {
            "model": selected_model,
            "messages": [dict(message) for message in messages],
            "temperature": temperature,
        }
        if tools:
            create_kwargs["tools"] = [dict(tool) for tool in tools]
            if tool_choice is not None:
                create_kwargs["tool_choice"] = tool_choice
            if parallel_tool_calls is not None:
                create_kwargs["parallel_tool_calls"] = parallel_tool_calls
        if response_format is not None:
            create_kwargs["response_format"] = dict(response_format)

        try:
            coro = client.chat.completions.create(**create_kwargs)
            response = await asyncio.wait_for(coro, timeout=timeout_seconds or 30.0)
            return response.choices[0].message
        except asyncio.TimeoutError:
            logger.error("%s 聊天请求超时 (Circuit Breaker触发)", provider)
            raise TimeoutError("大模型上游服务响应超时")
        except Exception as e:
            logger.error("%s 聊天请求失败: %s", provider, e)
            raise

    async def chat_completion(
        self,
        messages: list[Dict[str, Any]],
        model: Optional[str] = None,
        temperature: float = 0.7,
        request_reasoning: bool = False,
        timeout_seconds: Optional[float] = None,
        **kwargs
    ) -> str:
        """
        聊天补全接口

        Args:
            messages: 消息列表
            model: 模型名称，如果为 None 则使用配置的默认模型
            temperature: 温度参数
            **kwargs: 其他参数

        Returns:
            模型响应文本
        """
        provider = settings.LLM_PROVIDER
        if request_reasoning and not self.supports_reasoning:
            raise RuntimeError("reasoning was requested but no reasoning model is configured")
        selected_model = model if model is not None else self.resolve_main_model(thinking=request_reasoning)

        if provider == LLMProvider.ZHIPU:
            return await self._zhipu_chat_completion(messages, selected_model, temperature, **kwargs)

        tools = kwargs.pop("tools", None)
        tool_choice = kwargs.pop("tool_choice", None)
        parallel_tool_calls = kwargs.pop("parallel_tool_calls", None)
        response_format = kwargs.pop("response_format", None)
        if not kwargs:
            message = await self.chat_completion_raw(
                messages=messages,
                model=selected_model,
                temperature=temperature,
                tools=tools,
                tool_choice=tool_choice,
                parallel_tool_calls=parallel_tool_calls,
                response_format=response_format,
                request_reasoning=request_reasoning,
                timeout_seconds=timeout_seconds,
            )
            return message.content or ""

        client = self._get_provider_client(provider)
        extra_kwargs = dict(kwargs)
        if tools:
            extra_kwargs["tools"] = [dict(t) for t in tools]
            if tool_choice is not None:
                extra_kwargs["tool_choice"] = tool_choice
            if parallel_tool_calls is not None:
                extra_kwargs["parallel_tool_calls"] = parallel_tool_calls
        if response_format is not None:
            extra_kwargs["response_format"] = dict(response_format)

        try:
            coro = client.chat.completions.create(
                model=selected_model,
                messages=[dict(m) for m in messages],
                temperature=temperature,
                **extra_kwargs,
            )
            response = await asyncio.wait_for(coro, timeout=timeout_seconds or 30.0)
            return response.choices[0].message.content
        except asyncio.TimeoutError:
            logger.error("%s 聊天请求超时 (Circuit Breaker触发)", provider)
            raise TimeoutError("大模型上游服务响应超时")
        except Exception as e:
            logger.error("%s 聊天请求失败: %s", provider, e)
            raise

    async def _openai_chat_completion(
        self,
        messages: list[Dict[str, str]],
        model: Optional[str],
        temperature: float,
        timeout_seconds: Optional[float] = None,
        **kwargs
    ) -> str:
        """OpenAI 聊天补全"""
        client = self._get_provider_client(LLMProvider.OPENAI)
        try:
            coro = client.chat.completions.create(
                model=model or settings.OPENAI_MODEL,
                messages=messages,
                temperature=temperature,
                **kwargs,
            )
            response = await asyncio.wait_for(coro, timeout=timeout_seconds or 30.0)
            return response.choices[0].message.content
        except asyncio.TimeoutError:
            logger.error("OpenAI 聊天请求超时 (Circuit Breaker触发)")
            raise TimeoutError("大模型上游服务响应超时")
        except Exception as e:
            logger.error(f"OpenAI 聊天请求失败: {e}")
            raise

    async def _zhipu_chat_completion(
        self,
        messages: list[Dict[str, str]],
        model: Optional[str],
        temperature: float,
        **kwargs
    ) -> str:
        """智谱AI 聊天补全"""
        if not settings.ZHIPU_API_KEY:
            raise RuntimeError("智谱AI API Key 未配置")

        # 智谱AI API 调用
        # 这里需要根据实际 API 实现
        raise NotImplementedError("智谱AI 聊天功能待实现")

    async def _deepseek_chat_completion(
        self,
        messages: list[Dict[str, str]],
        model: Optional[str],
        temperature: float,
        timeout_seconds: Optional[float] = None,
        **kwargs
    ) -> str:
        """DeepSeek 聊天补全"""
        client = self._get_provider_client(LLMProvider.DEEPSEEK)
        try:
            coro = client.chat.completions.create(
                model=model or settings.DEEPSEEK_MODEL,
                messages=messages,
                temperature=temperature,
                **kwargs,
            )
            response = await asyncio.wait_for(coro, timeout=timeout_seconds or 30.0)
            return response.choices[0].message.content
        except asyncio.TimeoutError:
            logger.error("DeepSeek 聊天请求超时 (Circuit Breaker触发)")
            raise TimeoutError("大模型上游服务响应超时")
        except Exception as e:
            logger.error(f"DeepSeek 聊天请求失败: {e}")
            raise

    @staticmethod
    def _create_deepseek_client() -> AsyncOpenAI:
        """Use an explicit optional proxy; ignore broken ambient proxy variables."""
        proxy = (settings.DEEPSEEK_PROXY or "").strip() or None
        http_client = LLMConfig._build_http_client(
            proxy=proxy,
            timeout=httpx.Timeout(120.0, connect=10.0),
        )
        return AsyncOpenAI(
            api_key=settings.DEEPSEEK_API_KEY,
            base_url="https://api.deepseek.com",
            http_client=http_client,
        )

    async def stream_chat_completion(
        self,
        messages: list[Dict[str, Any]],
        model: Optional[str] = None,
        temperature: float = 0.7,
        request_reasoning: bool = False,
        timeout_seconds: Optional[float] = None,
        **kwargs
    ) -> AsyncGenerator[str, None]:
        """
        流式聊天补全接口
        """
        if request_reasoning and not self.supports_reasoning:
            raise RuntimeError("reasoning was requested but no reasoning model is configured")

        provider = settings.LLM_PROVIDER
        if provider not in (LLMProvider.OPENAI, LLMProvider.DEEPSEEK):
            raise ValueError(f"流式输出尚未支持 LLM 提供商: {provider}")

        target_model = model or self.resolve_main_model(thinking=request_reasoning)
        client = self._get_provider_client(provider)

        try:
            coro = client.chat.completions.create(
                model=target_model,
                messages=[dict(m) for m in messages],
                temperature=temperature,
                stream=True,
                **kwargs,
            )
            response_stream = await asyncio.wait_for(coro, timeout=timeout_seconds or 30.0)
            async for chunk in response_stream:
                if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except asyncio.TimeoutError:
            logger.error("流式聊天请求超时 (Circuit Breaker触发)")
            raise TimeoutError("大模型上游服务响应超时")
        except Exception as e:
            logger.error(f"流式聊天请求失败: {e}")
            raise


# 全局 LLM 配置实例
llm_config = LLMConfig()
