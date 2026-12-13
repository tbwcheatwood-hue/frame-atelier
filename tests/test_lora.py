"""ComfyUI LoRA discovery and graph wiring tests. No server is required."""

import json
import unittest
from unittest.mock import patch

from fa.contracts import GenRequest, GenSettings
from fa.gen.base import BackendError
from fa.gen.comfyui import ComfyUIBackend

LORAS = ["film.safetensors", "sub/ink.safetensors"]


def fake_info(status=200, names=None):
    names = LORAS if names is None else names
    payload = {"LoraLoader": {"input": {"required": {
        "lora_name": [list(names), {"tooltip": "installed"}]}}}}

    def request(url, data=None, headers=None, timeout=15, method=None):
        if "/object_info" in url:
            return status, json.dumps(payload).encode()
        return 404, b"{}"

    return request


class LoraDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.backend = ComfyUIBackend(GenSettings(host="127.0.0.1", port=8188))

    def test_parses_installed_names(self):
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            self.assertEqual(self.backend.list_loras(), LORAS)

    def test_unavailable_endpoint_returns_empty(self):
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info(status=500)):
            self.assertEqual(self.backend.list_loras(), [])
        with patch("fa.gen.comfyui.http_request",
                   side_effect=BackendError("connection refused")):
            self.assertEqual(self.backend.list_loras(), [])

    def test_unexpected_payload_returns_empty(self):
        def request(url, data=None, headers=None, timeout=15, method=None):
            return 200, b'{"LoraLoader": {"input": {}}}'

        with patch("fa.gen.comfyui.http_request", side_effect=request):
            self.assertEqual(self.backend.list_loras(), [])


class LoraGraphTests(unittest.TestCase):
    def setUp(self):
        self.settings = GenSettings(host="127.0.0.1", port=8188)
        self.backend = ComfyUIBackend(self.settings)

    def graph(self):
        return self.backend.build_graph(GenRequest(mode="t2i", prompt="x"), self.settings)

    def lora_nodes(self, graph):
        return {key: node for key, node in graph.items()
                if node.get("class_type") == "LoraLoader"}

    def test_injection_wires_checkpoint_to_model_and_clip(self):
        graph = self.graph()
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            chosen = self.backend.apply_lora(
                graph, GenRequest(mode="t2i", prompt="x", lora="film.safetensors"),
                self.settings)
        self.assertEqual(chosen, "film.safetensors")
        nodes = self.lora_nodes(graph)
        self.assertEqual(len(nodes), 1)
        lora_id, node = next(iter(nodes.items()))
        self.assertEqual(node["inputs"]["lora_name"], "film.safetensors")
        self.assertEqual(node["inputs"]["model"], ["4", 0])
        self.assertEqual(node["inputs"]["clip"], ["4", 1])
        self.assertEqual(node["inputs"]["strength_model"], 1.0)
        self.assertEqual(node["inputs"]["strength_clip"], 1.0)
        self.assertEqual(graph["3"]["inputs"]["model"], [lora_id, 0])
        self.assertEqual(graph["6"]["inputs"]["clip"], [lora_id, 1])
        self.assertEqual(graph["7"]["inputs"]["clip"], [lora_id, 1])
        self.assertEqual(graph["8"]["inputs"]["vae"], ["4", 2])

    def test_existing_loader_is_updated_not_duplicated(self):
        graph = self.graph()
        graph["10"] = {"class_type": "LoraLoader", "inputs": {
            "lora_name": "old.safetensors", "strength_model": .2,
            "strength_clip": .2, "model": ["4", 0], "clip": ["4", 1]}}
        graph["3"]["inputs"]["model"] = ["10", 0]
        graph["6"]["inputs"]["clip"] = ["10", 1]
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            self.backend.apply_lora(
                graph, GenRequest(mode="t2i", prompt="x", lora="sub/ink.safetensors",
                                  lora_strength=.65), self.settings)
        self.assertEqual(len(self.lora_nodes(graph)), 1)
        inputs = graph["10"]["inputs"]
        self.assertEqual(inputs["lora_name"], "sub/ink.safetensors")
        self.assertEqual(inputs["strength_model"], .65)
        self.assertEqual(inputs["strength_clip"], .65)
        self.assertEqual(graph["3"]["inputs"]["model"], ["10", 0])

    def test_missing_lora_lists_installed_names(self):
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            with self.assertRaises(BackendError) as raised:
                self.backend.apply_lora(
                    self.graph(), GenRequest(mode="t2i", prompt="x",
                                             lora="gone.safetensors"), self.settings)
        message = str(raised.exception)
        self.assertIn("gone.safetensors", message)
        self.assertIn("film.safetensors", message)
        self.assertIn("sub/ink.safetensors", message)

    def test_case_insensitive_match_keeps_installed_name(self):
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            chosen = self.backend.apply_lora(
                self.graph(), GenRequest(mode="t2i", prompt="x", lora="FILM.SAFETENSORS"),
                self.settings)
        self.assertEqual(chosen, "film.safetensors")

    def test_unknown_discovery_still_wires_requested_name(self):
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info(status=500)):
            chosen = self.backend.apply_lora(
                self.graph(), GenRequest(mode="t2i", prompt="x", lora="custom.safetensors"),
                self.settings)
        self.assertEqual(chosen, "custom.safetensors")

    def test_no_lora_leaves_graph_untouched(self):
        graph = self.graph()
        before = json.dumps(graph, sort_keys=True)
        with patch("fa.gen.comfyui.http_request", side_effect=AssertionError("no request")):
            self.assertIsNone(self.backend.apply_lora(graph, GenRequest(mode="t2i"), self.settings))
        self.assertEqual(json.dumps(graph, sort_keys=True), before)

    def test_missing_checkpoint_loader_is_reported(self):
        graph = self.graph()
        graph.pop("4")
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            with self.assertRaisesRegex(BackendError, "no checkpoint loader"):
                self.backend.apply_lora(
                    graph, GenRequest(mode="t2i", prompt="x", lora="film.safetensors"),
                    self.settings)

    def test_strength_defaults_and_clamps(self):
        self.assertEqual(GenRequest().lora_strength, 1.0)
        context = self.backend._context(
            GenRequest(mode="t2i", prompt="x", lora="film.safetensors",
                       lora_strength=9), self.settings, None)
        self.assertEqual(context["lora"], "film.safetensors")
        self.assertEqual(context["lora_strength"], 2.0)
        graph = self.graph()
        with patch("fa.gen.comfyui.http_request", side_effect=fake_info()):
            self.backend.apply_lora(graph, GenRequest(mode="t2i", prompt="x",
                                                      lora="film.safetensors"), self.settings)
        node = next(iter(self.lora_nodes(graph).values()))
        self.assertEqual(node["inputs"]["strength_model"], 1.0)


if __name__ == "__main__":
    unittest.main()
