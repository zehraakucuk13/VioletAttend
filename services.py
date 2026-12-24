from __future__ import annotations

import shutil
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2 as cv
import numpy as np

from database import Database
from face_engine import FaceEngine


POSES = ("frontal_01", "left", "right", "up", "down", "frontal_02", "variation")


class EnrollmentManager:
    def __init__(self, face_engine: FaceEngine, database: Database, data_dir: str | Path) -> None:
        self.face_engine = face_engine
        self.database = database
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def start(self, details: dict[str, Any]) -> dict[str, Any]:
        required = ("student_number", "first_name", "last_name")
        if any(not str(details.get(field, "")).strip() for field in required):
            raise ValueError("Member ID, first name, and last name are required")
        group_id = int(details.get("group_id", 0))
        if group_id <= 0:
            raise ValueError("Select a group for this person")
        self.database.get_group(group_id)
        if not details.get("consent"):
            raise ValueError("Biometric processing consent must be confirmed")
        if self.database.student_number_exists(str(details["student_number"])):
            raise ValueError("A person with this member ID already exists")
        enrollment_id = uuid.uuid4().hex
        with self._lock:
            self._items[enrollment_id] = {
                "details": {
                    "student_number": str(details["student_number"]).strip(),
                    "first_name": str(details["first_name"]).strip(),
                    "last_name": str(details["last_name"]).strip(),
                    "email": str(details.get("email", "")).strip(),
                    "role": str(details.get("role", "Member")).strip() or "Member",
                    "jersey_number": str(details.get("jersey_number", "")).strip(),
                    "enrollment_source": "guided_camera",
                    "group_id": group_id,
                },
                "consent_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "captures": {},
                "pending_pose": None,
                "created_monotonic": time.monotonic(),
            }
        return {"enrollment_id": enrollment_id, "poses": list(POSES)}

    def capture(self, enrollment_id: str, pose: str, frame_data: str) -> dict[str, Any]:
        if pose not in POSES:
            raise ValueError("Invalid enrollment pose")
        with self._lock:
            item = self._items.get(enrollment_id)
            if item is None:
                raise ValueError("Enrollment session expired")
            if pose in item["captures"]:
                return {"accepted": True, "message": "Pose captured"}
            if pose != POSES[len(item["captures"])]:
                raise ValueError("Follow the enrollment poses in order")
            center_metrics = item["captures"].get("frontal_01", {}).get("metrics")
            baseline = dict(center_metrics) if center_metrics else None
            if baseline and "left" in item["captures"]:
                baseline["left_delta"] = (
                    item["captures"]["left"]["metrics"]["yaw"] - baseline["yaw"]
                )
            if baseline and "up" in item["captures"]:
                baseline["up_delta"] = (
                    item["captures"]["up"]["metrics"]["pitch"] - baseline["pitch"]
                )
        frame = self.face_engine.decode_data_url(frame_data)
        result = self.face_engine.capture_enrollment(frame, pose, baseline)
        with self._lock:
            item = self._items.get(enrollment_id)
            if item is None:
                raise ValueError("Enrollment session expired")
            previous_pose = item["pending_pose"]
            item["pending_pose"] = pose if result["accepted"] else None
            if result["accepted"]:
                embedding, aligned = result.pop("embedding"), result.pop("aligned")
                if previous_pose != pose:
                    result.update(accepted=False, message="Hold this pose briefly")
                elif pose not in item["captures"]:
                    item["captures"][pose] = {
                        "embedding": embedding,
                        "jpeg": self.face_engine.encode_jpeg(aligned),
                        "metrics": result["metrics"],
                    }
                    item["pending_pose"] = None
        return result

    def finish(self, enrollment_id: str) -> dict[str, Any]:
        with self._lock:
            item = self._items.get(enrollment_id)
            if item is None:
                raise ValueError("Enrollment session expired")
            missing = [pose for pose in POSES if pose not in item["captures"]]
            if missing:
                raise ValueError(f"Missing enrollment poses: {', '.join(missing)}")
            if item.get("finishing"):
                raise ValueError("The profile is already being saved")
            item["finishing"] = True
        public_id = uuid.uuid4().hex
        relative_dir = Path("faces") / public_id
        output_dir = self.data_dir / relative_dir
        try:
            output_dir.mkdir(parents=True, exist_ok=False)
            for pose in POSES:
                (output_dir / f"{pose}.jpg").write_bytes(item["captures"][pose]["jpeg"])
            profile_image = str(relative_dir / "frontal_01.jpg").replace("\\", "/")
            student = self.database.create_student(
                public_id=public_id,
                profile_image=profile_image,
                consent_at=item["consent_at"],
                templates=[
                    (pose, item["captures"][pose]["embedding"])
                    for pose in POSES
                ],
                **item["details"],
            )
        except Exception:
            shutil.rmtree(output_dir, ignore_errors=True)
            with self._lock:
                item["finishing"] = False
            raise
        with self._lock:
            self._items.pop(enrollment_id, None)
        return student

    def cancel(self, enrollment_id: str) -> None:
        with self._lock:
            self._items.pop(enrollment_id, None)


