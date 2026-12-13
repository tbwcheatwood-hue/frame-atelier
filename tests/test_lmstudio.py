"""Local LM Studio client and workflow tests. No live server is required."""

from __future__ import annotations

import json
import threading
import time
import unittest
from unittest.mock import patch

from fa.contracts import LLMConfig, LLMResponse
from fa.llm import prompts
from fa.llm.lmstudio import (LLMCancelled, LLMError, LMStudioClient, http_json)
from fa.llm.worker import LLMWorker


class LMStudioClientTests(unittest.TestCase):
    def test_models_native_fallback(self):
        calls = []

        def fake(url, payload=None, headers=None, timeout=15, method=None):
            calls.append(url)
            if url.endswith("/v1/models") and "/api/" not in url:
                return 404, None, b"not found"
            return 200, {"models": [{"key": "qwen"}, {"model": "llama"}]}, b""

        with patch("fa.llm.lmstudio.http_json", side_effect=fake):
            client = LMStudioClient(LLMConfig())
            self.assertEqual(client.list_models(), ["qwen", "llama"])
        self.assertTrue(any(url.endswith("/api/v1/models") for url in calls))

    def test_non_stream_chat_and_connection(self):
        def fake(url, payload=None, headers=None, timeout=15, method=None):
            if url.endswith("/v1/models"):
                return 200, {"data": [{"id": "local"}]}, b""
            return 200, {"model": "local", "choices": [{
                "message": {"content": "A stormy city"},
                "finish_reason": "stop"}], "usage": {"total_tokens": 4}}, b""

        with patch("fa.llm.lmstudio.http_json", side_effect=fake):
            client = LMStudioClient(LLMConfig(model="local", streaming=False))
            ok, message = client.test_connection()
            self.assertTrue(ok)
            self.assertIn("ready", message)
            response = client.chat([{"role": "user", "content": "storm"}])
        self.assertEqual(response.text, "A stormy city")
        self.assertEqual(response.usage["total_tokens"], 4)

    def test_streaming_and_cancellation(self):
        def stream(url, payload=None, headers=None, timeout=120):
            for text in ("A ", "stormy ", "city"):
                yield ("data: " + json.dumps(
                    {"choices": [{"delta": {"content": text}}]}) + "\n\n").encode()
            yield b"data: [DONE]\n\n"

        seen = []
        with patch("fa.llm.lmstudio.http_stream", side_effect=stream):
            client = LMStudioClient(LLMConfig(model="local", streaming=True))
            response = client.chat([{"role": "user", "content": "storm"}],
                                   progress=lambda full, chunk: seen.append(full))
        self.assertEqual(response.text, "A stormy city")
        self.assertTrue(seen)

        cancel = threading.Event()

        def cancel_stream(url, payload=None, headers=None, timeout=120):
            yield ('data: ' + json.dumps(
                {"choices": [{"delta": {"content": "one"}}]}) + "\n\n").encode()
            yield ('data: ' + json.dumps(
                {"choices": [{"delta": {"content": "two"}}]}) + "\n\n").encode()

        def progress(full, chunk):
            cancel.set()

        with patch("fa.llm.lmstudio.http_stream", side_effect=cancel_stream):
            with self.assertRaises(LLMCancelled):
                client.chat([{"role": "user", "content": "storm"}],
                            progress=progress, cancel=cancel)

    def test_load_unload_payloads(self):
        calls = []
        native = {"models": [{
            "key": "local", "loaded_instances": [
                {"id": "local-instance", "config": {"context_length": 4096}}]}]}

        def fake(url, payload=None, headers=None, timeout=15, method=None):
            calls.append((url, payload))
            if url.endswith("/api/v1/models") and payload is None:
                return 200, native, b""
            if url.endswith("/api/v1/models/load"):
                return 200, {"instance_id": "local-instance"}, b""
            return 200, {"instance_id": "local-instance"}, b""

        with patch("fa.llm.lmstudio.http_json", side_effect=fake):
            client = LMStudioClient(LLMConfig(model="local"))
            client.load_model("local", 4096)
            client.unload_model("local")
        self.assertTrue(calls[0][0].endswith("/api/v1/models/load"))
        self.assertEqual(json.loads(calls[0][1])["context_length"], 4096)
        unload = [call for call in calls if call[0].endswith("/api/v1/models/unload")]
        self.assertEqual(len(unload), 1)
        self.assertEqual(json.loads(unload[0][1]), {"instance_id": "local-instance"})

    def test_offline_and_server_error(self):
        with patch("fa.llm.lmstudio.http_json", side_effect=LLMError("offline")):
            client = LMStudioClient(LLMConfig(model="local", streaming=False))
            ok, message = client.test_connection()
            self.assertFalse(ok)
            self.assertIn("offline", message)
            with self.assertRaises(LLMError):
                client.chat([{"role": "user", "content": "x"}])

        with patch("fa.llm.lmstudio.http_json",
                   return_value=(500, None, b"bad workflow")):
            client = LMStudioClient(LLMConfig(model="local", streaming=False))
            with self.assertRaisesRegex(LLMError, "bad workflow"):
                client.chat([{"role": "user", "content": "x"}])

    def test_missing_model_is_rejected(self):
        client = LMStudioClient(LLMConfig(streaming=False))
        with self.assertRaisesRegex(LLMError, "No LM Studio model"):
            client.chat([{"role": "user", "content": "x"}])

    def test_unload_without_model_uses_loaded_instances(self):
        calls = []
        native = {"models": [
            {"key": "one", "loaded_instances": [{"id": "one:1"}]},
            {"key": "two", "loaded_instances": [{"id": "two:1"}]},
            {"key": "three", "loaded_instances": []}]}

        def fake(url, payload=None, headers=None, timeout=15, method=None):
            calls.append((url, payload))
            if url.endswith("/api/v1/models") and payload is None:
                return 200, native, b""
            return 200, {}, b""

        with patch("fa.llm.lmstudio.http_json", side_effect=fake):
            LMStudioClient(LLMConfig()).unload_model()
        unloads = [json.loads(call[1]) for call in calls
                   if call[0].endswith("/api/v1/models/unload")]
        self.assertEqual(unloads, [{"instance_id": "one:1"},
                                  {"instance_id": "two:1"}])


