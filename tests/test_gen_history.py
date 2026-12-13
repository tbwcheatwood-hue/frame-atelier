"""Persistent generation history tests. No network or model is used."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from fa.contracts import GenRequest, GenSettings
from fa.gen.base import BackendError, CancelledError, GenerationBackend, GenResult
from fa.gen.history_store import (
    GenHistoryStore,
    normalize_record,
    record_to_settings,
)
from fa.gen.queue import GenerationQueue


def _record(record_id="r1", **overrides):
    base = {
        "id": record_id,
        "mode": "t2i",
        "status": "done",
        "created": 1_700_000_000.0,
        "prompt": "storm city",
        "negative_prompt": "blur",
        "model": "sd.safetensors",
        "seed": 7,
        "steps": 24,
        "cfg": 6.5,
        "width": 768,
        "height": 512,
        "frames": 24,
        "fps": 8,
        "results": ["/tmp/out.png"],
        "error": "",
        "preview": "/tmp/out.png",
    }
    base.update(overrides)
    return base


class OkBackend(GenerationBackend):
    def generate(self, request, settings=None, progress=None, cancel=None):
        target = Path(settings.extra["output_dir"]) / "result.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"png")
        return GenResult(paths=[str(target)], metadata={"engine": "fake"}, seed=request.seed)


class BadBackend(GenerationBackend):
    def generate(self, request, settings=None, progress=None, cancel=None):
        raise BackendError("server said no")


class SlowBackend(GenerationBackend):
    def generate(self, request, settings=None, progress=None, cancel=None):
        while cancel is not None and not cancel.is_set():
            time.sleep(0.01)
        raise CancelledError("canceled")


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "generation-history.json"

    def test_round_trip_newest_first(self):
        store = GenHistoryStore(self.path)
        store.add(_record("old", created=1.0))
        store.add(_record("new", created=2.0))
        reopened = GenHistoryStore(self.path)
        records = reopened.records()
        self.assertEqual([record["id"] for record in records], ["new", "old"])
        self.assertEqual(records[0]["prompt"], "storm city")
        self.assertEqual(records[0]["seed"], 7)
        self.assertEqual(records[0]["results"], ["/tmp/out.png"])

    def test_prune_to_limit(self):
        store = GenHistoryStore(self.path, limit=3)
        for index in range(5):
            store.add(_record(f"r{index}", created=float(index)))
        records = GenHistoryStore(self.path, limit=3).records()
        self.assertEqual([record["id"] for record in records], ["r4", "r3", "r2"])

    def test_corrupt_file_falls_back_to_empty(self):
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertLogs("fa.gen.history_store", level="WARNING"):
            store = GenHistoryStore(self.path)
        self.assertEqual(store.records(), [])
        self.assertTrue(store.add(_record("after")) is not None)
        self.assertEqual([r["id"] for r in GenHistoryStore(self.path).records()], ["after"])

    def test_missing_file_is_empty_and_valid_json_is_written(self):
        store = GenHistoryStore(self.path / "nested" / "history.json")
        self.assertEqual(store.records(), [])
        store.add(_record("one"))
        payload = json.loads((self.path / "nested" / "history.json")
                             .read_text(encoding="utf-8"))
        self.assertIsInstance(payload, list)
        self.assertEqual(payload[0]["id"], "one")

    def test_atomic_write_leaves_no_temp_files(self):
        store = GenHistoryStore(self.path)
        store.add(_record("one"))
        store.add(_record("two"))
        self.assertEqual(list(self.path.parent.glob(".history-*")), [])

    def test_read_only_directory_does_not_raise(self):
        if os.geteuid() == 0:
            self.skipTest("permissions do not stop root")
        folder = Path(self.tmp.name) / "locked"
        folder.mkdir()
        os.chmod(folder, 0o500)
        self.addCleanup(os.chmod, folder, 0o700)
        store = GenHistoryStore(folder / "history.json")
        with self.assertLogs("fa.gen.history_store", level="WARNING"):
            store.add(_record("one"))
        self.assertEqual(store.records()[0]["id"], "one")

    def test_invalid_record_is_rejected(self):
        store = GenHistoryStore(self.path)
        self.assertIsNone(normalize_record({"prompt": "no id"}))
        self.assertIsNone(store.add({"prompt": "no id"}))
        self.assertEqual(store.records(), [])

    def test_record_to_settings_maps_image_and_video(self):
        image = record_to_settings(_record())
        self.assertEqual(image["mode"], "t2i")
        self.assertFalse(image["video"])
        self.assertEqual(image["prompt"], "storm city")
        self.assertEqual(image["model"], "sd.safetensors")
        self.assertEqual((image["width"], image["height"]), (768, 512))

        video = record_to_settings(_record("v1", mode="i2v", frames=48, fps=12,
                                           width=512, height=768, seed=-1))
        self.assertTrue(video["video"])
        self.assertEqual(video["mode"], "i2v")
        self.assertEqual((video["frames"], video["fps"]), (48, 12))
        self.assertEqual((video["width"], video["height"]), (512, 768))
        self.assertEqual(video["seed"], -1)

    def test_unknown_mode_defaults_to_t2i(self):
        self.assertEqual(record_to_settings(_record(mode="weird"))["mode"], "t2i")


class QueueHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "generated"
        self.store = GenHistoryStore(Path(self.tmp.name) / "history.json")

    def _wait_record(self, queue, job_id, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            queue.wait(job_id, timeout=1)
            records = self.store.records()
            if records:
                return records
            time.sleep(0.01)
        self.fail("the queue did not write a history record")

    def test_completed_job_is_saved(self):
        queue = GenerationQueue(backend_factory=lambda settings: OkBackend(settings),
                                output_dir=self.output, history_store=self.store)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(mode="t2i", prompt="harbour", seed=5),
                           GenSettings())
        records = self._wait_record(queue, job.id)
        self.assertEqual(records[0]["status"], "done")
        self.assertEqual(records[0]["prompt"], "harbour")
        self.assertEqual(records[0]["seed"], 5)
        self.assertTrue(records[0]["results"])

    def test_failed_job_is_saved_with_error(self):
        queue = GenerationQueue(backend_factory=lambda settings: BadBackend(settings),
                                output_dir=self.output, history_store=self.store)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(mode="t2v", prompt="bad"), GenSettings())
        records = self._wait_record(queue, job.id)
        self.assertEqual(records[0]["status"], "failed")
        self.assertIn("server said no", records[0]["error"])
        self.assertEqual(records[0]["mode"], "t2v")

    def test_canceled_job_is_not_saved(self):
        queue = GenerationQueue(backend_factory=lambda settings: SlowBackend(settings),
                                output_dir=self.output, history_store=self.store)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(prompt="later"), GenSettings())
        time.sleep(0.1)
        queue.cancel(job.id)
        self.assertEqual(queue.wait(job.id, 5).status, "canceled")
        time.sleep(0.05)
        self.assertEqual([record for record in self.store.records()
                          if record["id"] == job.id], [])

    def test_attach_history_returns_prior_records(self):
        self.store.add(_record("prior"))
        queue = GenerationQueue(backend_factory=lambda settings: OkBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        records = queue.attach_history(self.store)
        self.assertEqual([record["id"] for record in records], ["prior"])
        self.assertIs(queue.history_store, self.store)


if __name__ == "__main__":
    unittest.main()
