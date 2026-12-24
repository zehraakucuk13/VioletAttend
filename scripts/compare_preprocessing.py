"""Compare face recognition on the same labeled video frames."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from face_engine import FaceEngine

THRESHOLD = 0.42
MARGIN = 0.04
DARKNESS = 0.40
GAMMA = 0.55


def load_gallery(database: Path, group: str, bundled_only: bool = False) -> list[dict]:
    gallery = {}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        for person_id, name, template in connection.execute(
            """
            SELECT s.id, s.first_name || ' ' || s.last_name, t.embedding
            FROM groups g
            JOIN students s ON s.group_id = g.id
            JOIN face_templates t ON t.student_id = s.id
            WHERE g.name = ? COLLATE NOCASE AND s.active = 1
              AND (? = 0 OR s.enrollment_source = 'curated_public_demo')
            """,
            (group, int(bundled_only)),
        ):
            person = gallery.setdefault(person_id, {
                "id": person_id, "full_name": name, "student_number": "", "profile_image": "", "templates": [],
            })
            person["templates"].append(np.frombuffer(template, dtype=np.float32))
    people = list(gallery.values())
    if not people:
        raise ValueError(f"No face templates for {group}")
    if len({person["full_name"] for person in people}) != len(people):
        raise ValueError("The comparison requires distinct full names within the selected group")
    return people


def preprocessors(simulated_low_light: bool) -> dict:
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))

    def enhance(frame):
        lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
        lab[:, :, 0] = clahe.apply(lab[:, :, 0])
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    if not simulated_low_light:
        return {"baseline": lambda original, dark: original, "clahe": lambda original, dark: enhance(original)}

    gamma_lut = np.rint(255 * (np.arange(256) / 255) ** GAMMA).astype(np.uint8)
    return {
        "original": lambda original, dark: original,
        "dark": lambda original, dark: dark,
        "dark_gamma": lambda original, dark: cv2.LUT(dark, gamma_lut),
        "dark_clahe": lambda original, dark: enhance(dark),
    }


def evaluate(
    video: Path, labels: dict[int, set[str]], gallery: list[dict], engine: FaceEngine,
    *, ignored: dict[int, set[str]] | None = None, simulated_low_light: bool = False,
    include_details: bool = False,
) -> dict:
    ignored = ignored or {}
    conditions = preprocessors(simulated_low_light)
    condition_names = list(conditions)
    totals = {
        name: {"true_positives": 0, "false_positives": 0, "false_negatives": 0, "exact_frames": 0, "seconds": 0.0}
        for name in conditions
    }
    details = []
    capture = cv2.VideoCapture(str(video))
    try:
        if not capture.isOpened():
            raise ValueError("The test video could not be opened")
        for offset, (index, expected) in enumerate(sorted(labels.items())):
            capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = capture.read()
            if not ok:
                raise ValueError(f"Could not read frame {index}")
            height, width = frame.shape[:2]
            if width > 960:
                frame = cv2.resize(frame, (960, round(height * 960 / width)), interpolation=cv2.INTER_AREA)
            dark = cv2.convertScaleAbs(frame, alpha=DARKNESS) if simulated_low_light else None
            excluded = ignored.get(index, set())
            detail = {"frame": index, "expected": sorted(expected), "ignored": sorted(excluded), "conditions": {}}
            if offset == 0:
                for transform in conditions.values():
                    engine.recognize(transform(frame, dark), gallery, THRESHOLD, MARGIN)
            start = offset % len(condition_names)
            for name in condition_names[start:] + condition_names[:start]:
                tally = totals[name]
                started = perf_counter()
                image = conditions[name](frame, dark)
                faces = engine.recognize(image, gallery, THRESHOLD, MARGIN)
                elapsed = perf_counter() - started
                tally["seconds"] += elapsed
                all_predictions = {face["label"] for face in faces if face["status"] == "matched"}
                predicted = all_predictions - excluded
                correct, extra, missed = predicted & expected, predicted - expected, expected - predicted
                tally["true_positives"] += len(correct)
                tally["false_positives"] += len(extra)
                tally["false_negatives"] += len(missed)
                tally["exact_frames"] += predicted == expected
                if include_details:
                    detail["conditions"][name] = {
                        "predicted": sorted(all_predictions), "correct": sorted(correct),
                        "extra": sorted(extra), "missed": sorted(missed),
                        "milliseconds": round(elapsed * 1000, 3),
                    }
            if include_details:
                details.append(detail)
    finally:
        capture.release()
    for tally in totals.values():
        tp, fp, fn = (tally[key] for key in ("true_positives", "false_positives", "false_negatives"))
        tally["precision"] = round(tp / (tp + fp), 4) if tp + fp else 0.0
        tally["recall"] = round(tp / (tp + fn), 4) if tp + fn else 0.0
        tally["f1"] = round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else 0.0
        tally["exact_frame_accuracy"] = round(tally["exact_frames"] / len(labels), 4)
        tally["processing_fps"] = round(len(labels) / tally.pop("seconds"), 2)
    report = {
        "labeled_frames": len(labels),
        "expected_person_frame_pairs": sum(map(len, labels.values())),
        "excluded_person_frame_pairs": sum(map(len, ignored.values())),
        "gallery_people": len(gallery),
        "gallery_templates": sum(len(person["templates"]) for person in gallery),
        "settings": {
            "recognition_threshold": THRESHOLD, "recognition_margin": MARGIN,
            "clahe_clip_limit": 2.0, "clahe_grid": [8, 8],
            **({"darkness_multiplier": DARKNESS, "gamma_exponent": GAMMA} if simulated_low_light else {}),
        },
        **totals,
    }
    if include_details:
        report["frames"] = details
    return report


def export_results(report: dict, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "results.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    rows = [
        {"condition": name, **values}
        for name, values in report.items()
        if isinstance(values, dict) and "true_positives" in values
    ]
    with (output_dir / "metrics.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--labels", required=True, type=Path)
    parser.add_argument("--group", default="Volleyball Team")
    parser.add_argument("--database", type=Path, default=ROOT / "data" / "attendance.db")
    parser.add_argument("--bundled-demo-only", action="store_true", help="Exclude later user enrollments")
    parser.add_argument("--simulate-low-light", action="store_true", help="Run original, dark, dark+gamma and dark+CLAHE")
    parser.add_argument("--output-dir", type=Path, help="Write the metrics CSV and frame-level JSON")
    args = parser.parse_args()
    try:
        gallery = load_gallery(args.database, args.group, args.bundled_demo_only)
        raw_labels = json.loads(args.labels.read_text(encoding="utf-8-sig"))
        if not isinstance(raw_labels, dict) or not raw_labels:
            raise ValueError("Labels must map zero-based frame numbers to lists of full names")
        names = {person["full_name"] for person in gallery}
        labels = {}
        ignored = {}
        for raw_index, people in raw_labels.items():
            index = int(raw_index)
            expected, excluded = (people.get("expected"), people.get("ignore", [])) if isinstance(people, dict) else (people, [])
            if index < 0 or index in labels or not all(
                isinstance(items, list) and all(isinstance(person, str) and person in names for person in items)
                for items in (expected, excluded)
            ) or set(expected) & set(excluded):
                raise ValueError(f"Invalid frame number or roster name at frame {raw_index}")
            labels[index] = set(expected)
            ignored[index] = set(excluded)
        engine = FaceEngine(ROOT / "models")
        if not engine.ready:
            raise ValueError(engine.error or "Face models are not ready")
        report = evaluate(
            args.video, labels, gallery, engine, ignored=ignored,
            simulated_low_light=args.simulate_low_light, include_details=bool(args.output_dir),
        )
        if args.output_dir:
            export_results(report, args.output_dir)
        print(json.dumps({key: value for key, value in report.items() if key != "frames"}, indent=2))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