class StreamParsingTests(unittest.TestCase):
    def test_multiline_events_comments_and_done(self):
        def stream(url, payload=None, headers=None, timeout=120):
            yield b'data: {"choices":[{"delta":{"content":"A "}}]}\n\n'
            yield b": keepalive comment\n\n"
            yield b'data: {"choices":[{"delta":\ndata: {"content":"storm"}}]}\n\n'
            yield (b'data: {"choices":[{"delta":{"content":"!"},'
                   b'"finish_reason":"stop"}],"usage":{"total_tokens":3}}\n\n')
            yield b"data: [DONE]\n\n"

        with patch("fa.llm.lmstudio.http_stream", side_effect=stream):
            client = LMStudioClient(LLMConfig(model="local", streaming=True))
            response = client.chat([{"role": "user", "content": "storm"}])
        self.assertEqual(response.text, "A storm!")
        self.assertEqual(response.finish_reason, "stop")
        self.assertEqual(response.usage["total_tokens"], 3)

    def test_cancel_mid_stream_closes_generator(self):
        closed = []
        cancel = threading.Event()

        def stream(url, payload=None, headers=None, timeout=120):
            try:
                yield b'data: {"choices":[{"delta":{"content":"one"}}]}\n\n'
                yield b'data: {"choices":[{"delta":{"content":"two"}}]}\n\n'
            finally:
                closed.append(True)

        def progress(full, chunk):
            cancel.set()

        with patch("fa.llm.lmstudio.http_stream", side_effect=stream):
            client = LMStudioClient(LLMConfig(model="local", streaming=True))
            with self.assertRaises(LLMCancelled):
                client.chat([{"role": "user", "content": "storm"}],
                            progress=progress, cancel=cancel)
        self.assertTrue(closed)

    def test_management_failures_surface_as_llm_errors(self):
        with patch("fa.llm.lmstudio.http_json",
                   return_value=(503, None, b"unavailable")):
            client = LMStudioClient(LLMConfig(model="local"))
            with self.assertRaises(LLMError):
                client.load_model("local")
        native = {"models": [{"key": "local", "loaded_instances": [{"id": "local:1"}]}]}

        def unload_fails(url, payload=None, headers=None, timeout=15, method=None):
            if url.endswith("/api/v1/models") and payload is None:
                return 200, native, b""
            return 500, None, b"unload failed"

        with patch("fa.llm.lmstudio.http_json", side_effect=unload_fails):
            with self.assertRaisesRegex(LLMError, "unload failed"):
                LMStudioClient(LLMConfig(model="local")).unload_model("local")

    def test_timeout_becomes_clean_error(self):
        with patch("fa.llm.lmstudio.http_json", side_effect=LLMError("timed out")):
            client = LMStudioClient(LLMConfig(model="local", streaming=False))
            ok, message = client.test_connection()
            self.assertFalse(ok)
            self.assertIn("timed out", message)
            with self.assertRaises(LLMError):
                client.chat([{"role": "user", "content": "x"}])


