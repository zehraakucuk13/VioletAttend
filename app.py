from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import cv2 as cv
import numpy as np

from attendance_export import build_export
from database import Database
from face_engine import FaceEngine, FaceEngineError
from gallery_importer import import_demo_gallery
from services import AttendanceTracker, EnrollmentManager, UnknownTracker


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
DATA_DIR = ROOT / "data"
MODEL_DIR = ROOT / "models"
DEMO_VIDEO_PATH = ROOT / "volleyball_team_demo.mp4"

database = Database(DATA_DIR / "attendance.db")
face_engine = FaceEngine(MODEL_DIR)


def load_demo() -> dict[str, Any]:
    report = import_demo_gallery(ROOT / "demo_volleyball_gallery", database, face_engine, DATA_DIR)
    if report.get("group_id") and DEMO_VIDEO_PATH.is_file():
        database.create_media_asset(
            group_id=int(report["group_id"]),
            kind="video",
            name="Volleyball Team Demonstration",
            storage_path="builtin:volleyball_team_demo.mp4",
            mime_type="video/mp4",
            size_bytes=DEMO_VIDEO_PATH.stat().st_size,
            is_builtin=True,
            public_id="builtin-volleyball-team-demo",
        )
    return report


gallery_import_report = load_demo()
enrollments = EnrollmentManager(face_engine, database, DATA_DIR)
attendance_tracker = AttendanceTracker(database)
unknown_tracker = UnknownTracker(face_engine, database, DATA_DIR)
mutation_lock = threading.RLock()


