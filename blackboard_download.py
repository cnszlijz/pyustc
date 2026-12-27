"""Export Blackboard assignment attempts and attachments for an instructor-owned course.

Read-only: the grading endpoints are used to view attempts, never to submit grades.
The CSV records each attempt once per attachment (or once with empty file fields
for a text-only attempt). Existing complete downloads are retained on rerun.
"""

import argparse
import asyncio
import csv
import os
import re
import tempfile
from collections.abc import Coroutine, Iterable
from contextlib import AsyncExitStack
from html import unescape
from pathlib import Path
from typing import Any, NamedTuple, TypeVar
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from pyustc.blackboard import BlackboardClient
from pyustc.blackboard._html import parse_html
from pyustc.cas import CASClient

_T = TypeVar("_T")
DEFAULT_CONCURRENCY = 4
DETAIL_ATTEMPTS = 5


class _ExportContext(NamedTuple):
    bb: BlackboardClient
    directory: Path
    requests: asyncio.Semaphore
    grading_lock: asyncio.Lock
    concurrency: int


COURSE_ID = "_37367_1"
COURSE_TITLE = "计算系统概论"
BASE_URL = "https://www.bb.ustc.edu.cn"
GRADEBOOK_PATH = "/webapps/gradebook/do/instructor/getJSONData"
ATTEMPTS_PATH = "/webapps/gradebook/do/instructor/getJSONAttemptData"
GRADING_PATH = "/webapps/gradebook/do/instructor/performGrading"
DETAIL_PATH = "/webapps/assignment/gradeAssignmentRedirector"
DOWNLOAD_PATH = "/webapps/assignment/download"
ASSIGNMENT_SOURCE = "resource/x-bb-assignment"
STUDENT_NUMBER = re.compile(r"[A-Za-z]{2}\d{8}\Z")
BB_ID = re.compile(r"_\d+_1\Z")
DATE_TEXT = re.compile(r"\d{2,4}-\d{1,2}-\d{1,2}\s+.+\Z")
ATTEMPT_NUMBER = re.compile(r"尝试\s*(\d+)?(?:\s*\([^()]+\))?\Z")
FIELDS = (
    "assignment_id", "assignment", "student_name", "student_id", "student_id_source",
    "blackboard_username", "attempt_id", "submitted_at", "attempt_number",
    "is_last_attempt", "file_id", "file_name", "saved_path", "file_bytes",
)


def _same_site(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname == "www.bb.ustc.edu.cn"


def _student(row: list[dict]) -> dict[str, str]:
    name = unescape(row[0].get("v", "") + row[1].get("v", "")).replace("\u200b", "").strip()
    username = row[2].get("v", "")
    return {
        "student_name": name,
        "student_id": username if STUDENT_NUMBER.fullmatch(username) else "",
        "student_id_source": "blackboard_username" if STUDENT_NUMBER.fullmatch(username) else "unverified",
        "blackboard_username": username,
    }


def _attachments(html: str, base_url: str, attempt_id: str) -> list[tuple[str, str, str]]:
    root = parse_html(html)
    if root.find(id="currentAttempt_content") is None:
        raise RuntimeError("Grading detail content not found")
    submission = root.find("ul", id="currentAttempt_submissionList")
    if submission is None:
        return []  # Valid text-only submissions have no file list.
    result = []
    for link in submission.iter("a"):
        if "dwnldBtn" not in link.classes:
            continue
        url = urljoin(base_url, link.attrs.get("href", ""))
        query = parse_qs(urlparse(url).query)
        file_id = query.get("file_id", [""])[0]
        if (not _same_site(url) or urlparse(url).path != DOWNLOAD_PATH
                or query.get("attempt_id") != [attempt_id] or not BB_ID.fullmatch(file_id)):
            raise RuntimeError("Unexpected submission attachment URL")
        name = query.get("fileName", [""])[0].replace("\\", "/").split("/")[-1]
        if not name or name in (".", "..") or any(not char.isprintable() for char in name):
            raise RuntimeError("Invalid submission attachment filename")
        result.append((file_id, name, url))
    return result


async def _ordered_gather(coroutines: Iterable[Coroutine[Any, Any, _T]]) -> list[_T]:
    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _json(bb: BlackboardClient, path: str, params: dict[str, str]) -> dict | list:
    response = await bb._client.get(path, params=params)
    if not _same_site(str(response.url)) or response.url.path != path or response.is_error:
        raise RuntimeError(f"Blackboard data request failed: {path}")
    try:
        return response.json()
    except ValueError as exc:
        raise RuntimeError(f"Blackboard returned non-JSON data: {path}") from exc


async def _save_file(bb: BlackboardClient, url: str, destination: Path) -> int:
    if destination.exists():
        if not destination.is_file() or destination.stat().st_size == 0:
            raise RuntimeError("Existing attachment is not a complete regular file")
        return destination.stat().st_size
    destination.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(5):
        if not _same_site(url):
            raise RuntimeError("Attachment redirected outside Blackboard")
        async with bb._client.stream("GET", url) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["location"])
                continue
            if response.is_error or response.url.path == "/webapps/login/":
                raise RuntimeError(f"Attachment download failed ({response.status_code})")
            if "text/html" in response.headers.get("content-type", "").lower():
                raise RuntimeError("Attachment returned HTML rather than a document")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".partial-", delete=False) as file:
                    temporary = Path(file.name)
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += file.write(chunk)
                if size == 0:
                    raise RuntimeError("Blackboard returned an empty attachment")
                temporary.replace(destination)
                return size
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
    raise RuntimeError("Too many attachment redirects")