class PromptTests(unittest.TestCase):
    def test_parse_enhancer_variants(self):
        self.assertEqual(
            prompts.parse_enhanced("POSITIVE:\nA city\nNEGATIVE:\nblur, text"),
            {"positive": "A city", "negative": "blur, text"})
        self.assertEqual(
            prompts.parse_enhanced("Prompt: A city\nNegative Prompt: blur"),
            {"positive": "A city", "negative": "blur"})
        self.assertEqual(prompts.parse_enhanced("```\nA city\n```"),
                         {"positive": "A city", "negative": ""})
        self.assertEqual(prompts.parse_enhanced("A plain city"), {
            "positive": "A plain city", "negative": ""})

    def test_title_scene_and_repo_parsers(self):
        self.assertEqual(prompts.parse_response("title_copy", "- STORM\n- SIGNAL"),
                         {"titles": ["STORM", "SIGNAL"]})
        scene = prompts.parse_response("scene_director", "- add fog\n- warm key")
        self.assertEqual(scene["suggestions"], ["add fog", "warm key"])
        self.assertTrue(scene["text"])
        repo = prompts.parse_response("repo_query",
                                      "flooded station\nneon rain\nsteel truss")
        self.assertEqual(len(repo["queries"]), 3)

    def test_summary_and_messages(self):
        project = {"title": "Stormglass", "duration": 10, "fps": 30,
                   "camera": .8, "layers": [
                       {"name": "City", "kind": "image"},
                       {"name": "Title", "kind": "text"}]}
        summary = prompts.summarize_project(project)
        self.assertIn("Stormglass", summary)
        self.assertIn("City", summary)
        messages = prompts.build_messages("prompt_enhancer",
                                          {"prompt": "storm", "mode": "video"})
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("video", messages[1]["content"])


class FakeClient:
    def __init__(self, config):
        self.config = config

    def chat(self, messages, stream=None, progress=None, cancel=None):
        for index in range(3):
            if cancel is not None and cancel.is_set():
                raise LLMCancelled("canceled")
            if progress:
                progress("chunk" * (index + 1), "chunk")
            time.sleep(.01)
        return LLMResponse(text="POSITIVE:\nA stormy city\nNEGATIVE:\nblur")

    def close(self):
        return None


class SlowClient(FakeClient):
    def chat(self, messages, stream=None, progress=None, cancel=None):
        while cancel is None or not cancel.is_set():
            time.sleep(.01)
        raise LLMCancelled("canceled")


class FailingClient(FakeClient):
    def chat(self, messages, stream=None, progress=None, cancel=None):
        raise LLMError("server said no")


class WorkerTests(unittest.TestCase):
    def test_worker_completes_and_parses(self):
        worker = LLMWorker(client_factory=lambda config: FakeClient(config))
        self.addCleanup(worker.close)
        job = worker.submit("prompt_enhancer", {"prompt": "storm", "mode": "image"})
        finished = worker.wait(job.id, 5)
        self.assertEqual(finished.status, "done")
        self.assertEqual(finished.result["positive"], "A stormy city")
        self.assertTrue(finished.text)

    def test_worker_cancellation(self):
        worker = LLMWorker(client_factory=lambda config: SlowClient(config))
        self.addCleanup(worker.close)
        job = worker.submit("title_copy", {"brief": "storm"})
        time.sleep(.05)
        self.assertTrue(worker.cancel(job.id))
        self.assertEqual(worker.wait(job.id, 5).status, "canceled")

    def test_worker_failure_does_not_kill_worker(self):
        worker = LLMWorker(client_factory=lambda config: FailingClient(config))
        self.addCleanup(worker.close)
        failed = worker.submit("repo_query", {"concept": "storm"})
        self.assertEqual(worker.wait(failed.id, 5).status, "failed")
        self.assertIn("server said no", worker.get(failed.id).error)


if __name__ == "__main__":
    unittest.main()
