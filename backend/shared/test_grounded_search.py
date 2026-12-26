"""Tests for the web-grounded search client."""
from unittest.mock import MagicMock, patch

import pytest

from backend.shared.grounded_search import (
    GroundedSearch,
    GroundingError,
    extract_json,
    make_cache_key,
    split_response,
)


def _response(text: str, sources=(), queries=("q",)) -> dict:
    content = [{"toolUse": {"name": "nova_grounding", "input": {"query": q}}} for q in queries]
    content.append({"text": text})
    content += [{"citationsContent": {"citations": [{"location": {"web": {"url": u, "domain": "x.com"}}}]}} for u in sources]
    return {"output": {"message": {"content": content}}}


class TestParsing:
    def test_extract_json_handles_fences_and_commentary(self):
        text = 'Here you go:\n```json\n{"a": 1, "b": [1, 2,],}\n```\nThanks'
        assert extract_json(text) == {"a": 1, "b": [1, 2]}

    def test_extract_json_rejects_missing_object(self):
        with pytest.raises(GroundingError):
            extract_json("no json here")

    def test_extract_json_rejects_invalid_json(self):
        with pytest.raises(GroundingError):
            extract_json("{not: valid}")

    def test_split_response_collects_text_sources_and_queries(self):
        resp = _response('{"a": 1}', sources=["https://a.com/1", "https://a.com/1", "https://b.com/2"], queries=("q1", "q2"))
        text, sources, queries = split_response(resp)
        assert text == '{"a": 1}'
        assert [s["url"] for s in sources] == ["https://a.com/1", "https://b.com/2"]
        assert queries == ["q1", "q2"]

    def test_split_response_accepts_list_style_citations(self):
        resp = {"output": {"message": {"content": [
            {"text": "{}", "citationsContent": [{"location": {"web": {"url": "https://c.com"}}}]},
        ]}}}
        _, sources, _ = split_response(resp)
        assert sources[0]["url"] == "https://c.com"
        assert sources[0]["domain"] == "c.com"

    def test_cache_key_is_deterministic_and_safe(self):
        key = make_cache_key("trains", "Chennai", "Virudhunagar", "2026-12-26")
        assert key == make_cache_key("trains", "chennai", "VIRUDHUNAGAR", "2026-12-26")
        assert "/" not in key and " " not in key


@pytest.fixture(autouse=True)
def _no_sleep():
    with patch("backend.shared.grounded_search.time.sleep"):
        yield


@pytest.fixture
def no_cache():
    with patch("backend.shared.grounded_search.read_cache", return_value=None), \
         patch("backend.shared.grounded_search.write_cache") as write:
        yield write


class TestResearch:
    def test_returns_data_sources_and_grounded_flag(self, no_cache):
        client = MagicMock()
        client.converse.return_value = _response('{"x": 1}', sources=["https://a.com"])
        result = GroundedSearch(client=client).research("t", "task", "{}", cache_key="k")
        assert result["data"] == {"x": 1}
        assert result["grounded"] is True
        assert result["sources"][0]["url"] == "https://a.com"
        assert result["from_cache"] is False
        no_cache.assert_called_once()

    def test_request_enables_nova_grounding_tool(self, no_cache):
        client = MagicMock()
        client.converse.return_value = _response("{}")
        GroundedSearch(client=client).research("t", "task", "{}")
        kwargs = client.converse.call_args.kwargs
        assert kwargs["toolConfig"] == {"tools": [{"systemTool": {"name": "nova_grounding"}}]}
        assert kwargs["modelId"].startswith("us.amazon.nova")

    def test_retries_when_model_skips_the_search(self, no_cache):
        client = MagicMock()
        client.converse.side_effect = [
            _response('{"x": 1}', queries=()),
            _response('{"x": 2}', queries=("searched",)),
        ]
        result = GroundedSearch(client=client).research("t", "task", "{}")
        assert result["data"] == {"x": 2}
        assert result["grounded"] is True
        assert "Search the web now" in client.converse.call_args.kwargs["messages"][0]["content"][0]["text"]

    def test_marks_answer_ungrounded_when_search_never_runs(self, no_cache):
        client = MagicMock()
        client.converse.return_value = _response('{"x": 1}', queries=())
        result = GroundedSearch(client=client).research("t", "task", "{}")
        assert result["grounded"] is False
        assert result["data"] == {"x": 1}

    def test_retries_invalid_json_then_succeeds(self, no_cache):
        client = MagicMock()
        client.converse.side_effect = [_response("garbage"), _response('{"ok": true}')]
        assert GroundedSearch(client=client).research("t", "task", "{}")["data"] == {"ok": True}

    def test_raises_when_every_attempt_fails_and_no_cache(self, no_cache):
        client = MagicMock()
        client.converse.return_value = _response("garbage")
        with pytest.raises(GroundingError):
            GroundedSearch(client=client).research("t", "task", "{}")

    def test_fresh_cache_skips_the_model(self):
        entry = {"data": {"cached": True}, "sources": [], "fetched_epoch": 9_999_999_999, "fetched_at": "now"}
        client = MagicMock()
        with patch("backend.shared.grounded_search.read_cache", return_value=entry):
            result = GroundedSearch(client=client).research("t", "task", "{}", cache_key="k")
        assert result["from_cache"] is True and result["stale"] is False
        client.converse.assert_not_called()

    def test_stale_cache_served_when_live_call_fails(self):
        entry = {"data": {"old": True}, "sources": [], "fetched_epoch": 1, "fetched_at": "then"}
        client = MagicMock()
        client.converse.return_value = _response("garbage")
        with patch("backend.shared.grounded_search.read_cache", return_value=entry):
            result = GroundedSearch(client=client).research("t", "task", "{}", cache_key="k", ttl_seconds=60)
        assert result["stale"] is True
        assert result["data"] == {"old": True}

    def test_circuit_breaker_wraps_the_call(self, no_cache):
        client = MagicMock()
        cb = MagicMock()
        cb.call.return_value = _response('{"x": 1}', sources=["https://a.com"])
        GroundedSearch(circuit_breaker=cb, client=client).research("t", "task", "{}")
        cb.call.assert_called_once()
        client.converse.assert_not_called()
