from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from database import Database
from face_engine import FaceEngine


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "test.db")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_student_session_and_attendance_round_trip(self) -> None:
        embedding = np.linspace(-1, 1, 128, dtype=np.float32)
        embedding /= np.linalg.norm(embedding)
        student = self.database.create_student(
            public_id="student-profile-1",
            student_number="23118080700",
            first_name="Fatma",
            last_name="Kucuk",
            email="",
            profile_image="faces/student-profile-1/center.jpg",
            consent_at="2026-12-19T10:00:00+03:00",
            templates=[("center", embedding), ("left", embedding)],
        )
        self.assertEqual(student["student_number"], "23118080700")
        self.assertEqual(len(self.database.get_template_gallery()[0]["templates"]), 2)

        session = self.database.create_session(
            title="Image Processing", course_code="CENG312", room="Lab", session_date="2026-12-19"
        )
        self.database.set_session_status(session["id"], "live")
        created, record = self.database.mark_attendance(
            session["id"],
            student["id"],
            0.68,
            3,
            source="video",
            media_timestamp=4.25,
        )
        self.assertTrue(created)
        self.assertEqual(record["student_id"], student["id"])
        self.assertEqual(record["source"], "video")
        self.assertEqual(record["media_timestamp"], 4.25)
        self.assertEqual(len(self.database.list_attendance(session["id"])), 1)

    def test_confirmed_unknowns_require_five_sightings(self) -> None:
        session = self.database.create_session(
            title="Unknown review", course_code="CENG471", room="Lab", session_date="2026-12-21"
        )
        embedding = np.ones(128, dtype=np.float32)
        embedding /= np.linalg.norm(embedding)
        track = self.database.create_unknown_track(
            session["id"], embedding, "video", 1.0
        )
        self.assertEqual(self.database.list_unknowns(session["id"]), [])
        self.database.update_unknown_track(track["id"], embedding, 5, 2.0)
        unknowns = self.database.list_unknowns(session["id"])
        self.assertEqual(len(unknowns), 1)
        self.assertEqual(unknowns[0]["label"], "Unknown #1")

    def test_settings_are_validated(self) -> None:
        settings = self.database.update_settings(
            {"recognition_threshold": 5, "required_confirmations": 0, "unknown": 1}
        )
        self.assertEqual(settings["recognition_threshold"], 0.9)
        self.assertEqual(settings["required_confirmations"], 1)
        self.assertNotIn("unknown", settings)

    def test_group_session_and_media_library_lifecycle(self) -> None:
        group = self.database.create_group("Event Crew", "Reusable event team")
        self.assertEqual(self.database.list_groups()[0]["people_count"], 0)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.database.create_group("event crew")

        media = self.database.create_media_asset(
            group_id=group["id"],
            kind="photo",
            name="Arrival photo",
            storage_path="library/test/photo.jpg",
            mime_type="image/jpeg",
            size_bytes=128,
        )
        self.assertEqual(self.database.list_media_assets(group["id"], "photo")[0]["id"], media["id"])

        session = self.database.create_session(
            title="Morning arrival",
            course_code="EVENT-A",
            room="Main entrance",
            session_date="2026-12-22",
            group_id=group["id"],
        )
        self.assertEqual(session["group_name"], "Event Crew")
        with self.assertRaisesRegex(ValueError, "people and attendance sessions"):
            self.database.delete_group(group["id"])

        self.database.delete_session(session["id"])
        self.database.delete_media_asset(media["id"])
        self.database.delete_group(group["id"])
        self.assertEqual(self.database.list_groups(), [])


class PoseValidationTests(unittest.TestCase):
    def test_opposite_pose_pairs_are_required(self) -> None:
        baseline = {"yaw": 0.0, "pitch": 0.5}
        self.assertTrue(FaceEngine.validate_pose("left", {"yaw": -0.2, "pitch": 0.5}, baseline)[0])
        baseline["left_delta"] = -0.2
        self.assertFalse(FaceEngine.validate_pose("right", {"yaw": -0.16, "pitch": 0.5}, baseline)[0])
        self.assertTrue(FaceEngine.validate_pose("right", {"yaw": 0.16, "pitch": 0.5}, baseline)[0])
        self.assertTrue(FaceEngine.validate_pose("up", {"yaw": 0.0, "pitch": 0.4}, baseline)[0])
        baseline["up_delta"] = -0.1
        self.assertTrue(FaceEngine.validate_pose("down", {"yaw": 0.0, "pitch": 0.62}, baseline)[0])


if __name__ == "__main__":
    unittest.main()