class AttendanceTracker:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._hits: dict[tuple[int, int], deque[tuple[float, float]]] = defaultdict(deque)
        self._lock = threading.RLock()

    def process(
        self,
        session_id: int,
        recognition_results: list[dict[str, Any]],
        required_confirmations: int,
        window_seconds: float,
        source: str = "camera",
        media_timestamp: float | None = None,
    ) -> list[dict[str, Any]]:
        now = time.monotonic()
        events: list[dict[str, Any]] = []
        with self._lock:
            for result in recognition_results:
                if result.get("status") != "matched":
                    continue
                student_id = int(result["student_id"])
                key = (session_id, student_id)
                hits = self._hits[key]
                hits.append((now, float(result["score"])))
                while hits and now - hits[0][0] > window_seconds:
                    hits.popleft()
                result["confirmation_count"] = min(len(hits), required_confirmations)
                result["required_confirmations"] = required_confirmations
                if len(hits) >= required_confirmations:
                    score = max(item[1] for item in hits)
                    created, record = self.database.mark_attendance(
                        session_id,
                        student_id,
                        score,
                        len(hits),
                        source=source,
                        media_timestamp=media_timestamp,
                    )
                    result["attendance_status"] = "recorded" if created else "present"
                    if created:
                        events.append({"type": "attendance_recorded", "record": record})
        return events

    def clear_session(self, session_id: int) -> None:
        with self._lock:
            for key in [key for key in self._hits if key[0] == session_id]:
                del self._hits[key]


