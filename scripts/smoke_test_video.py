from __future__ import annotations

import base64
import json
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen

import cv2 as cv
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://127.0.0.1:8765"


def request_json(path: str, method: str = "GET", body: dict | None = None) -> dict:
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(
        BASE_URL + path,
        data=payload,
        method=method,
        headers={"Content-Type": "application/json"} if payload else {},
    )
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def frame_data_url(frame) -> str:
    height, width = frame.shape[:2]
    if width > 960:
        scale = 960 / width
        frame = cv.resize(frame, (960, round(height * scale)), interpolation=cv.INTER_AREA)
    ok, encoded = cv.imencode(".jpg", frame, [cv.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise RuntimeError("Could not encode video frame")
    return "data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii")


def main() -> None:
    groups = request_json("/api/groups")["groups"]
    demo_group = next((group for group in groups if group.get("is_demo")), None)
    if demo_group is None:
        raise SystemExit("The included Volleyball Team group is unavailable")
    created = request_json(
        "/api/sessions",
        "POST",
        {
            "title": "Automated recorded-video smoke test",
            "course_code": "CENG471",
            "room": "Local test",
            "session_date": date.today().isoformat(),
            "group_id": demo_group["id"],
        },
    )
    session_id = int(created["session"]["id"])
    try:
        request_json(f"/api/sessions/{session_id}/start", "POST", {})
        capture = cv.VideoCapture(str(ROOT / "volleyball_team_demo.mp4"))
        fps = capture.get(cv.CAP_PROP_FPS)
        frame_count = int(capture.get(cv.CAP_PROP_FRAME_COUNT))
        step = max(1, round(fps / 3))
        processed = 0
        for frame_index in range(0, frame_count, step):
            capture.set(cv.CAP_PROP_POS_FRAMES, frame_index)
            ok, frame = capture.read()
            if not ok:
                continue
            request_json(
                "/api/recognize",
                "POST",
                {
                    "session_id": session_id,
                    "source": "video",
                    "media_timestamp": frame_index / fps,
                    "frame": frame_data_url(frame),
                },
            )
            processed += 1
        capture.release()
        request_json(f"/api/sessions/{session_id}/stop", "POST", {})
        result = request_json(f"/api/sessions/{session_id}/attendance")
        names = sorted(record["full_name"] for record in result["attendance"])
        unknowns = request_json(f"/api/sessions/{session_id}/unknowns")["unknowns"]
        print(f"Processed frames: {processed}")
        print(f"Attendance records: {len(names)}")
        print("Recognized: " + ", ".join(names))
        print(f"Confirmed unknown identities: {len(unknowns)}")
        if unknowns:
            import sqlite3

            connection = sqlite3.connect(ROOT / "data" / "attendance.db")
            connection.row_factory = sqlite3.Row
            templates: dict[int, list[np.ndarray]] = {}
            names_by_id: dict[int, str] = {}
            for row in connection.execute(
                """
                SELECT s.id, s.first_name, s.last_name, ft.embedding
                FROM students s JOIN face_templates ft ON ft.student_id = s.id
                """
            ):
                templates.setdefault(row["id"], []).append(
                    np.frombuffer(row["embedding"], dtype=np.float32)
                )
                names_by_id[row["id"]] = f"{row['first_name']} {row['last_name']}"
            for row in connection.execute(
                "SELECT label_index, centroid, hit_count FROM unknown_tracks WHERE session_id = ? AND status = 'pending'",
                (session_id,),
            ):
                centroid = np.frombuffer(row["centroid"], dtype=np.float32)
                candidates = []
                for person_id, person_templates in templates.items():
                    scores = sorted(
                        (float(np.dot(centroid, item)) for item in person_templates),
                        reverse=True,
                    )
                    candidates.append((float(np.mean(scores[:2])), names_by_id[person_id]))
                score, name = max(candidates)
                print(
                    f"  Unknown #{row['label_index']}: {row['hit_count']} hits, "
                    f"nearest {name} at {score:.3f}"
                )
            connection.close()
        if len(names) != 16:
            raise SystemExit(f"Expected 16 recognized people, got {len(names)}")
    finally:
        request_json(f"/api/sessions/{session_id}", "DELETE")


if __name__ == "__main__":
    main()

