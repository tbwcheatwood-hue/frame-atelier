"""Audio track schema, waveform peaks and muxed exports. No network."""

from __future__ import annotations

import copy
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

from PIL import Image

from fa.audio import (audio_missing, mix_plan, mux_plan, probe_audio,
                      waveform_peaks)
from fa.model import (ProjectError, load_project, package_project, save_project,
                      validate_project)
from fa.render import export_video


def write_wav(path, seconds=1.0, rate=8000, amplitude=12000, frequency=440):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(amplitude * math.sin(2 * math.pi * frequency * i / rate)))
            for i in range(int(rate * seconds)))
        out.writeframes(frames)


def scene(image, audio=None, duration=1.0, fps=8):
    document = {
        "version": 1, "title": "Audio", "duration": duration, "fps": fps, "camera": 0,
        "layers": [dict(id="bg", name="BG", kind="image", path=str(image),
                        visible=True, opacity=1, depth=0, x=0, y=0, scale=1)],
    }
    if audio is not None:
        document["audio"] = audio
    return document


def probe_streams(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
         "-of", "json", str(path)], text=True, timeout=30)
    return json.loads(out)["streams"]


def probe_duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)], text=True, timeout=30)
    return float(out.strip())


def has_encoder(name):
    if not shutil.which("ffmpeg"):
        return False
    try:
        out = subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"],
                                      text=True, stderr=subprocess.STDOUT, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return name in out


class PeakTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)

    def test_peaks_have_values_and_bounds(self):
        path = self.directory / "tone.wav"
        write_wav(path, seconds=1.0, amplitude=12000)
        peaks = waveform_peaks(path, buckets=200)
        self.assertTrue(peaks)
        self.assertLessEqual(len(peaks), 200)
        self.assertTrue(all(0.0 <= peak <= 1.0 for peak in peaks))
        self.assertGreater(max(peaks), 0.2)
        self.assertAlmostEqual(probe_audio(path), 1.0, delta=0.15)

    def test_silence_and_missing_file(self):
        path = self.directory / "silent.wav"
        write_wav(path, seconds=0.5, amplitude=0)
        peaks = waveform_peaks(path, buckets=64)
        self.assertTrue(peaks)
        self.assertLess(max(peaks), 0.001)
        self.assertEqual(waveform_peaks(self.directory / "gone.wav", 64), [])
        self.assertIsNone(probe_audio(self.directory / "gone.wav"))

    def test_bad_bucket_count_is_clamped(self):
        path = self.directory / "tone.wav"
        write_wav(path, seconds=0.2)
        self.assertEqual(waveform_peaks(path, buckets=1), waveform_peaks(path, buckets=8))
        self.assertTrue(len(waveform_peaks(path, buckets=100000)) <= 4000)


class MuxPlanTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.track = self.directory / "tone.wav"
        write_wav(self.track)

    def test_positive_offset_delays_and_pads_to_video(self):
        plan = mux_plan({"path": str(self.track), "offset": 0.5, "volume": 0.6},
                        ".mp4", 0.0, 0.5, video_seconds=0.625)
        self.assertIsNotNone(plan)
        self.assertIn("adelay=500:all=1", plan["filter"])
        self.assertIn("apad=whole_dur=0.625000", plan["filter"])
        self.assertIn("volume=0.6000", plan["filter"])
        self.assertEqual(plan["codec_args"][:2], ["-c:a", "aac"])
        self.assertEqual(plan["input_args"][:2], ["-ss", "0.000000"])

    def test_negative_offset_seeks_into_the_track(self):
        plan = mux_plan({"path": str(self.track), "offset": -0.2, "volume": 1},
                        ".mp4", 0.1, 0.6, video_seconds=0.5)
        self.assertIsNotNone(plan)
        self.assertIn("300000", plan["input_args"][1])
        self.assertNotIn("adelay", plan["filter"])
        self.assertIn("atrim=duration=0.500000", plan["filter"])

    def test_silent_cases_return_no_plan(self):
        base = {"path": str(self.track), "offset": 0, "volume": 1}
        self.assertIsNone(mux_plan(dict(base, muted=True), ".mp4", 0, 1, 1))
        self.assertIsNone(mux_plan(base, ".gif", 0, 1, 1))
        self.assertIsNone(mux_plan(dict(base, path=str(self.directory / "gone.wav")),
                                   ".mp4", 0, 1, 1))
        self.assertIsNone(mux_plan(None, ".mp4", 0, 1, 1))
        self.assertIsNone(mux_plan(base, ".mp4", 0.5, 0.5, 0.1))


class AudioSchemaTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.image = self.directory / "plate.png"
        Image.new("RGB", (32, 18), (20, 40, 60)).save(self.image)
        self.track = self.directory / "media" / "tone.wav"
        self.track.parent.mkdir()
        write_wav(self.track, seconds=0.5)
        self.document = scene(self.image, {
            "path": str(self.track), "offset": -0.25, "volume": 0.8, "muted": False})

    def test_round_trip_saves_relative_audio_and_reloads_absolute(self):
        target = self.directory / "shot.frame.json"
        save_project(self.document, target)
        raw = json.loads(target.read_text())
        self.assertEqual(raw["audio"]["path"], "media/tone.wav")
        loaded = load_project(target)
        self.assertEqual(Path(loaded["audio"]["path"]), self.track)
        self.assertAlmostEqual(loaded["audio"]["offset"], -0.25)
        self.assertFalse(audio_missing(loaded))

    def test_legacy_document_has_no_audio(self):
        legacy = scene(self.image)
        validate_project(legacy)
        self.assertNotIn("audio", legacy)
        self.assertFalse(audio_missing(legacy))

    def test_missing_audio_file_does_not_invalidate_project(self):
        document = copy.deepcopy(self.document)
        document["audio"]["path"] = str(self.directory / "gone.wav")
        validate_project(document)
        self.assertTrue(audio_missing(document))

    def test_validation_rejects_bad_audio(self):
        cases = {
            "not an object": "tone.wav",
            "empty path": {"path": "  "},
            "bad offset": {"path": str(self.track), "offset": "soon"},
            "volume range": {"path": str(self.track), "volume": 3},
            "muted type": {"path": str(self.track), "muted": "yes"},
            "null byte": {"path": "bad\x00name.wav"},
        }
        for name, audio in cases.items():
            with self.subTest(name=name):
                document = copy.deepcopy(self.document)
                document["audio"] = audio
                with self.assertRaises(ProjectError):
                    validate_project(document)

    def test_package_copies_the_track(self):
        archive = package_project(self.document, self.directory / "bundle.zip",
                                  as_zip=True)
        extracted = self.directory / "extracted"
        with zipfile.ZipFile(archive) as zipped:
            zipped.extractall(extracted)
        document = load_project(next(extracted.glob("*.frame.json")))
        self.assertEqual(Path(document["audio"]["path"]),
                         extracted / "assets" / "tone.wav")
        self.assertTrue((extracted / "assets" / "tone.wav").is_file())


