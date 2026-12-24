import csv
import runpy
from pathlib import Path

import pytest

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "blackboard_grading_copy.py"))
prepare = script["prepare"]
REQUIRED = script["REQUIRED"]


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "export"
    source.mkdir()
    documents = {
        "old.pdf": b"old attempt",
        "report.pdf": b"final report",
        "code.docx": b"final code",
        "archive.zip": b"another student",
    }
    for name, content in documents.items():
        path = source / "files" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(content)
    rows = [
        ("12", "PB00000002", "_1_1", "1", "false", "_21_1", "old.pdf"),
        ("12", "PB00000002", "_2_1", "2", "true", "_22_1", "report.pdf"),
        ("12", "PB00000002", "_2_1", "2", "true", "_23_1", "code.docx"),
        ("11", "PD00000001", "_3_1", "1", "true", "", ""),
        ("12", "PD00000001", "_4_1", "1", "true", "_24_1", "archive.zip"),
    ]
    with (source / "submissions.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=sorted(REQUIRED))
        writer.writeheader()
        for assignment, student, attempt, ordinal, is_last, file_id, filename in rows:
            writer.writerow({
                "assignment_id": assignment, "student_id": student, "attempt_id": attempt,
                "attempt_number": ordinal, "is_last_attempt": is_last, "file_id": file_id,
                "file_name": filename, "saved_path": f"files/{filename}" if filename else "",
                "file_bytes": len(documents[filename]) if filename else "",
            })
    return source


def test_grading_copy_uses_only_final_attempt_and_numbers_its_files(tmp_path):
    source = _source(tmp_path)
    output = tmp_path / "grading"

    assert prepare(source, output) == (3, 3)
    with (output / "grading.csv").open(encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file)
        assert list(reader) == [
            ["作业id", "学生学号"],
            ["12", "PB00000002"],
            ["11", "PD00000001"],
            ["12", "PD00000001"],
        ]
    assert {p.name for p in output.iterdir()} == {
        "grading.csv", "12_PB00000002_0_report.pdf",
        "12_PB00000002_1_code.docx", "12_PD00000001_0_archive.zip",
    }
    assert (output / "12_PB00000002_0_report.pdf").read_bytes() == b"final report"
    assert (output / "12_PB00000002_1_code.docx").read_bytes() == b"final code"


def test_grading_copy_rejects_missing_last_attempt_before_writing(tmp_path):
    source = _source(tmp_path)
    path = source / "submissions.csv"
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    for row in rows:
        if row["student_id"] == "PB00000002":
            row["is_last_attempt"] = "false"
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=sorted(REQUIRED))
        writer.writeheader()
        writer.writerows(rows)

    output = tmp_path / "grading"
    with pytest.raises(ValueError, match="exactly one final attempt"):
        prepare(source, output)
    assert not output.exists()