def _choose_assignments(assignments: list[dict], assignment_id: str | None, all_assignments: bool) -> list[dict]:
    choices = {str(column["id"]): column for column in assignments}
    print("可下载的作业:")
    for column in sorted(assignments, key=lambda item: int(item["id"])):
        print(f"  {column['id']}: {unescape(column['name'])}")
    if all_assignments:
        return assignments
    while assignment_id is None:
        try:
            assignment_id = input("输入作业 ID (或输入 all 下载全部): ").strip()
        except EOFError as exc:
            raise RuntimeError("Specify --assignment-id or --all without interactive input") from exc
        if assignment_id.lower() == "all":
            return assignments
        if assignment_id not in choices:
            print("无效的作业 ID, 请重新输入。")
            assignment_id = None
    if assignment_id not in choices:
        raise ValueError("Assignment ID is not present in this course")
    return [choices[assignment_id]]


async def _collect_work(
    context: _ExportContext,
    assignment_id: str | None,
    all_assignments: bool,
) -> tuple[int, list[tuple[dict, dict, dict[str, str]]]]:
    gradebook = await _json(context.bb, GRADEBOOK_PATH, {"course_id": COURSE_ID})
    if isinstance(gradebook, dict) and isinstance(gradebook.get("cachedBook"), dict):
        gradebook = gradebook["cachedBook"]
    if not isinstance(gradebook, dict) or not isinstance(gradebook.get("rows"), list) or not isinstance(gradebook.get("colDefs"), list):
        raise RuntimeError("Unexpected gradebook roster format")
    students = {str(row[0]["uid"]): _student(row) for row in gradebook["rows"]}
    columns = [column for column in gradebook["colDefs"] if column.get("type") == "N"]
    if not columns:
        raise RuntimeError("No Blackboard assignment columns found")
    assignments = [column for column in columns if column.get("src") == ASSIGNMENT_SOURCE]
    if assignment_id is not None and assignment_id not in {str(column["id"]) for column in assignments}:
        raise ValueError("Only Blackboard assignment columns have downloadable submissions")
    if not assignments:
        raise RuntimeError("No downloadable Blackboard assignment columns found")
    assignments = _choose_assignments(assignments, assignment_id, all_assignments)
    if any(column.get("an") != "n" for column in assignments):
        raise RuntimeError("Anonymous grading assignments are not supported")

    async def get_attempts(column: dict) -> list:
        async with context.requests:
            attempts = await _json(context.bb, ATTEMPTS_PATH, {
                "course_id": COURSE_ID, "itemId": str(column["id"]),
                "status": "ALL", "anonymousMode": "false",
            })
        if not isinstance(attempts, list):
            raise RuntimeError("Unexpected assignment attempt format")
        return attempts

    work = []
    for start in range(0, len(assignments), context.concurrency):
        columns = assignments[start:start + context.concurrency]
        for column, attempts in zip(columns, await _ordered_gather(get_attempts(column) for column in columns), strict=True):
            for attempt in attempts:
                uid = str(attempt["uid"])
                if uid not in students or not str(attempt["aid"]).isdigit():
                    raise RuntimeError("Attempt cannot be joined to the course roster")
                work.append((column, attempt, students[uid]))
    keys = [(str(column["id"]), str(attempt["aid"])) for column, attempt, _ in work]
    if len(keys) != len(set(keys)):
        raise RuntimeError("Duplicate attempt ID in assignment data")
    work.sort(key=lambda item: (int(item[0]["id"]), int(item[1]["uid"]), int(item[1]["aid"])))
    return len(assignments), work