@unittest.skipUnless(shutil.which("ffprobe"), "ffprobe is required")
class MixPlanTests(unittest.TestCase):
    """The per-layer audio mix graph, checked with real clips."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.image = self.directory / "plate.png"
        Image.new("RGB", (32, 18), (20, 40, 60)).save(self.image)
        self.clip = self.directory / "sound.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=size=64x36:rate=8:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
             "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(self.clip)],
            check=True, timeout=120)
        self.silent = self.directory / "silent.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=size=64x36:rate=8:duration=1",
             "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
             str(self.silent)],
            check=True, timeout=120)

    def project(self, **changes):
        layer = dict(id="clip", name="Clip", kind="video", path=str(self.clip),
                     visible=True, opacity=1, depth=0, x=0, y=0, scale=1,
                     fps=8, loop_mode="loop", trim_in=0, trim_out=0.5,
                     audio_volume=0.5, audio_muted=False, audio_fade=0.1)
        layer.update(changes)
        return {"version": 1, "title": "Mix", "duration": 1.0, "fps": 8,
                "camera": 0, "layers": [layer]}

    def test_layer_audio_is_trimmed_faded_and_mixed(self):
        plan = mix_plan(self.project(), ".mp4", 0.0, 0.5, 0.5)
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan["inputs"]), 1)
        self.assertEqual(plan["inputs"][0][:2], ["-ss", "0.000000"])
        graph = plan["filter_complex"]
        self.assertIn("[1:a]", graph)
        self.assertIn("volume=0.5000", graph)
        self.assertIn("afade=t=in", graph)
        self.assertIn("afade=t=out", graph)
        self.assertIn("amix=inputs=1", graph)
        self.assertIn("[aout]", graph)
        self.assertEqual(plan["codec_args"][:2], ["-c:a", "aac"])
        self.assertAlmostEqual(plan["span"], 0.5)

    def test_mix_includes_the_project_track_and_layer_sound(self):
        track = self.directory / "tone.wav"
        write_wav(track)
        document = self.project()
        document["audio"] = {"path": str(track), "offset": 0.0, "volume": 0.8,
                             "muted": False}
        plan = mix_plan(document, ".mp4", 0.0, 0.5, 0.5)
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan["inputs"]), 2)
        graph = plan["filter_complex"]
        self.assertIn("[1:a]", graph)
        self.assertIn("[2:a]", graph)
        self.assertIn("amix=inputs=2", graph)
        self.assertIn("alimiter", graph)

    def test_silent_sources_return_no_plan(self):
        self.assertIsNone(mix_plan(self.project(audio_muted=True), ".mp4", 0, .5, .5))
        self.assertIsNone(mix_plan(self.project(audio_volume=0), ".mp4", 0, .5, .5))
        self.assertIsNone(mix_plan(self.project(visible=False), ".mp4", 0, .5, .5))
        self.assertIsNone(mix_plan(self.project(path=str(self.silent)),
                                   ".mp4", 0, .5, .5))
        self.assertIsNone(mix_plan(self.project(path=str(self.directory / "gone.mp4")),
                                   ".mp4", 0, .5, .5))
        self.assertIsNone(mix_plan(self.project(), ".gif", 0, .5, .5))
        self.assertIsNone(mix_plan(self.project(), ".mp4", 0.5, 0.5, 0.5))

    def test_layer_audio_outside_its_span_is_skipped(self):
        document = self.project(trim_out=0.25)
        self.assertIsNone(mix_plan(document, ".mp4", 0.4, 0.9, 0.5))
        inside = mix_plan(document, ".mp4", 0.0, 0.25, 0.25)
        self.assertIsNotNone(inside)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required")
    def test_the_graph_is_valid_for_a_real_encode(self):
        plan = mix_plan(self.project(), ".mp4", 0.0, 0.5, 0.5)
        target = self.directory / "mixed.mp4"
        args = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=navy:s=96x54:d=0.5:r=8"]
        for item in plan["inputs"]:
            args += item
        args += ["-filter_complex", plan["filter_complex"],
                 "-map", "0:v", "-map", "[aout]", *plan["codec_args"],
                 "-shortest", str(target)]
        subprocess.run(args, check=True, timeout=120)
        kinds = [stream["codec_type"] for stream in probe_streams(target)]
        self.assertEqual(kinds.count("video"), 1)
        self.assertEqual(kinds.count("audio"), 1)
        self.assertAlmostEqual(probe_duration(target), 0.5, delta=0.15)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and ffprobe are required")
class AudioExportTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.image = self.directory / "plate.png"
        Image.new("RGB", (32, 18), (205, 120, 40)).save(self.image)
        self.track = self.directory / "tone.wav"
        write_wav(self.track, seconds=1.0)
        self.project = scene(self.image, {
            "path": str(self.track), "offset": 0.0, "volume": 1.0, "muted": False})

    def export(self, name, suffix=".mp4", start=0.0, end=0.5):
        target = self.directory / (name + suffix)
        export_video(self.project, str(target), 96, 54, start=start, end=end)
        return target

    def test_range_export_has_one_audio_stream(self):
        target = self.export("range")
        streams = probe_streams(target)
        kinds = [stream["codec_type"] for stream in streams]
        self.assertEqual(kinds.count("video"), 1)
        self.assertEqual(kinds.count("audio"), 1)
        audio = next(stream for stream in streams if stream["codec_type"] == "audio")
        self.assertEqual(audio["codec_name"], "aac")
        self.assertAlmostEqual(probe_duration(target), 0.5, delta=0.1)

    def test_positive_offset_and_middle_range_stay_in_sync(self):
        self.project["audio"]["offset"] = 0.3
        target = self.export("offset", start=0.2, end=0.8)
        kinds = [stream["codec_type"] for stream in probe_streams(target)]
        self.assertIn("audio", kinds)
        self.assertAlmostEqual(probe_duration(target), 0.625, delta=0.1)

    def test_negative_offset_export(self):
        self.project["audio"]["offset"] = -0.2
        target = self.export("negative")
        kinds = [stream["codec_type"] for stream in probe_streams(target)]
        self.assertIn("audio", kinds)
        self.assertAlmostEqual(probe_duration(target), 0.5, delta=0.1)

    def test_muted_and_missing_audio_make_silent_video(self):
        self.project["audio"]["muted"] = True
        muted = self.export("muted")
        self.assertNotIn("audio", [s["codec_type"] for s in probe_streams(muted)])
        self.project["audio"] = {"path": str(self.directory / "gone.wav"),
                                 "offset": 0, "volume": 1, "muted": False}
        missing = self.export("missing")
        self.assertNotIn("audio", [s["codec_type"] for s in probe_streams(missing)])
        self.assertGreater(missing.stat().st_size, 300)

    @unittest.skipUnless(has_encoder("libopus"), "libopus is required")
    def test_webm_uses_opus(self):
        target = self.export("sound", suffix=".webm")
        audio = next(stream for stream in probe_streams(target)
                     if stream["codec_type"] == "audio")
        self.assertEqual(audio["codec_name"], "opus")
        self.assertAlmostEqual(probe_duration(target), 0.5, delta=0.15)


if __name__ == "__main__":
    unittest.main()
