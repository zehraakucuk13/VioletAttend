from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np


DEFAULT_SETTINGS = {
    "recognition_threshold": 0.42,
    "recognition_margin": 0.04,
    "required_confirmations": 3,
    "confirmation_window_seconds": 3.0,
    "camera_interval_ms": 420,
}


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            description TEXT NOT NULL DEFAULT '',
            is_demo INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT NOT NULL UNIQUE,
            student_number TEXT NOT NULL UNIQUE COLLATE NOCASE,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            profile_image TEXT NOT NULL DEFAULT '',
            consent_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS face_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            pose TEXT NOT NULL,
            embedding BLOB NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            course_code TEXT NOT NULL DEFAULT '',
            room TEXT NOT NULL DEFAULT '',
            session_date TEXT NOT NULL,
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            match_score REAL NOT NULL,
            confirmation_count INTEGER NOT NULL DEFAULT 1,
            source TEXT NOT NULL DEFAULT 'camera',
            media_timestamp REAL,
            UNIQUE(session_id, student_id),
            FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS session_roster (
            session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            student_id INTEGER NOT NULL,
            full_name TEXT NOT NULL,
            first_seen_at TEXT NOT NULL DEFAULT '',
            manual_status TEXT,
            corrected_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(session_id, student_id)
        );

        CREATE VIEW IF NOT EXISTS present_roster AS
            SELECT session_id, student_id
            FROM session_roster
            WHERE manual_status = 'present' OR (manual_status IS NULL AND first_seen_at <> '')
            UNION
            SELECT a.session_id, a.student_id
            FROM attendance a
            WHERE NOT EXISTS (
                SELECT 1 FROM session_roster r
                WHERE r.session_id = a.session_id AND r.student_id = a.student_id
            );

        CREATE TABLE IF NOT EXISTS unknown_tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            label_index INTEGER NOT NULL,
            centroid BLOB NOT NULL,
            hit_count INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'camera',
            media_timestamp REAL,
            status TEXT NOT NULL DEFAULT 'pending',
            UNIQUE(session_id, label_index),
            FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS unknown_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            track_id INTEGER NOT NULL,
            image_path TEXT NOT NULL,
            embedding BLOB NOT NULL,
            quality_score REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY(track_id) REFERENCES unknown_tracks(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS media_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT NOT NULL UNIQUE,
            group_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            storage_path TEXT NOT NULL UNIQUE,
            mime_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            is_builtin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_attendance_session ON attendance(session_id);
        CREATE INDEX IF NOT EXISTS idx_templates_student ON face_templates(student_id);
        CREATE INDEX IF NOT EXISTS idx_unknown_session ON unknown_tracks(session_id);
        CREATE INDEX IF NOT EXISTS idx_unknown_samples_track ON unknown_samples(track_id);
        CREATE INDEX IF NOT EXISTS idx_media_group_kind ON media_assets(group_id, kind);
        """
        with self._lock, self._connect() as connection:
            connection.executescript(schema)
            self._ensure_columns(
                connection,
                "students",
                {
                    "role": "TEXT NOT NULL DEFAULT 'Member'",
                    "jersey_number": "TEXT NOT NULL DEFAULT ''",
                    "enrollment_source": "TEXT NOT NULL DEFAULT 'guided_camera'",
                    "group_id": "INTEGER",
                },
            )
            self._ensure_columns(
                connection,
                "attendance",
                {"media_timestamp": "REAL"},
            )
            self._ensure_columns(
                connection, "sessions",
                {"group_id": "INTEGER", "roster_initialized": "INTEGER NOT NULL DEFAULT 0"},
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_students_group ON students(group_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_group ON sessions(group_id)"
            )
            for row in connection.execute(
                "SELECT id FROM sessions WHERE group_id IS NOT NULL AND status <> 'scheduled' AND roster_initialized = 0"
            ).fetchall():
                self._initialize_roster(connection, row["id"])
            for key, value in DEFAULT_SETTINGS.items():
                connection.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )

    @staticmethod
    def _ensure_columns(
        connection: sqlite3.Connection, table: str, columns: dict[str, str]
    ) -> None:
        existing = {
            row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, definition in columns.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    @staticmethod
    def _student_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "public_id": row["public_id"],
            "student_number": row["student_number"],
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "full_name": f"{row['first_name']} {row['last_name']}",
            "email": row["email"],
            "role": row["role"],
            "enrollment_source": row["enrollment_source"],
            "group_id": row["group_id"],
            "group_name": row["group_name"] if "group_name" in row.keys() else "",
            "profile_image": f"/media/{row['profile_image']}" if row["profile_image"] else "",
            "created_at": row["created_at"],
            "active": bool(row["active"]),
        }

    def create_group(
        self,
        name: str,
        description: str = "",
        *,
        public_id: str | None = None,
        is_demo: bool = False,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Group name is required")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        public_id = public_id or uuid.uuid4().hex
        with self._lock, self._connect() as connection:
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO groups(public_id, name, description, is_demo, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (public_id, clean_name, description.strip(), int(is_demo), now),
                )
            except sqlite3.IntegrityError as exc:
                existing = connection.execute(
                    "SELECT * FROM groups WHERE name = ? COLLATE NOCASE OR public_id = ?",
                    (clean_name, public_id),
                ).fetchone()
                if existing is not None and public_id == existing["public_id"]:
                    return dict(existing)
                raise ValueError("A group with this name already exists") from exc
            return dict(
                connection.execute("SELECT * FROM groups WHERE id = ?", (cursor.lastrowid,)).fetchone()
            )

    def get_group(self, group_id: int) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if row is None:
            raise ValueError("Group not found")
        return dict(row)

    def list_groups(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT g.*,
                       COUNT(DISTINCT s.id) AS people_count,
                       COUNT(DISTINCT se.id) AS session_count,
                       COUNT(DISTINCT ma.id) AS media_count
                FROM groups g
                LEFT JOIN students s ON s.group_id = g.id AND s.active = 1
                LEFT JOIN sessions se ON se.group_id = g.id
                LEFT JOIN media_assets ma ON ma.group_id = g.id
                GROUP BY g.id
                ORDER BY g.is_demo DESC, g.name COLLATE NOCASE
                """
            ).fetchall()
        return [{**dict(row), "is_demo": bool(row["is_demo"])} for row in rows]

    def delete_group(self, group_id: int) -> None:
        group = self.get_group(group_id)
        if group["is_demo"]:
            raise ValueError("The included Volleyball Team group cannot be deleted")
        with self._lock, self._connect() as connection:
            people = connection.execute(
                "SELECT COUNT(*) AS count FROM students WHERE group_id = ? AND active = 1",
                (group_id,),
            ).fetchone()["count"]
            sessions = connection.execute(
                "SELECT COUNT(*) AS count FROM sessions WHERE group_id = ?", (group_id,)
            ).fetchone()["count"]
            if people or sessions:
                raise ValueError("Delete this group's people and attendance sessions first")
            connection.execute("DELETE FROM media_assets WHERE group_id = ?", (group_id,))
            connection.execute("DELETE FROM groups WHERE id = ?", (group_id,))

    def assign_students_to_group(self, group_id: int, student_numbers: Iterable[str]) -> None:
        values = [str(value) for value in student_numbers]
        if not values:
            return
        placeholders = ",".join("?" for _ in values)
        with self._lock, self._connect() as connection:
            connection.execute(
                f"UPDATE students SET group_id = ? WHERE student_number IN ({placeholders})",
                (group_id, *values),
            )

    def assign_ungrouped_sessions(self, group_id: int) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE sessions SET group_id = ? WHERE group_id IS NULL", (group_id,)
            )

    def create_student(
        self,
        *,
        public_id: str,
        student_number: str,
        first_name: str,
        last_name: str,
        email: str,
        profile_image: str,
        consent_at: str,
        templates: Iterable[tuple[str, np.ndarray]],
        role: str = "Member",
        jersey_number: str = "",
        enrollment_source: str = "guided_camera",
        group_id: int | None = None,
    ) -> dict[str, Any]:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO students(
                    public_id, student_number, first_name, last_name, email,
                    profile_image, consent_at, created_at, role, jersey_number,
                    enrollment_source, group_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    public_id,
                    student_number.strip(),
                    first_name.strip(),
                    last_name.strip(),
                    email.strip(),
                    profile_image,
                    consent_at,
                    now,
                    role.strip() or "Member",
                    jersey_number.strip(),
                    enrollment_source.strip() or "guided_camera",
                    group_id,
                ),
            )
            student_id = cursor.lastrowid
            connection.executemany(
                """
                INSERT INTO face_templates(student_id, pose, embedding, created_at)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        student_id,
                        pose,
                        np.asarray(embedding, dtype=np.float32).reshape(-1).tobytes(),
                        now,
                    )
                    for pose, embedding in templates
                ],
            )
            row = connection.execute(
                """
                SELECT s.*, COALESCE(g.name, '') AS group_name
                FROM students s LEFT JOIN groups g ON g.id = s.group_id
                WHERE s.id = ?
                """,
                (student_id,),
            ).fetchone()
            return self._student_dict(row)

    def student_number_exists(self, student_number: str) -> bool:
        with self._connect() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM students WHERE student_number = ? COLLATE NOCASE",
                    (student_number.strip(),),
                ).fetchone()
                is not None
            )

    def list_students(self, group_id: int | None = None) -> list[dict[str, Any]]:
        where = "WHERE s.active = 1"
        parameters: tuple[Any, ...] = ()
        if group_id is not None:
            where += " AND s.group_id = ?"
            parameters = (group_id,)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT s.*, COALESCE(g.name, '') AS group_name, COUNT(ft.id) AS template_count
                FROM students s
                LEFT JOIN face_templates ft ON ft.student_id = s.id
                LEFT JOIN groups g ON g.id = s.group_id
                {where}
                GROUP BY s.id
                ORDER BY s.first_name COLLATE NOCASE, s.last_name COLLATE NOCASE
                """,
                parameters,
            ).fetchall()
            students = []
            for row in rows:
                item = self._student_dict(row)
                item["template_count"] = row["template_count"]
                students.append(item)
            return students

    def delete_student(self, student_id: int) -> str:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT profile_image FROM students WHERE id = ?", (student_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Person not found")
            connection.execute("DELETE FROM students WHERE id = ?", (student_id,))
            return row["profile_image"]

    def get_template_gallery(self, group_id: int | None = None) -> list[dict[str, Any]]:
        group_filter = " AND s.group_id = ?" if group_id is not None else ""
        parameters: tuple[Any, ...] = (group_id,) if group_id is not None else ()
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT s.id, s.student_number, s.first_name, s.last_name,
                       s.profile_image, s.role, s.jersey_number, ft.pose, ft.embedding
                FROM students s
                JOIN face_templates ft ON ft.student_id = s.id
                WHERE s.active = 1 {group_filter}
                ORDER BY s.id, ft.id
                """,
                parameters,
            ).fetchall()
        gallery: dict[int, dict[str, Any]] = {}
        for row in rows:
            if row["id"] not in gallery:
                gallery[row["id"]] = {
                    "id": row["id"],
                    "student_number": row["student_number"],
                    "full_name": f"{row['first_name']} {row['last_name']}",
                    "profile_image": f"/media/{row['profile_image']}" if row["profile_image"] else "",
                    "role": row["role"],
                    "jersey_number": row["jersey_number"],
                    "templates": [],
                }
            gallery[row["id"]]["templates"].append(
                np.frombuffer(row["embedding"], dtype=np.float32).copy()
            )
        return list(gallery.values())

    def create_session(
        self,
        *,
        title: str,
        course_code: str,
        room: str,
        session_date: str,
        group_id: int | None = None,
    ) -> dict[str, Any]:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO sessions(
                    title, course_code, room, session_date, created_at, group_id
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    title.strip(),
                    course_code.strip(),
                    room.strip(),
                    session_date,
                    now,
                    group_id,
                ),
            )
            return self.get_session(cursor.lastrowid, connection=connection)

    def get_session(
        self, session_id: int, *, connection: sqlite3.Connection | None = None
    ) -> dict[str, Any]:
        def read(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute(
                """
                SELECT se.*, COALESCE(g.name, '') AS group_name,
                       COUNT(a.student_id) AS attendee_count
                FROM sessions se
                LEFT JOIN present_roster a ON a.session_id = se.id
                LEFT JOIN groups g ON g.id = se.group_id
                WHERE se.id = ?
                GROUP BY se.id
                """,
                (session_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Session not found")
            return dict(row)

        if connection is not None:
            return read(connection)
        with self._connect() as conn:
            return read(conn)

    def list_sessions(self, limit: int | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT se.*, COALESCE(g.name, '') AS group_name,
                   COUNT(a.student_id) AS attendee_count
            FROM sessions se
            LEFT JOIN present_roster a ON a.session_id = se.id
            LEFT JOIN groups g ON g.id = se.group_id
            GROUP BY se.id
            ORDER BY se.session_date DESC, se.id DESC
        """
        parameters: tuple[Any, ...] = ()
        if limit:
            query += " LIMIT ?"
            parameters = (limit,)
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(query, parameters).fetchall()]

    def set_session_status(self, session_id: int, status: str) -> dict[str, Any]:
        if status not in {"live", "completed"}:
            raise ValueError("Invalid session status")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        field = "start_time" if status == "live" else "end_time"
        with self._lock, self._connect() as connection:
            if status == "live" and self.get_session(session_id, connection=connection)["status"] == "completed":
                raise ValueError("Create a new session to take attendance again")
            self._initialize_roster(connection, session_id)
            cursor = connection.execute(
                f"UPDATE sessions SET status = ?, {field} = ? WHERE id = ?",
                (status, now, session_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("Session not found")
            return self.get_session(session_id, connection=connection)

    @staticmethod
    def _initialize_roster(connection: sqlite3.Connection, session_id: int) -> None:
        updated = connection.execute(
            """
            UPDATE sessions SET roster_initialized = 1
            WHERE id = ? AND roster_initialized = 0
            """,
            (session_id,),
        )
        if not updated.rowcount:
            return
        connection.execute(
            """
            INSERT OR IGNORE INTO session_roster(session_id, student_id, full_name, first_seen_at)
            SELECT se.id, s.id, s.first_name || ' ' || s.last_name, COALESCE(a.first_seen_at, '')
            FROM sessions se
            JOIN students s
            LEFT JOIN attendance a ON a.session_id = se.id AND a.student_id = s.id
            WHERE se.id = ? AND ((s.group_id = se.group_id AND s.active = 1) OR a.id IS NOT NULL)
            """,
            (session_id,),
        )

    def session_results(self, session_id: int) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            session = self.get_session(session_id, connection=connection)
            if session["status"] == "scheduled" and not session["roster_initialized"]:
                return [
                    {"student_id": person["id"], "full_name": person["full_name"],
                     "profile_image": person["profile_image"], "first_seen_at": "",
                     "status": "not_seen", "source": "", "match_score": None}
                    for person in self.list_students(session["group_id"])
                ] if session["group_id"] else []
            self._initialize_roster(connection, session_id)
            rows = connection.execute(
                """
                SELECT r.*, COALESCE(s.profile_image, '') AS profile_image,
                       a.match_score, a.source
                FROM session_roster r
                LEFT JOIN students s ON s.id = r.student_id
                LEFT JOIN attendance a ON a.session_id = r.session_id AND a.student_id = r.student_id
                WHERE r.session_id = ?
                ORDER BY r.full_name COLLATE NOCASE, r.student_id
                """,
                (session_id,),
            ).fetchall()
            results = []
            for row in rows:
                status = row["manual_status"] or (
                    "present" if row["first_seen_at"]
                    else "absent" if session["status"] == "completed" else "not_seen"
                )
                results.append({
                    "student_id": row["student_id"],
                    "full_name": row["full_name"],
                    "profile_image": f"/media/{row['profile_image']}" if row["profile_image"] else "",
                    "status": status,
                    "first_seen_at": (row["first_seen_at"] or row["corrected_at"]) if status == "present" else "",
                    "source": "manual" if row["manual_status"] else row["source"] or "",
                    "match_score": row["match_score"] if status == "present" and not row["manual_status"] else None,
                })
            return results

    def correct_attendance(self, session_id: int, student_id: int, status: str) -> None:
        if status not in {"present", "absent"}:
            raise ValueError("Choose Present or Absent")
        with self._lock, self._connect() as connection:
            session = self.get_session(session_id, connection=connection)
            if session["status"] != "completed":
                raise ValueError("End the session before correcting its results")
            self._initialize_roster(connection, session_id)
            updated = connection.execute(
                """
                UPDATE session_roster SET manual_status = ?, corrected_at = ?
                WHERE session_id = ? AND student_id = ?
                """,
                (status, datetime.now().astimezone().isoformat(timespec="seconds"), session_id, student_id),
            )
            if not updated.rowcount:
                raise ValueError("Person is not in this session roster")

    def session_member_ids(self, session_id: int) -> set[int]:
        with self._lock, self._connect() as connection:
            self._initialize_roster(connection, session_id)
            return {
                row["student_id"]
                for row in connection.execute(
                    "SELECT student_id FROM session_roster WHERE session_id = ?", (session_id,)
                )
            }

    def reset(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM media_assets WHERE is_builtin = 0")
            connection.execute("DELETE FROM students WHERE enrollment_source <> 'curated_public_demo'")
            connection.execute("DELETE FROM groups WHERE is_demo = 0")
            connection.executemany(
                "UPDATE settings SET value = ? WHERE key = ?",
                [(json.dumps(value), key) for key, value in DEFAULT_SETTINGS.items()],
            )

    def delete_session(self, session_id: int) -> None:
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            if cursor.rowcount == 0:
                raise ValueError("Session not found")

    def mark_attendance(
        self,
        session_id: int,
        student_id: int,
        score: float,
        confirmations: int,
        source: str = "camera",
        media_timestamp: float | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT id FROM attendance WHERE session_id = ? AND student_id = ?",
                (session_id, student_id),
            ).fetchone()
            created = existing is None
            if created:
                connection.execute(
                    """
                    INSERT INTO attendance(
                        session_id, student_id, first_seen_at, last_seen_at,
                        match_score, confirmation_count, source, media_timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        student_id,
                        now,
                        now,
                        score,
                        confirmations,
                        source,
                        media_timestamp,
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE attendance
                    SET last_seen_at = ?, match_score = MAX(match_score, ?),
                        confirmation_count = MAX(confirmation_count, ?),
                        media_timestamp = COALESCE(?, media_timestamp)
                    WHERE session_id = ? AND student_id = ?
                    """,
                    (now, score, confirmations, media_timestamp, session_id, student_id),
                )
            row = connection.execute(
                """
                SELECT a.*, s.student_number, s.first_name, s.last_name, s.profile_image
                FROM attendance a
                JOIN students s ON s.id = a.student_id
                WHERE a.session_id = ? AND a.student_id = ?
                """,
                (session_id, student_id),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO session_roster(session_id, student_id, full_name, first_seen_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id, student_id) DO UPDATE SET first_seen_at =
                    CASE WHEN session_roster.first_seen_at = '' THEN excluded.first_seen_at
                         ELSE session_roster.first_seen_at END,
                    manual_status = CASE WHEN ? = 'manual_unknown_match' THEN 'present'
                                         ELSE session_roster.manual_status END
                """,
                (session_id, student_id, f"{row['first_name']} {row['last_name']}", row["first_seen_at"], source),
            )
            return created, self._attendance_dict(row)

    @staticmethod
    def _attendance_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "student_id": row["student_id"],
            "student_number": row["student_number"],
            "full_name": f"{row['first_name']} {row['last_name']}",
            "profile_image": f"/media/{row['profile_image']}" if row["profile_image"] else "",
            "first_seen_at": row["first_seen_at"],
            "last_seen_at": row["last_seen_at"],
            "match_score": round(float(row["match_score"]), 4),
            "confirmation_count": row["confirmation_count"],
            "source": row["source"],
            "media_timestamp": row["media_timestamp"],
        }

    def list_unknown_gallery(self, session_id: int) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM unknown_tracks
                WHERE session_id = ? AND status = 'pending'
                ORDER BY label_index
                """,
                (session_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "centroid": np.frombuffer(row["centroid"], dtype=np.float32).copy(),
            }
            for row in rows
        ]

    def create_unknown_track(
        self,
        session_id: int,
        embedding: np.ndarray,
        source: str,
        media_timestamp: float | None,
    ) -> dict[str, Any]:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            label_index = connection.execute(
                "SELECT COALESCE(MAX(label_index), 0) + 1 AS value FROM unknown_tracks WHERE session_id = ?",
                (session_id,),
            ).fetchone()["value"]
            cursor = connection.execute(
                """
                INSERT INTO unknown_tracks(
                    session_id, label_index, centroid, first_seen_at, last_seen_at,
                    source, media_timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    label_index,
                    np.asarray(embedding, dtype=np.float32).reshape(-1).tobytes(),
                    now,
                    now,
                    source,
                    media_timestamp,
                ),
            )
            return {"id": cursor.lastrowid, "label_index": label_index, "hit_count": 1}

    def update_unknown_track(
        self,
        track_id: int,
        centroid: np.ndarray,
        hit_count: int,
        media_timestamp: float | None,
    ) -> None:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE unknown_tracks
                SET centroid = ?, hit_count = ?, last_seen_at = ?,
                    media_timestamp = COALESCE(?, media_timestamp)
                WHERE id = ?
                """,
                (
                    np.asarray(centroid, dtype=np.float32).reshape(-1).tobytes(),
                    hit_count,
                    now,
                    media_timestamp,
                    track_id,
                ),
            )

    def add_unknown_sample(
        self,
        track_id: int,
        image_path: str,
        embedding: np.ndarray,
        quality_score: float,
    ) -> None:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO unknown_samples(
                    track_id, image_path, embedding, quality_score, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    track_id,
                    image_path,
                    np.asarray(embedding, dtype=np.float32).reshape(-1).tobytes(),
                    float(quality_score),
                    now,
                ),
            )

    def get_unknown_samples(self, track_id: int) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT us.* FROM unknown_samples us
                JOIN unknown_tracks ut ON ut.id = us.track_id
                WHERE us.track_id = ? AND ut.status = 'pending'
                ORDER BY us.quality_score DESC, us.id
                """,
                (track_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "embedding": np.frombuffer(row["embedding"], dtype=np.float32).copy(),
            }
            for row in rows
        ]

    def list_unknowns(self, session_id: int, minimum_hits: int = 5) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT ut.*, COUNT(us.id) AS sample_count,
                       (SELECT image_path FROM unknown_samples pick
                        WHERE pick.track_id = ut.id
                        ORDER BY pick.quality_score DESC, pick.id LIMIT 1) AS sample_image
                FROM unknown_tracks ut
                LEFT JOIN unknown_samples us ON us.track_id = ut.id
                WHERE ut.session_id = ? AND ut.status = 'pending' AND ut.hit_count >= ?
                GROUP BY ut.id
                ORDER BY ut.label_index
                """,
                (session_id, minimum_hits),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "label": f"Unknown #{row['label_index']}",
                "hit_count": row["hit_count"],
                "sample_count": row["sample_count"],
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
                "source": row["source"],
                "media_timestamp": row["media_timestamp"],
                "sample_image": f"/media/{row['sample_image']}" if row["sample_image"] else "",
            }
            for row in rows
        ]

    def resolve_unknown(self, track_id: int, status: str) -> dict[str, Any]:
        if status not in {"ignored", "matched", "registered"}:
            raise ValueError("Invalid unknown review action")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM unknown_tracks WHERE id = ? AND status = 'pending'",
                (track_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown identity was not found or was already reviewed")
            connection.execute(
                "UPDATE unknown_tracks SET status = ? WHERE id = ?", (status, track_id)
            )
            return dict(row)

    def get_unknown_track(self, track_id: int) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM unknown_tracks WHERE id = ? AND status = 'pending'",
                (track_id,),
            ).fetchone()
        if row is None:
            raise ValueError("Unknown identity was not found or was already reviewed")
        return dict(row)

    def dismiss_unconfirmed_unknowns(self, session_id: int, minimum_hits: int = 5) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE unknown_tracks SET status = 'ignored'
                WHERE session_id = ? AND status = 'pending' AND hit_count < ?
                """,
                (session_id, minimum_hits),
            )

    def list_attendance(self, session_id: int) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT a.*, s.student_number, s.first_name, s.last_name, s.profile_image
                FROM attendance a
                JOIN students s ON s.id = a.student_id
                WHERE a.session_id = ?
                ORDER BY a.first_seen_at DESC
                """,
                (session_id,),
            ).fetchall()
            return [self._attendance_dict(row) for row in rows]

    @staticmethod
    def _media_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "public_id": row["public_id"],
            "group_id": row["group_id"],
            "kind": row["kind"],
            "name": row["name"],
            "mime_type": row["mime_type"],
            "size_bytes": row["size_bytes"],
            "is_builtin": bool(row["is_builtin"]),
            "created_at": row["created_at"],
            "url": f"/library/{row['id']}",
        }

    def create_media_asset(
        self,
        *,
        group_id: int,
        kind: str,
        name: str,
        storage_path: str,
        mime_type: str,
        size_bytes: int,
        is_builtin: bool = False,
        public_id: str | None = None,
    ) -> dict[str, Any]:
        if kind not in {"video", "photo"}:
            raise ValueError("Media kind must be video or photo")
        self.get_group(group_id)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM media_assets WHERE storage_path = ?", (storage_path,)
            ).fetchone()
            if existing is not None:
                return self._media_dict(existing)
            cursor = connection.execute(
                """
                INSERT INTO media_assets(
                    public_id, group_id, kind, name, storage_path, mime_type,
                    size_bytes, is_builtin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    public_id or uuid.uuid4().hex,
                    group_id,
                    kind,
                    name.strip() or f"Saved {kind}",
                    storage_path,
                    mime_type,
                    int(size_bytes),
                    int(is_builtin),
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM media_assets WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return self._media_dict(row)

    def list_media_assets(
        self, group_id: int, kind: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM media_assets WHERE group_id = ?"
        parameters: list[Any] = [group_id]
        if kind:
            if kind not in {"video", "photo"}:
                raise ValueError("Invalid media kind")
            query += " AND kind = ?"
            parameters.append(kind)
        query += " ORDER BY is_builtin DESC, created_at DESC, id DESC"
        with self._connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        return [self._media_dict(row) for row in rows]

    def get_media_asset(self, media_id: int) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM media_assets WHERE id = ?", (media_id,)
            ).fetchone()
        if row is None:
            raise ValueError("Saved media was not found")
        return {**self._media_dict(row), "storage_path": row["storage_path"]}

    def delete_media_asset(self, media_id: int) -> dict[str, Any]:
        asset = self.get_media_asset(media_id)
        if asset["is_builtin"]:
            raise ValueError("The included demonstration video cannot be deleted")
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM media_assets WHERE id = ?", (media_id,))
        return asset

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as connection:
            rows = connection.execute("SELECT key, value FROM settings").fetchall()
        settings = dict(DEFAULT_SETTINGS)
        settings.update({row["key"]: json.loads(row["value"]) for row in rows})
        return settings

    def update_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        allowed = set(DEFAULT_SETTINGS)
        clean = {key: values[key] for key in values if key in allowed}
        if "recognition_threshold" in clean:
            clean["recognition_threshold"] = min(0.9, max(0.1, float(clean["recognition_threshold"])))
        if "recognition_margin" in clean:
            clean["recognition_margin"] = min(0.3, max(0.0, float(clean["recognition_margin"])))
        if "required_confirmations" in clean:
            clean["required_confirmations"] = min(10, max(1, int(clean["required_confirmations"])))
        if "confirmation_window_seconds" in clean:
            clean["confirmation_window_seconds"] = min(
                10.0, max(1.0, float(clean["confirmation_window_seconds"]))
            )
        if "camera_interval_ms" in clean:
            clean["camera_interval_ms"] = min(1500, max(200, int(clean["camera_interval_ms"])))
        with self._lock, self._connect() as connection:
            for key, value in clean.items():
                connection.execute(
                    """
                    INSERT INTO settings(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, json.dumps(value)),
                )
        return self.get_settings()

    def dashboard(self) -> dict[str, Any]:
        today = datetime.now().astimezone().date().isoformat()
        with self._connect() as connection:
            students = connection.execute(
                "SELECT COUNT(*) AS count FROM students WHERE active = 1"
            ).fetchone()["count"]
            groups = connection.execute("SELECT COUNT(*) AS count FROM groups").fetchone()["count"]
            sessions_today = connection.execute(
                "SELECT COUNT(*) AS count FROM sessions WHERE session_date = ?",
                (today,),
            ).fetchone()["count"]
            recognized_today = connection.execute(
                """
                SELECT COUNT(DISTINCT a.student_id) AS count
                FROM present_roster a
                JOIN sessions se ON se.id = a.session_id
                WHERE se.session_date = ?
                """,
                (today,),
            ).fetchone()["count"]
        return {
            "student_count": students,
            "people_count": students,
            "group_count": groups,
            "sessions_today": sessions_today,
            "recognized_today": recognized_today,
            "recent_sessions": self.list_sessions(limit=5),
        }