def _attempt_metadata(label: str, total_attempts: int) -> tuple[int, str]:
    date = DATE_TEXT.search(label)
    if date is not None:
        prefix = label[:date.start()].strip()
        number = ATTEMPT_NUMBER.fullmatch(prefix)
        if number is not None:
            ordinal = number.group(1)
            if ordinal is not None and int(ordinal) > 0:
                return int(ordinal), date.group(0)
            if ordinal is None and total_attempts == 1:
                return 1, date.group(0)
    raise RuntimeError("Attempt number or submission date missing from grading detail")


async def _attempt_rows(
    context: _ExportContext,
    item: tuple[dict, dict, dict[str, str]],
    is_last_attempt: bool,
    total_attempts: int,
) -> list[dict]:
    column, attempt, student = item
    attempt_id = f"_{attempt['aid']}_1"
    params = {
        "course_id": COURSE_ID, "itemId": str(column["id"]),
        "attemptId": str(attempt["aid"]), "courseMembershipId": str(attempt["uid"]),
        "status": "ALL", "source": "cp_gradebook", "mode": "invokeFromGradeCenter",
        "anonymousMode": "false",
    }
    # Blackboard stores the currently viewed attempt in this login session and
    # occasionally redirects to another attempt even without concurrent requests.
    grading_url = f"{BASE_URL}{GRADING_PATH}?{urlencode(params)}"
    for retry in range(DETAIL_ATTEMPTS):
        async with context.grading_lock, context.requests:
            detail = await context.bb._follow_redirects(grading_url)
        query = parse_qs(urlparse(str(detail.url)).query)
        if (_same_site(str(detail.url)) and detail.url.path == DETAIL_PATH
                and not detail.is_error and query.get("attempt_id") == [attempt_id]):
            root = parse_html(detail.text)
            if root.find(id="currentAttempt_content") is None:
                no_attempt = root.find(id="noAttempt")
                if no_attempt is None:
                    raise RuntimeError(f"Grading detail content not found for assignment {column['id']}, attempt {attempt['aid']}")
                return [{
                    "assignment_id": str(column["id"]), "assignment": unescape(column["name"]),
                    **student, "attempt_id": attempt_id, "submitted_at": "",
                    "attempt_number": "0", "is_last_attempt": str(is_last_attempt).lower(),
                    "file_id": "", "file_name": "", "saved_path": "", "file_bytes": "",
                }]
            break
        if retry + 1 < DETAIL_ATTEMPTS:
            print(f"Retrying mismatched grading page for assignment {column['id']}, attempt {attempt['aid']} ({retry + 1}/{DETAIL_ATTEMPTS})", flush=True)
    else:
        actual = query.get("attempt_id", ["missing"])[0]
        raise RuntimeError(
            f"Grading page does not match assignment {column['id']}, attempt {attempt['aid']}: "
            f"got {actual} after {DETAIL_ATTEMPTS} tries"
        )
    root = parse_html(detail.text)
    label = root.find(id="currentAttempt_label")
    attempt_number, submitted_at = _attempt_metadata(label.text() if label is not None else "", total_attempts)
    files = _attachments(detail.text, str(detail.url), attempt_id)
    shared = {
        "assignment_id": str(column["id"]), "assignment": unescape(column["name"]),
        **student, "attempt_id": attempt_id, "submitted_at": submitted_at,
        "attempt_number": attempt_number, "is_last_attempt": str(is_last_attempt).lower(),
    }
    if not files:
        return [{**shared, "file_id": "", "file_name": "", "saved_path": "", "file_bytes": ""}]

    async def save(file_id: str, name: str, url: str) -> dict:
        relative = Path("files") / str(column["id"]) / attempt_id / f"{file_id}-{name}"
        async with context.requests:
            size = await _save_file(context.bb, url, context.directory / relative)
        return {**shared, "file_id": file_id, "file_name": name, "saved_path": relative.as_posix(), "file_bytes": size}

    return await _ordered_gather(save(file_id, name, url) for file_id, name, url in files)


