"""Regressions for the issues reported against master at 021d883.

Each test exercises the seam the bug lives behind: the httpx client that
actually carries a VPN-relayed request, the captcha stage of the proxy probe,
the SSE aggregator behind non-streaming /v1/chat/completions, and the pool
numbers the Auto Generate page shows.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

GEN = Path(__file__).resolve().parent.parent / "generator"
if str(GEN) not in sys.path:
    sys.path.insert(0, str(GEN))

import proxy_pool                  # noqa: E402
from zcode_gateway.aggregate import aggregate_openai_stream  # noqa: E402
from zcode_gateway.upstream import UpstreamClient, UpstreamConfig  # noqa: E402


# --------------------------------------------------------------------------- #
# VPN relay: the request must leave through the tunnel, not the default client
# --------------------------------------------------------------------------- #

VPN_URL = "socks5://127.0.0.1:47190"


def _vpn_client(tunnel, direct, manager):
    client = UpstreamClient(UpstreamConfig(), relay_manager=manager)

    async def relay_client(url):
        return httpx.AsyncClient(transport=httpx.MockTransport(tunnel))

    client._relay_client = relay_client
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(direct))
    return client


def _relay_manager(failed):
    return SimpleNamespace(
        get_relay_count=lambda: 1,
        pick_relay_for_model=lambda _: {"url": VPN_URL, "type": "vpn", "secret": ""},
        mark_relay_failed=failed.append,
        mark_relay_ok=lambda url: None,
    )


@pytest.mark.asyncio
async def test_vpn_relay_request_is_sent_through_the_tunnel():
    seen, failed = [], []

    def tunnel(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    def direct(request):
        raise AssertionError("a VPN relay request left without its tunnel")

    client = _vpn_client(tunnel, direct, _relay_manager(failed))
    try:
        await client.send({}, {"model": "GLM-5.4", "messages": []}, stream=False)
    finally:
        await client._client.aclose()
    assert seen == [UpstreamConfig().chat_url]
    assert failed == []


@pytest.mark.asyncio
async def test_dead_vpn_exit_is_marked_failed():
    failed = []

    def tunnel(request):
        raise httpx.ConnectError("tunnel is down")

    def direct(request):
        raise AssertionError("a VPN relay request left without its tunnel")

    client = _vpn_client(tunnel, direct, _relay_manager(failed))
    try:
        with pytest.raises(Exception):
            await client.send({}, {"model": "GLM-5.4", "messages": []}, stream=False)
    finally:
        await client._client.aclose()
    assert failed == [VPN_URL]


# --------------------------------------------------------------------------- #
# Proxy probe: the captcha host root answers 404 on every route now
# --------------------------------------------------------------------------- #

class _Response:
    def __init__(self, url, body, status=200):
        self.url, self.status_code, self.body = url, status, body
        self.headers = {'content-type': 'text/html', 'content-length': '0'}
        self.encoding, self.closed, self.raw = 'utf-8', False, self

    def read1(self, size, decode_content=True):
        chunk, self.body = self.body[:size], self.body[size:]
        return chunk

    def close(self):
        self.closed = True


def _probe(monkeypatch, page_status=200, captcha_status=200):
    page = _Response(proxy_pool.CHECK_PAGE, b'z.ai' + b'x' * 1600, page_status)
    captcha = _Response(proxy_pool.CHECK_CAPTCHA, b'ok', captcha_status)
    replies = iter([page, captcha])
    monkeypatch.setattr(proxy_pool.requests, 'get', lambda url, **kw: next(replies))
    return page, captcha


@pytest.mark.parametrize('status', [200, 204, 404])
def test_probe_captcha_accepts_a_reachable_host(monkeypatch, status):
    page, captcha = _probe(monkeypatch, captcha_status=status)
    assert proxy_pool.probe_detailed('http://offline:80')[1] == 'ok'
    assert page.closed and captcha.closed


@pytest.mark.parametrize('status', [400, 403, 429, 500, 503])
def test_probe_captcha_still_rejects_blocked_and_failing(monkeypatch, status):
    page, captcha = _probe(monkeypatch, captcha_status=status)
    assert proxy_pool.probe_detailed('http://offline:80')[1] == 'captcha_status'
    assert page.closed and captcha.closed


def test_probe_page_stage_still_requires_200(monkeypatch):
    page, captcha = _probe(monkeypatch, page_status=404)
    assert proxy_pool.probe_detailed('http://offline:80')[1] == 'bad_status'


# --------------------------------------------------------------------------- #
# aggregate_openai_stream
# --------------------------------------------------------------------------- #

def _sse(*events):
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"


def _delta(**delta):
    return {"id": "c1", "created": 100, "choices": [{"index": 0, "delta": delta}]}


def test_streamed_refusal_is_concatenated():
    out = aggregate_openai_stream(_sse(_delta(refusal="I can"), _delta(refusal="not help"),
                                       _delta(refusal=".")), "m", "fb")
    choice = out["choices"][0]
    assert choice["message"]["refusal"] == "I cannot help."
    assert choice["finish_reason"] == "content_filter"


def test_null_id_or_created_in_a_later_frame_keeps_the_earlier_values():
    out = aggregate_openai_stream(
        _sse(_delta(content="hi"), {"id": None, "created": None, "usage": {"total_tokens": 3}}),
        "m", "fb")
    assert out["id"] == "c1" and out["created"] == 100
    assert out["usage"] == {"total_tokens": 3}


def test_tool_calls_null_index_joined_arguments_and_tool_calls_finish_reason():
    out = aggregate_openai_stream(_sse(
        _delta(tool_calls=[{"index": None, "id": "t0",
                            "function": {"name": "a", "arguments": '{"x":'}}]),
        _delta(tool_calls=[{"index": 1, "id": "t1", "function": {"name": "b", "arguments": "{}"}}]),
        _delta(tool_calls=[{"index": 0, "function": {"arguments": "1}"}}]),
        _delta(tool_calls=[{"index": 0, "function": {"arguments": 5}}]),
    ), "m", "fb")
    choice = out["choices"][0]
    calls = choice["message"]["tool_calls"]
    assert [c["id"] for c in calls] == ["t0", "t1"]
    assert calls[0]["function"]["arguments"] == '{"x":1}'
    assert choice["finish_reason"] == "tool_calls" and choice["message"]["content"] is None


def test_an_error_frame_is_not_folded_over_a_refusal_and_dict_errors_read_cleanly():
    out = aggregate_openai_stream(
        _sse(_delta(refusal="no"), {"error": {"code": "x", "message": "boom"}}), "m", "fb")
    assert out["choices"][0]["message"]["content"] == ""
    assert out["choices"][0]["message"]["refusal"] == "no"
    only_err = aggregate_openai_stream(_sse({"error": {"code": "x", "message": "boom"}}), "m", "fb")
    assert only_err["choices"][0]["message"]["content"] == "boom"


def test_an_error_frame_is_not_folded_over_reasoning():
    out = aggregate_openai_stream(_sse(_delta(reasoning="thinking"), {"error": "boom"}), "m", "fb")
    assert out["choices"][0]["message"]["content"] == ""


# --------------------------------------------------------------------------- #
# Auto Generate pool numbers
# --------------------------------------------------------------------------- #

def _manager_with_pool(tmp_path, count=300):
    from zcode_gateway.generator import GeneratorManager
    lines = [f"socks5://10.{i // 250}.{i % 250 + 1}:1080" for i in range(count)]
    (tmp_path / "proxies.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (tmp_path / "proxies_used.txt").write_text(
        f"{lines[0]}\t2026-01-01T00:00:00Z\ttest\n", encoding="utf-8")
    mgr = GeneratorManager(tmp_path, data_dir=tmp_path)
    mgr.set_options(proxy_types="all")
    return mgr, lines


def test_pool_available_count_excludes_used_proxies(tmp_path):
    mgr, _ = _manager_with_pool(tmp_path)
    try:
        assert mgr._pool_available() is True
        assert mgr._types_counts()["all"] == 299
    finally:
        mgr.shutdown()


@pytest.mark.asyncio
async def test_auto_generate_public_pool_available_is_a_count(tmp_path):
    from zcode_gateway import api_dash
    mgr, _ = _manager_with_pool(tmp_path)
    try:
        controller = SimpleNamespace(status=lambda: {}, config=lambda: {})
        body = api_dash._auto_public(controller, mgr)
        assert body["pool_available"] == 299
        assert type(body["pool_available"]) is int
    finally:
        mgr.shutdown()


def test_pool_only_preflight_counts_used_proxies(tmp_path):
    mgr, lines = _manager_with_pool(tmp_path, count=1)
    try:
        assert mgr._pool_has_candidates() is True
        assert mgr._pool_available() is False
    finally:
        mgr.shutdown()


def test_pool_usable_count_handles_a_comma_list_of_schemes(tmp_path):
    from zcode_gateway.generator import GeneratorManager
    (tmp_path / "proxies.txt").write_text(
        "http://1.1.1.1:8080\nsocks5://2.2.2.2:1080\nsocks4://3.3.3.3:1080\n", encoding="utf-8")
    mgr = GeneratorManager(tmp_path, data_dir=tmp_path)
    try:
        mgr.set_options(proxy_types="http,socks5")
        assert mgr._proxy_type_schemes() == ("http", "socks5")
        assert mgr._pool_usable_count() == 2
        assert mgr._pool_available() is True
        mgr.set_options(proxy_types="socks")
        assert mgr._pool_usable_count() == 2
        mgr.set_options(proxy_types="all")
        assert mgr._pool_usable_count() == 3
    finally:
        mgr.shutdown()
