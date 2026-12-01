"""Offline checks for crop, clamp, and the manifest. No board and no App Bricks."""

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from collector import CameraHealth, Clock, PhotoStore


def jpeg(width, height, color=(20, 40, 60)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, format="JPEG")
    return out.getvalue()


class PhotoStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        PhotoStore.configure(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()
        PhotoStore.root = PhotoStore.ROOT
        PhotoStore._last_save_at = 0.0
        PhotoStore._lighting = "day"
        PhotoStore._last_frame = None

    def lines(self):
        path = PhotoStore.root / "manifest.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def save_cat(self, box=(10, 20, 110, 220), confidence=0.82):
        frame = jpeg(640, 480)
        return PhotoStore.save_cat(
            frame,
            {"confidence": confidence, "bounding_box_xyxy": box},
            jpeg(32, 24, (1, 2, 3)),
        )

    def test_crop_uses_preview_pixels_without_scaling(self):
        # A 416-wide box on a 640x480 preview stays 416 pixels. It is not stretched to the frame.
        cropped = PhotoStore.crop_jpeg(jpeg(640, 480), (0, 0, 416, 416))
        with Image.open(io.BytesIO(cropped)) as image:
            self.assertEqual(image.size, (416, 416))

    def test_clamp_keeps_inside_boxes_and_drops_empty_ones(self):
        self.assertEqual(PhotoStore.clamp_box((10.9, 20.2, 30.8, 40.1), 640, 480), (10, 20, 30, 40))
        self.assertEqual(PhotoStore.clamp_box((-20, -10, 50, 40), 640, 480), (0, 0, 50, 40))
        self.assertEqual(PhotoStore.clamp_box((600, 400, 800, 600), 640, 480), (600, 400, 640, 480))
        self.assertEqual(PhotoStore.clamp_box((5, 8, 1, 3), 640, 480), (1, 3, 5, 8))
        self.assertIsNone(PhotoStore.clamp_box((10, 10, 10, 40), 640, 480))
        self.assertIsNone(PhotoStore.clamp_box(None, 640, 480))

    def test_missing_frame_writes_nothing(self):
        self.assertIsNone(PhotoStore.save_cat(None, {"confidence": 0.9, "bounding_box_xyxy": (1, 1, 4, 4)}, None))
        self.assertIsNone(PhotoStore.save_negative(None))
        self.assertFalse((PhotoStore.root / "manifest.jsonl").exists())

    def test_cat_capture_is_unlabelled_and_throttled(self):
        record = self.save_cat()
        self.assertIsNotNone(record)
        self.assertIsNone(record["class"])
        self.assertEqual(record["label"], "cat")
        self.assertEqual(record["confidence"], 0.82)
        self.assertEqual(record["bbox"], [10.0, 20.0, 110.0, 220.0])
        self.assertEqual(record["lighting"], "day")
        self.assertRegex(record["timestamp"], r"(Z|[+-]\d\d:\d\d)$")
        self.assertTrue(record["files"]["full"].startswith("uncertain/"))
        self.assertTrue((PhotoStore.root / record["files"]["crop"]).is_file())
        with Image.open(PhotoStore.root / record["files"]["crop"]) as image:
            self.assertEqual(image.size, (100, 200))
        self.assertIsNone(self.save_cat())
        self.assertEqual(len(self.lines()), 1)
        self.assertIsNone(self.lines()[0]["class"])

    def test_label_requires_a_class_and_then_moves_the_crop(self):
        record = self.save_cat()
        for bad in (None, "", "skip", "cat", "unlabelled"):
            refused = PhotoStore.label_capture(record["id"], bad)
            self.assertEqual(refused.get("error"), "class required")
        self.assertEqual(len(self.lines()), 1)
        self.assertIsNone(self.lines()[0]["class"])

        PhotoStore.set_lighting("lamp")
        labelled = PhotoStore.label_capture(record["id"], "grey", "lamp")
        self.assertEqual(labelled["class"], "grey")
        self.assertEqual(labelled["lighting"], "lamp")
        self.assertFalse((PhotoStore.root / record["files"]["crop"]).exists())
        self.assertTrue((PhotoStore.root / labelled["files"]["crop"]).is_file())
        self.assertTrue(labelled["files"]["crop"].startswith("grey/"))

        summary = PhotoStore.summary()
        self.assertEqual(summary["counts"]["grey"]["lamp"], 1)
        self.assertEqual(summary["counts"]["uncertain"]["day"], 0)
        self.assertEqual(summary["labelled"], 1)
        self.assertEqual(summary["unlabelled"], 0)
        self.assertIsNone(PhotoStore.latest_unlabelled())

    def test_export_keeps_unlabelled_crops_out_of_the_training_zip(self):
        unlabelled = self.save_cat()
        PhotoStore._last_save_at = 0
        negative = PhotoStore.save_negative(jpeg(640, 480, (9, 9, 9)))
        self.assertEqual(negative["class"], "negative")
        PhotoStore._last_save_at = 0
        other = self.save_cat(box=(30, 40, 90, 140), confidence=0.7)
        PhotoStore.label_capture(other["id"], "black", "low")

        with zipfile.ZipFile(io.BytesIO(PhotoStore.export_zip(False))) as default:
            names = set(default.namelist())
            self.assertIn("manifest.jsonl", names)
            self.assertNotIn(unlabelled["files"]["crop"], names)
            self.assertNotIn(unlabelled["files"]["full"], names)
            self.assertTrue(any(name.startswith("black/") for name in names))
            self.assertTrue(any(name.startswith("negative/") for name in names))
            exported = [json.loads(line) for line in default.read("manifest.jsonl").decode().splitlines()]
        self.assertTrue(exported)
        self.assertTrue(all(row["class"] in PhotoStore.CLASSES for row in exported))
        self.assertNotIn(unlabelled["id"], {row["id"] for row in exported})

        with zipfile.ZipFile(io.BytesIO(PhotoStore.export_zip(True))) as with_uncertain:
            uncertain_names = set(with_uncertain.namelist())
            uncertain_rows = [json.loads(line) for line in with_uncertain.read("manifest.jsonl").decode().splitlines()]
        self.assertIn(unlabelled["files"]["crop"], uncertain_names)
        self.assertIn(unlabelled["id"], {row["id"] for row in uncertain_rows})

    def test_negative_stores_the_lighting_it_was_given(self):
        self.assertEqual(PhotoStore.lighting(), "day")
        self.assertEqual(PhotoStore.lighting_from({"lighting": "other"}), "other")
        self.assertEqual(PhotoStore.lighting_from({"lighting": " Other "}), "other")
        self.assertIsNone(PhotoStore.lighting_from({"lighting": "moon"}))
        self.assertIsNone(PhotoStore.lighting_from("daylight"))
        record = PhotoStore.save_negative(jpeg(32, 24, (1, 1, 1)), lighting="other")
        self.assertEqual(record["class"], "negative")
        self.assertEqual(record["lighting"], "other")
        self.assertEqual(PhotoStore.lighting(), "other")
        self.assertEqual(self.lines()[-1]["lighting"], "other")

    def test_default_auto_cooldown_is_half_a_second(self):
        self.assertEqual(PhotoStore.cooldown_s, 0.5)
        self.assertFalse(PhotoStore.auto_enabled)

    def test_pick_cat_ignores_other_classes_and_low_confidence(self):
        oven = {"confidence": 0.99, "bounding_box_xyxy": (0, 0, 8, 8)}
        low = {"confidence": 0.49, "bounding_box_xyxy": (1, 1, 5, 5)}
        mid = {"confidence": 0.6, "bounding_box_xyxy": (2, 2, 6, 6)}
        high = {"confidence": 0.91, "bounding_box_xyxy": (3, 3, 9, 9)}
        self.assertIsNone(PhotoStore.pick_cat({"oven": [oven]}, 0.5))
        self.assertIsNone(PhotoStore.pick_cat({"cat": [low], "oven": [oven]}, 0.5))
        best = PhotoStore.pick_cat({"oven": [oven], "cat": [low, mid, high]}, 0.5)
        self.assertEqual(best["confidence"], 0.91)
        edge = PhotoStore.pick_cat({"cat": [{"confidence": 0.5, "bounding_box_xyxy": (0, 0, 2, 2)}]}, 0.5)
        self.assertEqual(edge["confidence"], 0.5)

    def test_auto_cooldown_is_half_a_second(self):
        clock = {"t": 10.0}
        PhotoStore._now = lambda: clock["t"]
        PhotoStore._last_auto_at = -100
        PhotoStore.cooldown_s = 0.5
        self.assertTrue(PhotoStore.reserve_auto())
        self.assertFalse(PhotoStore.reserve_auto())
        clock["t"] = 10.49
        self.assertFalse(PhotoStore.reserve_auto())
        clock["t"] = 10.5
        self.assertTrue(PhotoStore.reserve_auto())

    def test_auto_queue_drops_when_full(self):
        self.assertTrue(PhotoStore.submit_auto(("a",)))
        self.assertTrue(PhotoStore.submit_auto(("b",)))
        self.assertFalse(PhotoStore.submit_auto(("c",)))
        self.assertEqual(PhotoStore._dropped, 1)

    def test_burst_prunes_oldest_auto_captures_and_keeps_the_manifest_consistent(self):
        PhotoStore.max_photos = 40
        PhotoStore.max_disk_mb = 0
        PhotoStore.cooldown_s = 0
        keeper = PhotoStore.save_negative(jpeg(16, 16, (9, 9, 9)), lighting="day")
        PhotoStore._last_save_at = 0
        manual = self.save_cat()
        frame = jpeg(16, 12, (4, 5, 6))
        box = {"confidence": 0.8, "bounding_box_xyxy": (1, 1, 10, 8)}
        saved = []
        for _ in range(200):
            record = PhotoStore.save_auto(frame, box)
            self.assertIsNotNone(record)
            self.assertEqual(record["source"], "auto")
            self.assertIsNone(record["class"])
            self.assertEqual(record["label"], "cat")
            saved.append(record)
        live = PhotoStore._latest_map_unlocked()
        live_auto = [record["id"] for record in saved if record["id"] in live]
        self.assertLessEqual(PhotoStore._count, 40)
        self.assertEqual(PhotoStore._count, len(live_auto))
        self.assertLess(PhotoStore._count, len(live))
        self.assertIn(keeper["id"], live)
        self.assertNotIn(manual["id"], live)
        self.assertEqual(manual["source"], "auto_candidate")
        self.assertTrue((PhotoStore.root / keeper["files"]["full"]).is_file())
        self.assertFalse((PhotoStore.root / manual["files"]["crop"]).exists())
        self.assertEqual(live_auto, [record["id"] for record in saved[-len(live_auto) :]])
        self.assertNotIn(saved[0]["id"], live)
        self.assertIn(saved[-1]["id"], live)
        self.assertFalse((PhotoStore.root / saved[0]["files"]["full"]).exists())
        self.assertFalse((PhotoStore.root / saved[0]["files"]["crop"]).exists())
        for row in live.values():
            for rel in (row.get("files") or {}).values():
                if rel:
                    self.assertTrue((PhotoStore.root / rel).is_file(), rel)
        raw = self.lines()
        self.assertGreater(len(raw), len(live))
        self.assertTrue(any(row.get("deleted") and row.get("id") == saved[0]["id"] for row in raw))
        self.assertEqual(PhotoStore._bytes, sum(live[item]["bytes"] for item in live_auto))
        with zipfile.ZipFile(io.BytesIO(PhotoStore.export_zip(False))) as archive:
            exported = [json.loads(line) for line in archive.read("manifest.jsonl").decode().splitlines()]
        exported_ids = {row["id"] for row in exported}
        self.assertIn(keeper["id"], exported_ids)
        self.assertNotIn(saved[0]["id"], exported_ids)
        self.assertNotIn(manual["id"], exported_ids)
        summary = PhotoStore.summary()
        self.assertEqual(summary["auto"]["photos"], PhotoStore._count)
        self.assertEqual(summary["auto"]["total_photos"], len(live))
        self.assertEqual(summary["auto"]["cooldown_s"], 0)
        self.assertEqual(summary["auto"]["last"]["id"], saved[-1]["id"])

    def test_disk_budget_prunes_without_rewriting_the_manifest(self):
        PhotoStore.max_photos = 0
        PhotoStore.max_disk_mb = 0.01
        frame = jpeg(32, 24, (2, 3, 4))
        box = {"confidence": 0.95, "bounding_box_xyxy": (0, 0, 8, 8)}
        first = PhotoStore.save_auto(frame, box)
        for _ in range(80):
            self.assertIsNotNone(PhotoStore.save_auto(frame, box))
        limit = int(0.05 * 1024 * 1024)
        self.assertLessEqual(PhotoStore._bytes, limit)
        self.assertNotIn(first["id"], PhotoStore._latest_map_unlocked())
        self.assertFalse((PhotoStore.root / first["files"]["full"]).exists())
        self.assertGreater(len(self.lines()), PhotoStore._count)

    def test_labelling_candidate_counts_and_is_pruned(self):
        PhotoStore.max_photos = 2
        PhotoStore.max_disk_mb = 0
        negative = PhotoStore.save_negative(jpeg(8, 8), lighting="lamp")
        saved = []
        for _ in range(3):
            PhotoStore._last_save_at = 0
            saved.append(self.save_cat())
        self.assertTrue(all(record["source"] == "auto_candidate" and record["class"] is None for record in saved))
        live = PhotoStore._latest_map_unlocked()
        self.assertNotIn(saved[0]["id"], live)
        self.assertFalse((PhotoStore.root / saved[0]["files"]["full"]).exists())
        self.assertIn(saved[-1]["id"], live)
        self.assertLessEqual(PhotoStore._count, 2)
        self.assertEqual(PhotoStore._count, sum(1 for record in saved if record["id"] in live))
        self.assertIn(negative["id"], live)
        self.assertTrue((PhotoStore.root / negative["files"]["full"]).is_file())
        self.assertEqual(PhotoStore.summary()["auto"]["candidates"], PhotoStore._count)
        self.assertGreater(PhotoStore.summary()["auto"]["total_photos"], PhotoStore._count)

    def test_labelled_candidate_leaves_the_budget_and_is_kept(self):
        PhotoStore.max_photos = 1
        PhotoStore.max_disk_mb = 0
        negative = PhotoStore.save_negative(jpeg(8, 8), lighting="day")
        PhotoStore._last_save_at = 0
        candidate = self.save_cat()
        self.assertEqual(PhotoStore._count, 1)
        labelled = PhotoStore.label_capture(candidate["id"], "grey", "day")
        self.assertEqual(labelled["class"], "grey")
        self.assertEqual(labelled["source"], "auto_candidate")
        self.assertEqual(PhotoStore._count, 0)
        PhotoStore._last_save_at = 0
        newer = self.save_cat()
        self.assertIsNotNone(newer)
        live = PhotoStore._latest_map_unlocked()
        self.assertIn(candidate["id"], live)
        self.assertTrue(live[candidate["id"]]["files"]["full"].startswith("grey/"))
        self.assertTrue((PhotoStore.root / live[candidate["id"]]["files"]["full"]).is_file())
        self.assertIn(negative["id"], live)
        self.assertIn(newer["id"], live)
        summary = PhotoStore.summary()
        self.assertEqual(summary["auto"]["photos"], 1)
        self.assertEqual(summary["auto"]["candidates"], 1)
        self.assertEqual(summary["auto"]["total_photos"], 3)

    def test_old_manual_unlabelled_cat_counts_as_a_candidate(self):
        PhotoStore.max_photos = 1
        PhotoStore.max_disk_mb = 0
        folder = PhotoStore.root / "uncertain"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "legacy-full.jpg").write_bytes(jpeg(8, 8))
        legacy = {
            "id": "legacy",
            "timestamp": "2026-11-15T18:00:00+00:00",
            "label": "cat",
            "confidence": 0.6,
            "bbox": [0, 0, 4, 4],
            "lighting": "day",
            "class": None,
            "source": "manual",
            "bytes": 20,
            "files": {"full": "uncertain/legacy-full.jpg", "crop": None, "debug": None},
        }
        (PhotoStore.root / "manifest.jsonl").write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        PhotoStore.rebuild_index()
        self.assertEqual(PhotoStore._count, 1)
        self.assertEqual(PhotoStore.summary()["auto"]["candidates"], 1)
        newer = PhotoStore.save_auto(jpeg(8, 8), {"confidence": 0.8, "bounding_box_xyxy": (0, 0, 4, 4)})
        self.assertIsNotNone(newer)
        self.assertNotIn("legacy", PhotoStore._latest_map_unlocked())
        self.assertFalse((folder / "legacy-full.jpg").exists())

    def test_camera_gap_is_logged_once_and_then_recovers(self):
        CameraHealth.start(0, "2026-11-15T19:11:30+01:00")
        CameraHealth.gap_s = 30
        self.assertEqual(CameraHealth.poll(10, "2026-11-15T19:11:40+01:00", False), [])
        down = CameraHealth.poll(30, "2026-11-15T19:12:00+01:00", False)
        self.assertTrue(any("no preview frame since 2026-11-15T19:11:30+01:00" in line for line in down))
        self.assertTrue(any("no detection result since 2026-11-15T19:11:30+01:00" in line for line in down))
        self.assertEqual(CameraHealth.poll(40, "2026-11-15T19:12:10+01:00", False), [])
        recovered = CameraHealth.poll(41, "2026-11-15T19:12:11+01:00", True)
        self.assertTrue(any("preview recovered" in line for line in recovered))
        detections = CameraHealth.note_detection(51, "2026-11-15T19:12:11+01:00")
        self.assertTrue(any("detections recovered" in line for line in detections))
        self.assertEqual(CameraHealth.snapshot()["preview"], "ok")
        self.assertEqual(CameraHealth.snapshot()["detection"], "ok")

    def test_config_file_and_env_override_defaults(self):
        path = PhotoStore.root / "config.yaml"
        path.write_text("cooldown_s: 2\nmax_photos: 12\n", encoding="utf-8")
        os_environ = __import__("os").environ
        os_environ["CAT_COOLDOWN_S"] = "0.5"
        os_environ["CAT_AUTO"] = "true"
        try:
            PhotoStore.load_config(path)
            self.assertEqual(PhotoStore.cooldown_s, 0.5)
            self.assertEqual(PhotoStore.max_photos, 12)
            self.assertTrue(PhotoStore.auto_enabled)
        finally:
            os_environ.pop("CAT_COOLDOWN_S", None)
            os_environ.pop("CAT_AUTO", None)

    def test_invalid_auto_value_does_not_change_the_mode(self):
        PhotoStore.auto_enabled = True
        for bad in ("banana", "yes", 1, 0, None, {"enabled": True}):
            self.assertIsNone(PhotoStore.parse_enabled(bad))
            self.assertEqual(PhotoStore.try_set_auto(bad), "Auto-capture needs true or false.")
            self.assertTrue(PhotoStore.auto_enabled)
        self.assertIsNone(PhotoStore.try_set_auto(False))
        self.assertFalse(PhotoStore.auto_enabled)
        self.assertIsNone(PhotoStore.try_set_auto("on"))
        self.assertTrue(PhotoStore.auto_enabled)
        self.assertIsNone(PhotoStore.try_set_auto("0"))
        self.assertFalse(PhotoStore.auto_enabled)

    def test_timestamps_use_berlin_and_still_read_utc_lines(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        berlin = ZoneInfo("Europe/Berlin")
        Clock.use("Europe/Berlin")
        Clock._override = lambda: datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc).astimezone(berlin)
        self.assertEqual(Clock.stamp(), "2026-12-01T19:30:00+01:00")
        record = PhotoStore.save_negative(jpeg(8, 8), lighting="day")
        self.assertEqual(record["timestamp"], "2026-12-01T19:30:00+01:00")
        Clock._override = lambda: datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc).astimezone(berlin)
        self.assertEqual(Clock.stamp(), "2026-07-01T14:00:00+02:00")
        old = {
            "id": "oldutc",
            "timestamp": "2026-11-15T18:00:00.123456+00:00",
            "label": "cat",
            "confidence": 0.5,
            "bbox": [0, 0, 1, 1],
            "lighting": "day",
            "class": None,
            "source": "auto",
            "bytes": 12,
            "files": {"full": "uncertain/oldutc-full.jpg", "crop": None, "debug": None},
        }
        with (PhotoStore.root / "manifest.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(old) + "\n")
        PhotoStore.rebuild_index()
        live = PhotoStore._latest_map_unlocked()
        self.assertEqual(live["oldutc"]["timestamp"], old["timestamp"])
        self.assertIn(record["id"], live)
        self.assertEqual(PhotoStore._count, 1)
        self.assertLess(
            PhotoStore._stamp_key(old["timestamp"]),
            PhotoStore._stamp_key("2026-12-01T19:30:00+01:00"),
        )

    def test_paths_cannot_escape_the_photo_root(self):
        self.assertIsNone(PhotoStore._safe_path(PhotoStore.root, "../secret.jpg"))
        self.assertIsNone(PhotoStore._safe_path(PhotoStore.root, "/etc/passwd"))
        self.assertIsNone(PhotoStore._safe_path(PhotoStore.root, "grey/../../secret.jpg"))


if __name__ == "__main__":
    unittest.main()