def reset_application() -> list[str]:
    global enrollments, attendance_tracker, gallery_import_report
    database.reset()
    enrollments = EnrollmentManager(face_engine, database, DATA_DIR)
    attendance_tracker = AttendanceTracker(database)
    demo_ids = {
        person["public_id"] for person in database.list_students()
        if person["enrollment_source"] == "curated_public_demo"
    }
    warnings = []
    for folder_name in ("faces", "unknown", "library"):
        directory = DATA_DIR.resolve() / folder_name
        if directory.resolve() != directory:
            warnings.append(f"Skipped redirected {folder_name} folder")
            continue
        if not directory.is_dir():
            continue
        for child in directory.iterdir():
            if folder_name == "faces" and child.name in demo_ids:
                continue
            try:
                if child.resolve() != child:
                    warnings.append(f"Skipped redirected entry in {folder_name}")
                elif child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            except OSError:
                warnings.append(f"Could not remove an entry in {folder_name}")
    gallery_import_report = load_demo()
    return warnings + gallery_import_report["errors"]


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class AppHandler(BaseHTTPRequestHandler):
    server_version = "VioletAttend/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format_string: str, *args: Any) -> None:
        print(f"[{self.log_date_time_string()}] {format_string % args}")

    def _send_bytes(
        self,
        payload: bytes,
        status: int = HTTPStatus.OK,
        content_type: str = "application/octet-stream",
        extra_headers: dict[str, str] | None = None,
        *,
        cache_control: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if cache_control is None:
            cache_control = "no-store" if content_type.startswith("application/json") else "public, max-age=300"
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        self._send_bytes(
            json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            status,
            "application/json; charset=utf-8",
        )

    def _read_json(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", "0"))
        if content_length <= 0:
            return {}
        if content_length > 8 * 1024 * 1024:
            raise ValueError("Request is too large")
        raw = self.rfile.read(content_length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Request body must be valid JSON") from exc
        if not isinstance(value, dict):
            raise ValueError("Request body must be a JSON object")
        return value

    def _upload_media(self) -> None:
        group_id = int(self.headers.get("X-Group-Id", "0"))
        kind = self.headers.get("X-Media-Kind", "").strip().lower()
        if group_id <= 0 or kind not in {"video", "photo"}:
            raise ValueError("A valid group and media kind are required")
        database.get_group(group_id)
        content_length = int(self.headers.get("Content-Length", "0"))
        limit = 250 * 1024 * 1024 if kind == "video" else 25 * 1024 * 1024
        if content_length <= 0:
            raise ValueError("The selected media file is empty")
        if content_length > limit:
            raise ValueError(
                "Videos must be smaller than 250 MB"
                if kind == "video"
                else "Photos must be smaller than 25 MB"
            )
        mime_type = self.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0]
        extensions = {
            "video/mp4": ".mp4",
            "video/webm": ".webm",
            "video/quicktime": ".mov",
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
        }
        allowed_prefix = "video/" if kind == "video" else "image/"
        if not mime_type.startswith(allowed_prefix):
            raise ValueError(f"Select a supported {kind} file")
        raw_name = unquote(self.headers.get("X-File-Name", f"Saved {kind}"))
        clean_name = Path(raw_name).name.strip() or f"Saved {kind}"
        suffix = extensions.get(mime_type, Path(clean_name).suffix.lower())
        if suffix not in {".mp4", ".webm", ".mov", ".jpg", ".jpeg", ".png", ".webp"}:
            raise ValueError(f"Unsupported {kind} file format")
        relative_path = Path("library") / str(group_id) / f"{uuid.uuid4().hex}{suffix}"
        destination = DATA_DIR / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        remaining = content_length
        try:
            with destination.open("wb") as handle:
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("The media upload ended unexpectedly")
                    handle.write(chunk)
                    remaining -= len(chunk)
            if kind == "photo":
                image = cv.imdecode(np.fromfile(destination, dtype=np.uint8), cv.IMREAD_COLOR)
                if image is None:
                    raise ValueError("The uploaded photo could not be decoded")
            asset = database.create_media_asset(
                group_id=group_id,
                kind=kind,
                name=Path(clean_name).stem,
                storage_path=str(relative_path).replace("\\", "/"),
                mime_type=mime_type,
                size_bytes=content_length,
            )
            self._send_json({"media": asset}, HTTPStatus.CREATED)
        except Exception:
            destination.unlink(missing_ok=True)
            raise

    @staticmethod
    def _media_file(asset: dict[str, Any]) -> Path:
        storage_path = str(asset["storage_path"])
        if storage_path == "builtin:volleyball_team_demo.mp4":
            return DEMO_VIDEO_PATH
        candidate = (DATA_DIR / storage_path).resolve()
        try:
            candidate.relative_to((DATA_DIR / "library").resolve())
        except ValueError as exc:
            raise ValueError("Saved media path is invalid") from exc
        return candidate

    @staticmethod
    def _safe_file(root: Path, requested: str) -> Path | None:
        try:
            candidate = (root / requested.lstrip("/")).resolve()
            candidate.relative_to(root.resolve())
            return candidate if candidate.is_file() else None
        except (ValueError, OSError):
            return None

    def _serve_file(self, root: Path, relative_path: str) -> None:
        file_path = self._safe_file(root, relative_path)
        if file_path is None:
            self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
            return
        frontend_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }
        frontend_type = frontend_types.get(file_path.suffix.lower()) if root == STATIC_DIR else None
        content_type = frontend_type or mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        self._send_bytes(
            file_path.read_bytes(),
            content_type=content_type,
            cache_control="no-store" if frontend_type else None,
        )

    def _serve_video(self, file_path: Path, content_type: str = "video/mp4") -> None:
        if not file_path.is_file():
            self._send_json({"error": "Video not found"}, HTTPStatus.NOT_FOUND)
            return
        size = file_path.stat().st_size
        range_header = self.headers.get("Range", "")
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match:
            self._send_bytes(
                file_path.read_bytes(),
                content_type=content_type,
                extra_headers={"Accept-Ranges": "bytes"},
            )
            return
        raw_start, raw_end = match.groups()
        if not raw_start and not raw_end:
            raise ValueError("Invalid video byte range")
        if raw_start:
            start = int(raw_start)
            end = min(size - 1, int(raw_end) if raw_end else size - 1)
        else:
            suffix_length = min(size, int(raw_end))
            start = size - suffix_length
            end = size - 1
        if start < 0 or start >= size or end < start:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length = end - start + 1
        with file_path.open("rb") as handle:
            handle.seek(start)
            payload = handle.read(length)
        self._send_bytes(
            payload,
            status=HTTPStatus.PARTIAL_CONTENT,
            content_type=content_type,
            extra_headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{size}",
            },
        )

    def _handle_error(self, exc: Exception) -> None:
        if isinstance(exc, (ValueError, FaceEngineError)):
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        else:
            print(f"Unhandled request error: {exc!r}")
            self._send_json(
                {"error": "The application could not complete this request"},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/health":
                self._send_json(
                    {
                        "status": "ready" if face_engine.ready else "setup_required",
                        "face_models_ready": face_engine.ready,
                        "model_error": face_engine.error,
                        "opencv_version": cv.__version__,
                        "demo_gallery": gallery_import_report,
                    }
                )
                return
            if path == "/api/dashboard":
                self._send_json(database.dashboard())
                return
            if path == "/api/groups":
                self._send_json({"groups": database.list_groups()})
                return
            if path == "/api/students":
                query = parse_qs(parsed.query)
                group_id = int(query["group_id"][0]) if query.get("group_id") else None
                self._send_json({"students": database.list_students(group_id)})
                return
            if path == "/api/media":
                query = parse_qs(parsed.query)
                group_id = int(query.get("group_id", ["0"])[0])
                if group_id <= 0:
                    raise ValueError("Select a group to view saved media")
                kind = query.get("kind", [None])[0]
                self._send_json({"media": database.list_media_assets(group_id, kind)})
                return
            if path == "/api/sessions":
                self._send_json({"sessions": database.list_sessions()})
                return
            if path == "/api/settings":
                self._send_json(database.get_settings())
                return
            unknown_match = re.fullmatch(r"/api/sessions/(\d+)/unknowns", path)
            if unknown_match:
                self._send_json(
                    {"unknowns": database.list_unknowns(int(unknown_match.group(1)))}
                )
                return
            attendance_match = re.fullmatch(r"/api/sessions/(\d+)/attendance", path)
            if attendance_match:
                session_id = int(attendance_match.group(1))
                self._send_json(
                    {
                        "session": database.get_session(session_id),
                        "attendance": database.list_attendance(session_id),
                        "results": database.session_results(session_id),
                    }
                )
                return
            export_match = re.fullmatch(r"/api/sessions/(\d+)/export", path)
            if export_match:
                format_name = parse_qs(parsed.query).get("format", ["csv"])[0]
                self._export_attendance(int(export_match.group(1)), format_name)
                return
            if path.startswith("/media/"):
                self._serve_file(DATA_DIR, path.removeprefix("/media/"))
                return
            library_match = re.fullmatch(r"/library/(\d+)", path)
            if library_match:
                asset = database.get_media_asset(int(library_match.group(1)))
                media_path = self._media_file(asset)
                if asset["kind"] == "video":
                    self._serve_video(media_path, asset["mime_type"])
                else:
                    if not media_path.is_file():
                        raise ValueError("Saved photo file is missing")
                    self._send_bytes(media_path.read_bytes(), content_type=asset["mime_type"])
                return
            if path == "/demo/volleyball_team_demo.mp4":
                self._serve_video(DEMO_VIDEO_PATH)
                return
            if path == "/" or not path.startswith("/api/"):
                requested = "index.html" if path == "/" else path.lstrip("/")
                file_path = self._safe_file(STATIC_DIR, requested)
                if file_path is None and "." not in Path(requested).name:
                    requested = "index.html"
                self._serve_file(STATIC_DIR, requested)
                return
            self._send_json({"error": "Endpoint not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._handle_error(exc)

    def do_POST(self) -> None:  # noqa: N802
        with mutation_lock:
            self._post()

    def _post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/media/upload":
                self._upload_media()
                return
            body = self._read_json()
            if path == "/api/reset":
                if self.headers.get_content_type() != "application/json" or body.get("confirm") != "RESET":
                    raise ValueError("Reset confirmation is required")
                self._send_json({"reset": True, "warnings": reset_application()})
                return
            correction = re.fullmatch(r"/api/sessions/(\d+)/attendance/correct", path)
            if correction:
                database.correct_attendance(
                    int(correction.group(1)), int(body.get("student_id", 0)), body.get("status", "")
                )
                self._send_json({"updated": True})
                return
            if path == "/api/groups":
                group = database.create_group(
                    str(body.get("name", "")), str(body.get("description", ""))
                )
                self._send_json({"group": group}, HTTPStatus.CREATED)
                return
            if path == "/api/enrollment/start":
                if not face_engine.ready:
                    raise ValueError(face_engine.error or "Face models are not ready")
                self._send_json(enrollments.start(body), HTTPStatus.CREATED)
                return
            if path == "/api/enrollment/capture":
                result = enrollments.capture(
                    str(body.get("enrollment_id", "")),
                    str(body.get("pose", "")),
                    str(body.get("frame", "")),
                )
                self._send_json(result)
                return
            if path == "/api/enrollment/finish":
                student = enrollments.finish(str(body.get("enrollment_id", "")))
                self._send_json({"student": student}, HTTPStatus.CREATED)
                return
            if path == "/api/enrollment/cancel":
                enrollments.cancel(str(body.get("enrollment_id", "")))
                self._send_json({"cancelled": True})
                return
            if path == "/api/sessions":
                title = str(body.get("title", "")).strip()
                session_date = str(body.get("session_date", "")).strip()
                group_id = int(body.get("group_id", 0))
                if not title or not session_date or group_id <= 0:
                    raise ValueError("Group, session title, and date are required")
                database.get_group(group_id)
                session = database.create_session(
                    title=title,
                    course_code=str(body.get("course_code", "")),
                    room=str(body.get("room", "")),
                    session_date=session_date,
                    group_id=group_id,
                )
                self._send_json({"session": session}, HTTPStatus.CREATED)
                return
            status_match = re.fullmatch(r"/api/sessions/(\d+)/(start|stop)", path)
            if status_match:
                session_id = int(status_match.group(1))
                status = "live" if status_match.group(2) == "start" else "completed"
                session = database.set_session_status(session_id, status)
                if status == "completed":
                    attendance_tracker.clear_session(session_id)
                    unknown_tracker.finalize_session(session_id)
                self._send_json({
                    "session": session,
                    "results": database.session_results(session_id),
                    "attendance": database.list_attendance(session_id),
                })
                return
            if path == "/api/recognize":
                self._recognize(body)
                return
            unknown_action = re.fullmatch(
                r"/api/unknowns/(\d+)/(ignore|match)", path
            )
            if unknown_action:
                track_id = int(unknown_action.group(1))
                action = unknown_action.group(2)
                if action == "ignore":
                    unknown_tracker.ignore(track_id)
                    self._send_json({"ignored": True})
                else:
                    student_id = int(body.get("student_id", 0))
                    if student_id <= 0:
                        raise ValueError("Select an enrolled person")
                    record = unknown_tracker.match_existing(track_id, student_id)
                    self._send_json({"record": record})
                return
            if path == "/api/settings":
                self._send_json(database.update_settings(body))
                return
            self._send_json({"error": "Endpoint not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._handle_error(exc)

    def do_DELETE(self) -> None:  # noqa: N802
        with mutation_lock:
            self._delete()

    def _delete(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            group_match = re.fullmatch(r"/api/groups/(\d+)", path)
            if group_match:
                group_id = int(group_match.group(1))
                assets = [
                    database.get_media_asset(item["id"])
                    for item in database.list_media_assets(group_id)
                ]
                database.delete_group(group_id)
                for asset in assets:
                    if not asset["is_builtin"]:
                        try:
                            self._media_file(asset).unlink(missing_ok=True)
                        except (OSError, ValueError):
                            pass
                self._send_json({"deleted": True})
                return
            media_match = re.fullmatch(r"/api/media/(\d+)", path)
            if media_match:
                asset = database.delete_media_asset(int(media_match.group(1)))
                try:
                    self._media_file(asset).unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
                self._send_json({"deleted": True})
                return
            student_match = re.fullmatch(r"/api/students/(\d+)", path)
            if student_match:
                profile_path = database.delete_student(int(student_match.group(1)))
                if profile_path:
                    folder = (DATA_DIR / profile_path).parent.resolve()
                    try:
                        folder.relative_to((DATA_DIR / "faces").resolve())
                        shutil.rmtree(folder, ignore_errors=True)
                    except ValueError:
                        pass
                self._send_json({"deleted": True})
                return
            session_match = re.fullmatch(r"/api/sessions/(\d+)", path)
            if session_match:
                session_id = int(session_match.group(1))
                database.delete_session(session_id)
                attendance_tracker.clear_session(session_id)
                unknown_dir = (DATA_DIR / "unknown" / str(session_id)).resolve()
                try:
                    unknown_dir.relative_to((DATA_DIR / "unknown").resolve())
                    shutil.rmtree(unknown_dir, ignore_errors=True)
                except ValueError:
                    pass
                self._send_json({"deleted": True})
                return
            self._send_json({"error": "Endpoint not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._handle_error(exc)

    def _recognize(self, body: dict[str, Any]) -> None:
        if not face_engine.ready:
            raise ValueError(face_engine.error or "Face models are not ready")
        session_id = int(body.get("session_id", 0))
        session = database.get_session(session_id)
        if session["status"] != "live":
            raise ValueError("Start the attendance session before recognition")
        group_id = session.get("group_id")
        if not group_id:
            raise ValueError("This attendance session is not assigned to a group")
        member_ids = database.session_member_ids(session_id)
        gallery = [person for person in database.get_template_gallery(int(group_id)) if person["id"] in member_ids]
        if not gallery:
            raise ValueError("Add at least one person to this group before starting recognition")
        settings = database.get_settings()
        source = str(body.get("source", "camera")).strip().lower()
        if source not in {"camera", "video", "photo"}:
            raise ValueError("Invalid attendance source")
        raw_media_timestamp = body.get("media_timestamp")
        media_timestamp = (
            max(0.0, float(raw_media_timestamp))
            if raw_media_timestamp not in {None, ""}
            else None
        )
        frame = face_engine.decode_data_url(str(body.get("frame", "")))
        results = face_engine.recognize(
            frame,
            gallery,
            float(settings["recognition_threshold"]),
            float(settings["recognition_margin"]),
        )
        required_confirmations = (
            1 if source == "photo" else int(settings["required_confirmations"])
        )
        events = attendance_tracker.process(
            session_id,
            results,
            required_confirmations,
            float(settings["confirmation_window_seconds"]),
            source=source,
            media_timestamp=media_timestamp,
        )
        results = unknown_tracker.process(
            session_id,
            results,
            source,
            media_timestamp,
            float(settings["recognition_threshold"]),
        )
        self._send_json(
            {
                "faces": results,
                "events": events,
                "attendance": database.list_attendance(session_id),
            }
        )

    def _export_attendance(self, session_id: int, format_name: str) -> None:
        session = database.get_session(session_id)
        records = database.session_results(session_id)
        try:
            payload, content_type = build_export(format_name, session, records)
        except ModuleNotFoundError as exc:
            raise ValueError("Install the export dependencies with python -m pip install -r requirements.txt") from exc
        filename = re.sub(r"[^A-Za-z0-9_-]+", "_", session["title"]).strip("_") or "attendance"
        self._send_bytes(
            payload,
            content_type=content_type,
            extra_headers={"Content-Disposition": f'attachment; filename="{filename}.{format_name}"'},
            cache_control="no-store",
        )


def run() -> None:
    host = os.environ.get("VIOLET_ATTEND_HOST", "127.0.0.1")
    port = int(os.environ.get("VIOLET_ATTEND_PORT", "8765"))
    server = QuietThreadingHTTPServer((host, port), AppHandler)
    print("Violet Attend is running")
    print(f"Open http://{host}:{port}")
    if not face_engine.ready:
        print(f"Face engine setup required: {face_engine.error}")
    if os.environ.get("VIOLET_ATTEND_OPEN_BROWSER") == "1":
        threading.Timer(1.0, lambda: webbrowser.open(f"http://{host}:{port}")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    run()
