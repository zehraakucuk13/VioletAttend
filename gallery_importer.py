from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import cv2 as cv
import numpy as np

from database import Database
from face_engine import FaceEngine


ROSTER = (
    (1, "Gizem", "Örge", "1", "Player", "01_Gizem_Orge"),
    (2, "Daniele", "Santarelli", "", "Coach", "02_Daniele_Santarelli"),
    (3, "Defne", "Başyolcu", "91", "Player", "03_Defne_Basyolcu"),
    (4, "İlkin", "Aydın", "22", "Player", "04_Ilkin_Aydin"),
    (5, "Yaprak", "Erkek", "20", "Player", "05_Yaprak_Erkek"),
    (6, "Zehra", "Güneş", "18", "Player", "06_Zehra_Gunes"),
    (7, "Berka Buse", "Özden", "16", "Player", "07_Berka_Buse_Ozden"),
    (8, "Deniz", "Uyanık", "15", "Player", "08_Deniz_Uyanik"),
    (9, "Dilay", "Özdemir", "13", "Player", "09_Dilay_Ozdemir"),
    (10, "Elif", "Şahin", "12", "Player", "10_Elif_Sahin"),
    (11, "Eylül Akarçeşme", "Yatgın", "10", "Player", "11_Eylul_Akarcesme_Yatgin"),
    (12, "Sinead Jack", "Kısal", "8", "Player", "12_Sinead_Jack_Kisal"),
    (13, "Hande", "Baladın", "7", "Player", "13_Hande_Baladin"),
    (14, "Saliha", "Şahin", "6", "Player", "14_Saliha_Sahin"),
    (15, "Melissa", "Vargas", "4", "Player", "15_Melissa_Vargas"),
    (16, "Cansu", "Özbay", "3", "Player", "16_Cansu_Ozbay"),
)


def _read_image(path: Path) -> np.ndarray:
    image = cv.imdecode(np.fromfile(path, dtype=np.uint8), cv.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"Unsupported image: {path.name}")
    return image


def import_demo_gallery(
    source_dir: str | Path,
    database: Database,
    face_engine: FaceEngine,
    data_dir: str | Path,
) -> dict[str, Any]:
    """Idempotently import the curated team gallery supplied with the project."""
    source_root = Path(source_dir)
    output_root = Path(data_dir) / "faces"
    report: dict[str, Any] = {
        "source": source_root.name,
        "imported_people": 0,
        "skipped_people": 0,
        "imported_images": 0,
        "errors": [],
    }
    if not face_engine.ready:
        report["errors"].append(face_engine.error or "Face models are not ready")
        return report
    if not source_root.is_dir():
        report["errors"].append(f"Gallery folder not found: {source_root.name}")
        return report

    group = database.create_group(
        "Volleyball Team",
        "Included demonstration roster for the recorded-video attendance workflow.",
        public_id="demo-volleyball-team",
        is_demo=True,
    )
    report["group_id"] = group["id"]
    roster_identifiers = [f"TEAM-{item[0]:02d}" for item in ROSTER]
    database.assign_students_to_group(int(group["id"]), roster_identifiers)
    database.assign_ungrouped_sessions(int(group["id"]))

    for index, first_name, last_name, jersey, role, folder_name in ROSTER:
        identifier = f"TEAM-{index:02d}"
        if database.student_number_exists(identifier):
            report["skipped_people"] += 1
            continue
        folder = source_root / folder_name
        image_paths = sorted(folder.glob("*.jpg")) if folder.is_dir() else []
        if not image_paths:
            report["errors"].append(f"{folder_name}: no JPEG images found")
            continue

        public_id = f"demo-team-{index:02d}"
        relative_dir = Path("faces") / public_id
        output_dir = output_root / public_id
        output_dir.mkdir(parents=True, exist_ok=True)
        templates: list[tuple[str, np.ndarray]] = []
        profile_image = ""
        try:
            for image_path in image_paths:
                extracted = face_engine.extract_reference(_read_image(image_path))
                pose = image_path.stem.lower()
                destination = output_dir / f"{pose}.jpg"
                destination.write_bytes(face_engine.encode_jpeg(extracted["aligned"], quality=94))
                templates.append((pose, extracted["embedding"]))
                relative_image = str(relative_dir / destination.name).replace("\\", "/")
                if not profile_image or pose == "frontal_01":
                    profile_image = relative_image
            database.create_student(
                public_id=public_id,
                student_number=identifier,
                first_name=first_name,
                last_name=last_name,
                email="",
                profile_image=profile_image,
                consent_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                templates=templates,
                role=role,
                jersey_number=jersey,
                enrollment_source="curated_public_demo",
                group_id=int(group["id"]),
            )
            report["imported_people"] += 1
            report["imported_images"] += len(templates)
        except Exception as exc:
            report["errors"].append(f"{folder_name}: {exc}")
    return report