class UnknownTracker:
    """Clusters repeated unknown faces and stores only review-quality samples."""

    def __init__(self, face_engine: FaceEngine, database: Database, data_dir: str | Path) -> None:
        self.face_engine = face_engine
        self.database = database
        self.data_dir = Path(data_dir)
        self._lock = threading.RLock()

    @staticmethod
    def _normalized_average(old: np.ndarray, old_count: int, new: np.ndarray) -> np.ndarray:
        value = old * max(1, old_count) + new
        norm = float(np.linalg.norm(value))
        return value / norm if norm else new

    @staticmethod
    def _quality(aligned: np.ndarray) -> float:
        gray = cv.cvtColor(aligned, cv.COLOR_BGR2GRAY)
        sharpness = float(cv.Laplacian(gray, cv.CV_64F).var())
        brightness = float(np.mean(gray))
        return float(
            min(1.0, sharpness / 180.0)
            * max(0.0, 1.0 - abs(brightness - 135.0) / 170.0)
        )

    def process(
        self,
        session_id: int,
        results: list[dict[str, Any]],
        source: str,
        media_timestamp: float | None,
        recognition_threshold: float,
    ) -> list[dict[str, Any]]:
        with self._lock:
            tracks = self.database.list_unknown_gallery(session_id)
            claimed: set[int] = set()
            for result in results:
                embedding = result.pop("_embedding", None)
                aligned = result.pop("_aligned", None)
                if result.get("status") != "unknown" or embedding is None or aligned is None:
                    continue
                # Borderline matches are shown as unknown in the frame but are not
                # persisted as a new person. This prevents weak views of an enrolled
                # person from filling the review queue.
                if result.get("best_student_id") and float(result.get("score", 0)) >= recognition_threshold - 0.06:
                    continue
                candidates = [
                    (float(np.dot(embedding, track["centroid"])), track)
                    for track in tracks
                    if track["id"] not in claimed
                ]
                candidates.sort(key=lambda item: item[0], reverse=True)
                if candidates and candidates[0][0] >= 0.55:
                    track = candidates[0][1]
                    old_count = int(track["hit_count"])
                    centroid = self._normalized_average(track["centroid"], old_count, embedding)
                    hit_count = old_count + 1
                    self.database.update_unknown_track(
                        track["id"], centroid, hit_count, media_timestamp
                    )
                    track["centroid"] = centroid
                    track["hit_count"] = hit_count
                else:
                    created = self.database.create_unknown_track(
                        session_id, embedding, source, media_timestamp
                    )
                    track = {
                        **created,
                        "centroid": embedding,
                        "session_id": session_id,
                    }
                    tracks.append(track)
                claimed.add(int(track["id"]))
                result["unknown_id"] = int(track["id"])
                result["label"] = f"Unknown #{track['label_index']}"

                samples = self.database.get_unknown_samples(int(track["id"]))
                if len(samples) < 3:
                    sufficiently_different = not samples or max(
                        float(np.dot(embedding, sample["embedding"])) for sample in samples
                    ) < 0.985
                    if sufficiently_different:
                        relative_dir = Path("unknown") / str(session_id) / str(track["id"])
                        output_dir = self.data_dir / relative_dir
                        output_dir.mkdir(parents=True, exist_ok=True)
                        filename = f"sample_{len(samples) + 1}.jpg"
                        (output_dir / filename).write_bytes(
                            self.face_engine.encode_jpeg(aligned, quality=94)
                        )
                        relative_path = str(relative_dir / filename).replace("\\", "/")
                        self.database.add_unknown_sample(
                            int(track["id"]),
                            relative_path,
                            embedding,
                            self._quality(aligned),
                        )
            # Never expose NumPy values to the JSON response.
            for result in results:
                result.pop("_embedding", None)
                result.pop("_aligned", None)
            return results

    def register(
        self,
        track_id: int,
        details: dict[str, Any],
        mark_present: bool,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        required = ("student_number", "first_name", "last_name")
        if any(not str(details.get(field, "")).strip() for field in required):
            raise ValueError("Member ID, first name, and last name are required")
        if not details.get("consent"):
            raise ValueError("Biometric processing consent must be confirmed")
        if self.database.student_number_exists(str(details["student_number"])):
            raise ValueError("A person with this member ID already exists")
        samples = self.database.get_unknown_samples(track_id)
        if len(samples) < 3:
            raise ValueError("At least three clear frames are required to register this identity")
        track = self.database.get_unknown_track(track_id)
        session = self.database.get_session(int(track["session_id"]))
        public_id = uuid.uuid4().hex
        relative_dir = Path("faces") / public_id
        output_dir = self.data_dir / relative_dir
        output_dir.mkdir(parents=True, exist_ok=False)
        try:
            templates: list[tuple[str, np.ndarray]] = []
            profile_image = ""
            for index, sample in enumerate(samples[:3], start=1):
                source_path = self.data_dir / sample["image_path"]
                destination = output_dir / f"video_sample_{index}.jpg"
                shutil.copy2(source_path, destination)
                templates.append((f"video_sample_{index}", sample["embedding"]))
                if index == 1:
                    profile_image = str(relative_dir / destination.name).replace("\\", "/")
            student = self.database.create_student(
                public_id=public_id,
                student_number=str(details["student_number"]),
                first_name=str(details["first_name"]),
                last_name=str(details["last_name"]),
                email=str(details.get("email", "")),
                profile_image=profile_image,
                consent_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                templates=templates,
                role=str(details.get("role", "Member")),
                jersey_number=str(details.get("jersey_number", "")),
                enrollment_source="unknown_review",
                group_id=session.get("group_id"),
            )
            record = None
            if mark_present:
                _, record = self.database.mark_attendance(
                    int(track["session_id"]),
                    int(student["id"]),
                    0.0,
                    len(templates),
                    source="unknown_review",
                    media_timestamp=track.get("media_timestamp"),
                )
            self.database.resolve_unknown(track_id, "registered")
            return student, record
        except Exception:
            shutil.rmtree(output_dir, ignore_errors=True)
            raise

    def match_existing(self, track_id: int, student_id: int) -> dict[str, Any]:
        samples = self.database.get_unknown_samples(track_id)
        track = self.database.get_unknown_track(track_id)
        session = self.database.get_session(int(track["session_id"]))
        allowed_people = self.database.list_students(session.get("group_id"))
        if not any(int(person["id"]) == student_id for person in allowed_people):
            raise ValueError("Select a person from this attendance group")
        _, record = self.database.mark_attendance(
            int(track["session_id"]),
            student_id,
            0.0,
            max(1, len(samples)),
            source="manual_unknown_match",
            media_timestamp=track.get("media_timestamp"),
        )
        self.database.resolve_unknown(track_id, "matched")
        return record

    def ignore(self, track_id: int) -> None:
        samples = self.database.get_unknown_samples(track_id)
        self.database.resolve_unknown(track_id, "ignored")
        for sample in samples:
            path = (self.data_dir / sample["image_path"]).resolve()
            try:
                path.relative_to((self.data_dir / "unknown").resolve())
                path.unlink(missing_ok=True)
            except (OSError, ValueError):
                continue

    def finalize_session(self, session_id: int, minimum_hits: int = 5) -> None:
        for track in self.database.list_unknown_gallery(session_id):
            if int(track["hit_count"]) < minimum_hits:
                self.ignore(int(track["id"]))
