from __future__ import annotations

import base64
import binascii
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

import cv2 as cv
import numpy as np


class FaceEngineError(RuntimeError):
    pass


class FaceEngine:
    def __init__(self, model_dir: str | Path) -> None:
        self.model_dir = Path(model_dir)
        self.detector_path = self.model_dir / "face_detection_yunet_2023mar.onnx"
        self.recognizer_path = self.model_dir / "face_recognition_sface_2021dec.onnx"
        self.detector = None
        self.recognizer = None
        self.error = ""
        self._lock = threading.RLock()
        self._load_models()

    @property
    def ready(self) -> bool:
        return self.detector is not None and self.recognizer is not None

    def _load_models(self) -> None:
        try:
            if not self.detector_path.exists() or self.detector_path.stat().st_size < 100_000:
                raise FileNotFoundError(f"Missing detector model: {self.detector_path.name}")
            if not self.recognizer_path.exists() or self.recognizer_path.stat().st_size < 1_000_000:
                raise FileNotFoundError(f"Missing recognition model: {self.recognizer_path.name}")
            detector_runtime_path = self._runtime_model_path(self.detector_path)
            recognizer_runtime_path = self._runtime_model_path(self.recognizer_path)
            self.detector = cv.FaceDetectorYN.create(
                str(detector_runtime_path),
                "",
                (320, 320),
                0.72,
                0.3,
                5000,
                cv.dnn.DNN_BACKEND_OPENCV,
                cv.dnn.DNN_TARGET_CPU,
            )
            self.recognizer = cv.FaceRecognizerSF.create(
                str(recognizer_runtime_path),
                "",
                cv.dnn.DNN_BACKEND_OPENCV,
                cv.dnn.DNN_TARGET_CPU,
            )
            self.error = ""
        except Exception as exc:  # model errors must be visible in the UI
            self.detector = None
            self.recognizer = None
            self.error = str(exc)

    @staticmethod
    def _runtime_model_path(source: Path) -> Path:
        """OpenCV's Windows ONNX reader may reject non-ASCII absolute paths."""
        try:
            str(source.resolve()).encode("ascii")
            return source
        except UnicodeEncodeError:
            runtime_dir = Path(tempfile.gettempdir()) / "violet_attend_models"
            runtime_dir.mkdir(parents=True, exist_ok=True)
            destination = runtime_dir / source.name
            if not destination.exists() or destination.stat().st_size != source.stat().st_size:
                shutil.copy2(source, destination)
            return destination

    @staticmethod
    def decode_data_url(value: str) -> np.ndarray:
        if not value or "," not in value:
            raise FaceEngineError("The camera frame is invalid")
        encoded = value.split(",", 1)[1]
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise FaceEngineError("The camera frame could not be decoded") from exc
        image = cv.imdecode(np.frombuffer(raw, dtype=np.uint8), cv.IMREAD_COLOR)
        if image is None:
            raise FaceEngineError("The camera frame is not a supported image")
        return image

    @staticmethod
    def encode_jpeg(image: np.ndarray, quality: int = 90) -> bytes:
        ok, buffer = cv.imencode(".jpg", image, [cv.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            raise FaceEngineError("The face image could not be saved")
        return buffer.tobytes()

    def _detect(self, frame: np.ndarray) -> np.ndarray:
        if not self.ready:
            raise FaceEngineError(self.error or "Face models are not ready")
        height, width = frame.shape[:2]
        self.detector.setInputSize((width, height))
        _, faces = self.detector.detect(frame)
        if faces is None:
            return np.empty((0, 15), dtype=np.float32)
        return faces

    @staticmethod
    def _box(face: np.ndarray, width: int, height: int) -> dict[str, int]:
        x, y, w, h = [int(round(value)) for value in face[:4]]
        return {
            "x": max(0, x),
            "y": max(0, y),
            "width": max(0, min(w, width - max(0, x))),
            "height": max(0, min(h, height - max(0, y))),
        }

    @staticmethod
    def _pose_metrics(face: np.ndarray) -> dict[str, float]:
        landmarks = np.asarray(face[4:14], dtype=np.float64).reshape(5, 2)
        eye_mid = (landmarks[0] + landmarks[1]) / 2.0
        mouth_mid = (landmarks[3] + landmarks[4]) / 2.0
        nose = landmarks[2]
        eye_distance = max(1.0, float(np.linalg.norm(landmarks[0] - landmarks[1])))
        vertical_span = max(1.0, float(mouth_mid[1] - eye_mid[1]))
        return {
            "yaw": float((nose[0] - eye_mid[0]) / eye_distance),
            "pitch": float((nose[1] - eye_mid[1]) / vertical_span),
        }

    def _feature(self, frame: np.ndarray, face: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        aligned = self.recognizer.alignCrop(frame, face)
        feature = self.recognizer.feature(aligned)
        feature = np.asarray(feature, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(feature))
        if norm > 0:
            feature = feature / norm
        return feature, aligned

    @staticmethod
    def _quality(frame: np.ndarray, aligned: np.ndarray, face: np.ndarray) -> dict[str, Any]:
        gray = cv.cvtColor(aligned, cv.COLOR_BGR2GRAY)
        brightness = float(np.mean(gray))
        sharpness = float(cv.Laplacian(gray, cv.CV_64F).var())
        height, width = frame.shape[:2]
        x, y, w, h = face[:4]
        face_ratio = float(w / max(1.0, width))
        near_edge = x < 8 or y < 8 or x + w > width - 8 or y + h > height - 8
        issues: list[str] = []
        if face_ratio < 0.16:
            issues.append("Move closer to the camera")
        if brightness < 48:
            issues.append("Increase the light on your face")
        elif brightness > 224:
            issues.append("Reduce the light facing the camera")
        if sharpness < 42:
            issues.append("Hold still so the image is sharp")
        if near_edge:
            issues.append("Move your face inside the guide")
        return {
            "brightness": round(brightness, 1),
            "sharpness": round(sharpness, 1),
            "face_ratio": round(face_ratio, 3),
            "issues": issues,
            "passed": not issues,
        }

    @staticmethod
    def validate_pose(
        expected_pose: str,
        metrics: dict[str, float],
        baseline: dict[str, float] | None,
    ) -> tuple[bool, str]:
        yaw = metrics["yaw"]
        pitch = metrics["pitch"]
        if expected_pose in {"center", "frontal_01"}:
            if abs(yaw) > 0.20:
                return False, "Face the camera directly"
            return True, "Centered"
        if baseline is None:
            return False, "Capture the centered pose first"
        yaw_delta = yaw - baseline["yaw"]
        pitch_delta = pitch - baseline["pitch"]
        if expected_pose == "frontal_02":
            aligned = abs(yaw) <= 0.20 and abs(yaw_delta) < 0.07 and abs(pitch_delta) < 0.055
            return aligned, "Face straight ahead again and hold still"
        if expected_pose == "variation":
            angled = 0.035 < abs(yaw_delta) < 0.38
            return angled, "Turn your head slightly to either side"
        # Enrollment frames use the same mirror orientation as the on-screen guide.
        left_delta = baseline.get("left_delta")
        up_delta = baseline.get("up_delta")
        tests = {
            "left": (yaw_delta < -0.085, "Turn a little further toward the left marker"),
            "right": (
                abs(yaw_delta) > 0.085 and left_delta is not None and yaw_delta * left_delta < 0,
                "Turn through the center and further toward the right marker",
            ),
            "up": (pitch_delta < -0.045, "Raise your chin a little further"),
            "down": (
                abs(pitch_delta) > 0.045 and up_delta is not None and pitch_delta * up_delta < 0,
                "Move through the center and lower your chin further",
            ),
        }
        if expected_pose not in tests:
            return False, "Unknown enrollment pose"
        passed, message = tests[expected_pose]
        return passed, "Pose aligned" if passed else message

    def capture_enrollment(
        self,
        frame: np.ndarray,
        expected_pose: str,
        baseline: dict[str, float] | None,
    ) -> dict[str, Any]:
        with self._lock:
            faces = self._detect(frame)
            if len(faces) == 0:
                return {"accepted": False, "message": "No face detected"}
            if len(faces) > 1:
                return {"accepted": False, "message": "Only one person may be visible during enrollment"}
            face = faces[0]
            feature, aligned = self._feature(frame, face)
            metrics = self._pose_metrics(face)
            quality = self._quality(frame, aligned, face)
            pose_ok, pose_message = self.validate_pose(expected_pose, metrics, baseline)
            if not quality["passed"]:
                return {
                    "accepted": False,
                    "message": quality["issues"][0],
                    "quality": quality,
                    "metrics": metrics,
                }
            if not pose_ok:
                return {
                    "accepted": False,
                    "message": pose_message,
                    "quality": quality,
                    "metrics": metrics,
                }
            return {
                "accepted": True,
                "message": "Pose captured",
                "embedding": feature,
                "aligned": aligned,
                "metrics": metrics,
                "quality": quality,
            }

    def extract_reference(self, frame: np.ndarray) -> dict[str, Any]:
        """Extract one enrollment template from a curated reference photograph."""
        with self._lock:
            faces = self._detect(frame)
            if len(faces) == 0:
                raise FaceEngineError("No face was detected in the reference image")
            # Curated images should contain one person. If a source image contains
            # background faces, the largest face is the intended subject.
            face = max(faces, key=lambda item: float(item[2] * item[3]))
            feature, aligned = self._feature(frame, face)
            gray = cv.cvtColor(aligned, cv.COLOR_BGR2GRAY)
            sharpness = float(cv.Laplacian(gray, cv.CV_64F).var())
            brightness = float(np.mean(gray))
            quality_score = min(1.0, sharpness / 180.0) * max(
                0.0, 1.0 - abs(brightness - 135.0) / 170.0
            )
            return {
                "embedding": feature,
                "aligned": aligned,
                "quality_score": round(float(quality_score), 4),
                "face_count": int(len(faces)),
            }

    def recognize(
        self,
        frame: np.ndarray,
        gallery: list[dict[str, Any]],
        threshold: float,
        margin: float,
    ) -> list[dict[str, Any]]:
        height, width = frame.shape[:2]
        results: list[dict[str, Any]] = []
        with self._lock:
            faces = self._detect(frame)
            for face in faces:
                box = self._box(face, width, height)
                try:
                    feature, aligned = self._feature(frame, face)
                except cv.error:
                    results.append({"box": box, "status": "unknown", "label": "Unknown", "score": 0.0})
                    continue
                candidates: list[tuple[float, dict[str, Any]]] = []
                for student in gallery:
                    template_scores = [float(np.dot(feature, template)) for template in student["templates"]]
                    if template_scores:
                        template_scores.sort(reverse=True)
                        score = float(np.mean(template_scores[: min(2, len(template_scores))]))
                        candidates.append((score, student))
                candidates.sort(key=lambda item: item[0], reverse=True)
                best_score = candidates[0][0] if candidates else -1.0
                second_score = candidates[1][0] if len(candidates) > 1 else -1.0
                accepted = bool(
                    candidates
                    and best_score >= threshold
                    and best_score - second_score >= margin
                )
                if accepted:
                    student = candidates[0][1]
                    results.append(
                        {
                            "box": box,
                            "status": "matched",
                            "label": student["full_name"],
                            "student_id": student["id"],
                            "student_number": student["student_number"],
                            "profile_image": student["profile_image"],
                            "score": round(best_score, 4),
                            "margin": round(best_score - second_score, 4),
                            "_embedding": feature,
                            "_aligned": aligned,
                        }
                    )
                else:
                    results.append(
                        {
                            "box": box,
                            "status": "unknown",
                            "label": "Unknown",
                            "score": round(max(0.0, best_score), 4),
                            "best_student_id": candidates[0][1]["id"] if candidates else None,
                            "margin": round(best_score - second_score, 4),
                            "_embedding": feature,
                            "_aligned": aligned,
                        }
                    )
        return results
