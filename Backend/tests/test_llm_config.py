from __future__ import annotations

import httpx
import pytest

from app.core import llm_config as llm_config_module


@pytest.mark.parametrize("proxy", [None, "http://127.0.0.1:8080"])
def test_deepseek_client_uses_httpx_028_proxy_argument(monkeypatch, proxy: str | None) -> None:
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_PROXY", proxy)

    client = llm_config_module.LLMConfig._create_deepseek_client()
    http_client = client._client

    try:
        assert isinstance(http_client, httpx.AsyncClient)
        assert http_client._trust_env is False
        assert http_client.timeout.connect == 10.0
        assert http_client.timeout.read == 120.0
        if proxy:
            assert len(http_client._mounts) == 1
            transport = next(iter(http_client._mounts.values()))
            assert type(transport._pool).__name__ == "AsyncHTTPProxy"
        else:
            assert http_client._mounts == {}
    finally:
        # The production call sites own and close the per-request client.
        import asyncio

        asyncio.run(client.close())


@pytest.mark.asyncio
async def test_llm_config_pools_provider_clients_and_closes_cleanly(monkeypatch) -> None:
    monkeypatch.setattr(llm_config_module.settings, "LLM_PROVIDER", "deepseek")
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.setattr(llm_config_module.settings, "OPENAI_API_KEY", None)
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_PROXY", None)

    cfg = llm_config_module.LLMConfig()
    client_1 = cfg._get_provider_client("deepseek")
    client_2 = cfg._get_provider_client("deepseek")

    assert client_1 is client_2
    assert client_1._client._trust_env is False
    limits = client_1._client._transport._pool._max_connections
    assert limits == 100

    await cfg.close()
    assert cfg._provider_clients == {}
    assert cfg.openai_client is None


@pytest.mark.asyncio
async def test_chat_completion_raw_returns_message_with_tools_and_parallel_flag(monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(llm_config_module.settings, "LLM_PROVIDER", "deepseek")
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.setattr(llm_config_module.settings, "OPENAI_API_KEY", None)

    captured_kwargs = []
    fake_message = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="call-raw-1",
                function=SimpleNamespace(name="retrieve_kb", arguments='{"query":"规划"}'),
            )
        ],
    )

    class FakeCompletions:
        async def create(self, **kwargs):
            captured_kwargs.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=fake_message)])

    class FakeClient:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(completions=FakeCompletions())
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    cfg = llm_config_module.LLMConfig()
    fake_client = FakeClient()
    cfg._provider_clients["deepseek"] = fake_client

    tools = ({"type": "function", "function": {"name": "retrieve_kb", "parameters": {"type": "object"}}},)
    msg = await cfg.chat_completion_raw(
        messages=({"role": "user", "content": "hi"},),
        tools=tools,
        tool_choice="auto",
        parallel_tool_calls=True,
    )

    assert msg is fake_message
    assert captured_kwargs[0]["tools"] == [dict(tools[0])]
    assert captured_kwargs[0]["tool_choice"] == "auto"
    assert captured_kwargs[0]["parallel_tool_calls"] is True
    await cfg.close()
    assert fake_client.closed is True
