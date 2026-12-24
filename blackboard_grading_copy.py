"""Make a flat, last-attempt-only grading copy from a Blackboard download export."""

import argparse
import csv
import re
import shutil
from collections import defaultdict
from pathlib import Path

REQUIRED = {
    "assignment_id", "student_id", "attempt_id", "attempt_number", "is_last_attempt",
    "file_id", "file_name", "saved_path", "file_bytes",
}
STUDENT_ID = re.compile(r"[A-Za-z]{2}\d{8}\Z")


def _source_file(source: Path, row: dict[str, str]) -> tuple[Path, str]:
    original = row["file_name"]
    if (not original or Path(original).name != original or "\\" in original
            or any(not char.isprintable() for char in original)):
        raise ValueError("Invalid original attachment filename")
    if not re.fullmatch(r"\.[A-Za-z0-9]+", Path(original).suffix):
        raise ValueError("Attachment has no safe file extension")
    path = (source / row["saved_path"]).resolve()
    if not path.is_relative_to(source) or not path.is_file():
        raise ValueError("Attachment path escapes or is missing from the source export")
    if path.stat().st_size != int(row["file_bytes"]):
        raise ValueError("Attachment byte count does not match the source CSV")
    return path, original


def _plan(source: Path) -> tuple[list[tuple[str, str]], list[tuple[Path, str]]]:
    with (source / "submissions.csv").open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not REQUIRED.issubset(reader.fieldnames or ()):
            raise ValueError("The download CSV lacks grading-copy columns")
        groups = defaultdict(list)
        for row in reader:
            assignment_id, student_id = row["assignment_id"], row["student_id"]
            if not re.fullmatch(r"[0-9]+", assignment_id) or not STUDENT_ID.fullmatch(student_id):
                raise ValueError("Missing or invalid assignment/student ID in download CSV")
            if row["is_last_attempt"] not in ("true", "false"):
                raise ValueError("Invalid last-attempt flag")
            groups[assignment_id, student_id].append(row)

    students = []
    copies = []
    destinations = set()
    for assignment_id, student_id in sorted(groups, key=lambda key: (key[1], key[0])):
        rows = groups[assignment_id, student_id]
        last_ids = {row["attempt_id"] for row in rows if row["is_last_attempt"] == "true"}
        if len(last_ids) != 1:
            raise ValueError("Expected exactly one final attempt per student and assignment")
        final_attempt = last_ids.pop()
        final_rows = [row for row in rows if row["attempt_id"] == final_attempt]
        if any(row["is_last_attempt"] != "true" for row in final_rows):
            raise ValueError("Conflicting final-attempt flags")
        if len({row["attempt_number"] for row in final_rows}) != 1:
            raise ValueError("Conflicting attempt ordinals")
        students.append((assignment_id, student_id))
        file_ids = set()
        for index, row in enumerate(row for row in final_rows if row["file_id"]):
            if row["file_id"] in file_ids:
                raise ValueError("Repeated attachment in final attempt")
            file_ids.add(row["file_id"])
            path, original = _source_file(source, row)
            name = f"{assignment_id}_{student_id}_{index}_{original}"
            if name in destinations:
                raise ValueError("Grading-copy filename collision")
            destinations.add(name)
            copies.append((path, name))
    return students, copies


def prepare(source: Path, output: Path) -> tuple[int, int]:
    source = source.resolve()
    output = output.resolve()
    if output == source:
        raise ValueError("Grading output cannot overwrite the source export")
    students, copies = _plan(source)
    output.mkdir(parents=True, exist_ok=False)
    for path, name in copies:
        shutil.copyfile(path, output / name)
    with (output / "grading.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("作业id", "学生学号"))
        writer.writerows(students)
    return len(students), len(copies)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("blackboard_downloads/export"), help="Directory with submissions.csv and downloaded files")
    parser.add_argument("--output", type=Path, default=Path("blackboard_downloads/grading"), help="New directory for grading.csv and flat copies of final-attempt files")
    args = parser.parse_args()
    try:
        students, documents = prepare(args.source, args.output)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Grading copy failed: {exc}\n")
    print(f"Created {students} grading row(s) and {documents} final-attempt document(s) in {args.output}")


if __name__ == "__main__":
    main()