def _write_csv(directory: Path, records: list[dict]) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=directory, prefix=".submissions-", suffix=".csv", encoding="utf-8-sig", newline="", delete=False) as file:
            temporary = Path(file.name)
            writer = csv.DictWriter(file, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(records)
        temporary.replace(directory / "submissions.csv")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def _export_attempts(
    contexts: list[_ExportContext],
    work: list[tuple[dict, dict, dict[str, str]]],
    latest: dict[tuple[str, str], int],
    totals: dict[tuple[str, str], int],
) -> tuple[list[dict], int]:
    records = []
    file_count = 0
    for start in range(0, len(work), len(contexts)):
        batch = work[start:start + len(contexts)]
        results = await _ordered_gather(
            _attempt_rows(
                contexts[index], item,
                int(item[1]["aid"]) == latest[(str(item[0]["id"]), str(item[1]["uid"]))],
                totals[(str(item[0]["id"]), str(item[1]["uid"]))],
            )
            for index, item in enumerate(batch)
        )
        for position, rows in enumerate(results, start + 1):
            file_count += sum(bool(row["file_id"]) for row in rows)
            records.extend(rows)
            if position % 10 == 0 or position == len(work):
                print(f"Processed {position}/{len(work)} attempts; {file_count} attachment(s)", flush=True)
    return records, file_count


async def _run(limit: int | None, directory: Path, assignment_id: str | None, all_assignments: bool, concurrency: int = DEFAULT_CONCURRENCY) -> None:
    requests = asyncio.Semaphore(concurrency)
    async with CASClient.load_token("token.json") as cas:  # noqa: SIM117 - Separate login stages.
        async with AsyncExitStack() as clients:
            bb = await clients.enter_async_context(await BlackboardClient.create(cas))
            context = _ExportContext(bb, directory, requests, asyncio.Lock(), concurrency)
            course = next((c for c in await bb.get_courses() if c.id == COURSE_ID), None)
            if course is None or COURSE_TITLE not in course.name:
                raise RuntimeError("Expected instructor course not found")
            assignment_count, work = await _collect_work(context, assignment_id, all_assignments)
            print(f"Assignment columns: {assignment_count}; submitted attempts: {len(work)}", flush=True)
            latest: dict[tuple[str, str], int] = {}
            totals: dict[tuple[str, str], int] = {}
            for column, attempt, _ in work:
                key = (str(column["id"]), str(attempt["uid"]))
                latest[key] = max(latest.get(key, 0), int(attempt["aid"]))
                totals[key] = totals.get(key, 0) + 1
            if limit is not None:
                work = work[:limit]
            directory.mkdir(parents=True, exist_ok=True)
            contexts = [context]
            for _ in range(1, min(concurrency, len(work))):
                worker = await clients.enter_async_context(await BlackboardClient.create(cas))
                contexts.append(_ExportContext(worker, directory, requests, asyncio.Lock(), concurrency))
            records, file_count = await _export_attempts(contexts, work, latest, totals)
            _write_csv(directory, records)
            print(f"Exported {len(work)} attempt(s), {file_count} attachment(s), {len(records)} CSV row(s) to {directory}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--assignment-id", help="Download just this displayed assignment ID")
    selection.add_argument("--all", action="store_true", help="Download all assignments without prompting")
    parser.add_argument("--limit", type=int, help="Only export the first N attempts (default: all)")
    parser.add_argument("--output", type=Path, default=Path("blackboard_downloads/export"), help="Private output directory")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY, help="Maximum parallel Blackboard sessions and requests (default: 4)")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.concurrency < 1:
        parser.error("--concurrency must be positive")
    for key in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        os.environ.pop(key, None)
    try:
        asyncio.run(_run(args.limit, args.output, args.assignment_id, args.all, args.concurrency))
    except (RuntimeError, TimeoutError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Export failed ({type(exc).__name__}: {str(exc)})\n")


if __name__ == "__main__":
    main()
