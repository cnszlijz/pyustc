import asyncio
import runpy
from pathlib import Path

import httpx
import pytest

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "blackboard_download.py"))
_attachments = script["_attachments"]
_student = script["_student"]
_choose_assignments = script["_choose_assignments"]
_attempt_metadata = script["_attempt_metadata"]
_attempt_rows = script["_attempt_rows"]
_ExportContext = script["_ExportContext"]


BASE_URL = "https://www.bb.ustc.edu.cn/webapps/assignment/gradeAssignmentRedirector"
MAX_REQUESTS = 2


def test_attachment_list_keeps_every_file_for_one_attempt():
    html = """
    <div id="currentAttempt_content">
      <ul id="currentAttempt_submissionList">
        <li><a class="attachment genericFile" href="#">report</a>
            <a class="dwnldBtn" href="/webapps/assignment/download?course_id=_37365_1&amp;attempt_id=_11_1&amp;file_id=_21_1&amp;fileName=report.pdf">Download</a></li>
        <li><a class="attachment genericFile" href="#">code</a>
            <a class="dwnldBtn" href="/webapps/assignment/download?course_id=_37365_1&amp;attempt_id=_11_1&amp;file_id=_22_1&amp;fileName=code.zip">Download</a></li>
      </ul>
    </div>
    """

    files = _attachments(html, BASE_URL, "_11_1")

    assert [(file_id, name) for file_id, name, _ in files] == [
        ("_21_1", "report.pdf"),
        ("_22_1", "code.zip"),
    ]
    assert all("attempt_id=_11_1" in url for _, _, url in files)
    with pytest.raises(RuntimeError, match="Unexpected submission attachment URL"):
        _attachments(html, BASE_URL, "_12_1")


def test_collect_work_accepts_cached_gradebook_envelope(monkeypatch, tmp_path, capsys):
    async def respond(bb, path, params):
        if path == script["GRADEBOOK_PATH"]:
            return {
                "cachedBook": {
                    "rows": [[{"uid": "100"}, {"v": "示例同学"}, {"v": "PB00000002"}]],
                    "colDefs": [{"id": "12", "name": "Homework", "type": "N", "an": "n", "src": "resource/x-bb-assignment"}],
                },
                "currentUserData": {},
            }
        assert path == script["ATTEMPTS_PATH"]
        return [{"aid": "1", "uid": "100"}]

    monkeypatch.setitem(script["_collect_work"].__globals__, "_json", respond)
    context = _ExportContext(object(), tmp_path, asyncio.Semaphore(1), asyncio.Lock(), 1)

    count, work = asyncio.run(script["_collect_work"](context, None, True))

    assert count == 1
    assert work[0][0]["id"] == "12"
    assert work[0][2]["student_id"] == "PB00000002"
    assert "示例同学" not in capsys.readouterr().out


def test_collect_work_only_selects_assignment_columns(monkeypatch, tmp_path):
    requested = []

    async def respond(bb, path, params):
        if path == script["GRADEBOOK_PATH"]:
            return {
                "cachedBook": {
                    "rows": [[{"uid": "100"}, {"v": "示例同学"}, {"v": "PB00000002"}]],
                    "colDefs": [
                        {"id": "12", "name": "Homework", "type": "N", "an": "n", "src": "resource/x-bb-assignment"},
                        {"id": "13", "name": "Manual grade", "type": "N", "an": "n", "manual": True},
                        {"id": "14", "name": "Quiz", "type": "N", "an": "n", "src": "resource/x-bb-assessment"},
                    ],
                }
            }
        requested.append(params["itemId"])
        return [{"aid": "1", "uid": "100"}]

    collect = script["_collect_work"]
    monkeypatch.setitem(collect.__globals__, "_json", respond)
    context = _ExportContext(object(), tmp_path, asyncio.Semaphore(1), asyncio.Lock(), 1)
    count, work = asyncio.run(collect(context, None, True))
    assert (count, requested, len(work)) == (1, ["12"], 1)
    with pytest.raises(ValueError, match="Only Blackboard assignment columns"):
        asyncio.run(collect(context, "13", False))
    with pytest.raises(ValueError, match="Only Blackboard assignment columns"):
        asyncio.run(collect(context, "14", False))


def test_roster_username_is_not_inferred_from_uploaded_filename():
    row = [
        {"v": "&#8203;", "uid": "100"},
        {"v": "示例同学"},
        {"v": "PB12345678"},
    ]

    assert _student(row) == {
        "student_name": "示例同学",
        "student_id": "PB12345678",
        "student_id_source": "blackboard_username",
        "blackboard_username": "PB12345678",
    }


def test_interactive_assignment_choice_rejects_unknown_id(monkeypatch):
    answers = iter(("999", "108676"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    columns = [{"id": "108611", "name": "第一次作业"}, {"id": "108676", "name": "第二次作业"}]

    assert _choose_assignments(columns, None, False) == [columns[1]]
    assert _choose_assignments(columns, None, True) == columns
    with pytest.raises(ValueError, match="Assignment ID"):
        _choose_assignments(columns, "999", False)


def test_attempt_number_distinguishes_submissions_in_same_minute():
    first = _attempt_metadata("尝试1 26-10-12 下午12:17", 2)
    second = _attempt_metadata("尝试2 26-10-12 下午12:17", 2)

    assert first == (1, "26-10-12 下午12:17")
    assert second == (2, first[1])

    assert _attempt_metadata("尝试 26-10-12 下午12:17", 1) == (1, first[1])
    with pytest.raises(RuntimeError, match="Attempt number"):
        _attempt_metadata("尝试 26-10-12 下午12:17", 2)


def test_attempt_number_with_grading_status_preserves_attempt_order():
    first = _attempt_metadata("尝试1 (迟交) 26-10-12 下午12:17", 2)
    second = _attempt_metadata("尝试2 (迟交) 26-10-12 下午12:17", 2)

    assert first == (1, "26-10-12 下午12:17")
    assert second == (2, first[1])
    assert _attempt_metadata("尝试 (迟交) 26-10-12 下午12:17", 1) == first
    with pytest.raises(RuntimeError, match="Attempt number"):
        _attempt_metadata("尝试 (迟交) 26-10-12 下午12:17", 2)


def test_pd_student_username_is_retained_as_id():
    row = [{"v": "&#8203;", "uid": "100"}, {"v": "示例同学"}, {"v": "pd12345678"}]

    assert _student(row)["student_id"] == "pd12345678"


def test_other_standard_student_number_prefix_is_retained():
    row = [{"v": "&#8203;", "uid": "100"}, {"v": "示例同学"}, {"v": "BA12345678"}]

    assert _student(row)["student_id"] == "BA12345678"
    assert _student(row)["student_id_source"] == "blackboard_username"


def test_mismatched_grading_page_retries_without_downloading_files(tmp_path):
    requested = []

    class Blackboard:
        async def _follow_redirects(self, url):
            requested.append(httpx.URL(url).params["attemptId"])
            attempt_id = "11" if len(requested) < 3 else "12"
            html = '<div id="currentAttempt_content"><span id="currentAttempt_label">尝试1 26-10-12 下午12:17</span></div>'
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_{attempt_id}_1"))

    async def exercise():
        context = _ExportContext(Blackboard(), tmp_path, asyncio.Semaphore(1), asyncio.Lock(), 1)
        item = ({"id": "108611", "name": "Homework"}, {"aid": "12", "uid": "100"}, {})
        rows = await _attempt_rows(context, item, True, 1)
        assert requested == ["12"] * 3
        assert rows[0]["attempt_id"] == "_12_1"

    asyncio.run(exercise())


def test_hidden_no_attempt_hint_does_not_hide_real_submission(tmp_path):
    class Blackboard:
        def __init__(self, client):
            self._client = client

        async def _follow_redirects(self, url):
            html = ('<span id="noAttempt" style="display:none">No attempt</span>'
                    '<div id="currentAttempt_content"><span id="currentAttempt_label">尝试 26-10-12 下午12:17</span>'
                    '<ul id="currentAttempt_submissionList"><li><a class="dwnldBtn" '
                    'href="/webapps/assignment/download?attempt_id=_12_1&amp;file_id=_21_1&amp;fileName=report.pdf">Download</a>'
                    '</li></ul></div>')
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_12_1"))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"report"))) as client:
            context = _ExportContext(Blackboard(client), tmp_path, asyncio.Semaphore(1), asyncio.Lock(), 1)
            item = ({"id": "108611", "name": "Homework"}, {"aid": "12", "uid": "100"}, {})
            rows = await _attempt_rows(context, item, True, 1)
        assert rows[0]["attempt_number"] == 1
        assert rows[0]["submitted_at"] == "26-10-12 下午12:17"
        assert rows[0]["file_name"] == "report.pdf"
        assert (tmp_path / rows[0]["saved_path"]).read_bytes() == b"report"

    asyncio.run(exercise())


def test_no_attempt_is_exported_as_an_empty_submission(tmp_path):
    class Blackboard:
        async def _follow_redirects(self, url):
            return httpx.Response(200, text='<div id="noAttempt">No attempt</div>', request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_12_1"))

    async def exercise():
        context = _ExportContext(Blackboard(), tmp_path, asyncio.Semaphore(1), asyncio.Lock(), 1)
        item = ({"id": "108611", "name": "Homework"}, {"aid": "12", "uid": "100"}, {})
        rows = await _attempt_rows(context, item, True, 1)
        assert len(rows) == 1
        assert rows[0]["attempt_number"] == "0"
        assert rows[0]["submitted_at"] == rows[0]["file_id"] == ""

    asyncio.run(exercise())


def test_mismatched_grading_page_stops_after_bounded_retries(tmp_path):
    class Blackboard:
        async def _follow_redirects(self, url):
            return httpx.Response(200, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_11_1"))

    async def exercise():
        context = _ExportContext(Blackboard(), tmp_path, asyncio.Semaphore(1), asyncio.Lock(), 1)
        item = ({"id": "108611", "name": "Homework"}, {"aid": "12", "uid": "100"}, {})
        with pytest.raises(RuntimeError, match=r"assignment 108611, attempt 12.*5 tries"):
            await _attempt_rows(context, item, True, 1)

    asyncio.run(exercise())


def test_interrupted_attempt_reuses_complete_file_and_retries_only_missing_file(tmp_path):
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"incomplete"
            raise httpx.ReadError("connection closed")

        async def aclose(self):
            pass

    downloads = []

    def respond(request):
        file_id = request.url.params["file_id"]
        downloads.append(file_id)
        if file_id == "_22_1" and downloads.count(file_id) == 1:
            return httpx.Response(200, stream=BrokenStream())
        return httpx.Response(200, content=f"complete-{file_id}".encode())

    class Blackboard:
        def __init__(self, client):
            self._client = client

        async def _follow_redirects(self, url):
            html = """
            <div id="currentAttempt_content">
              <span id="currentAttempt_label">尝试 26-10-12 下午12:17</span>
              <ul id="currentAttempt_submissionList">
                <li><a class="dwnldBtn" href="/webapps/assignment/download?attempt_id=_11_1&amp;file_id=_21_1&amp;fileName=report.pdf">Download</a></li>
                <li><a class="dwnldBtn" href="/webapps/assignment/download?attempt_id=_11_1&amp;file_id=_22_1&amp;fileName=code.zip">Download</a></li>
              </ul>
            </div>
            """
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_11_1"))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            bb = Blackboard(client)
            context = _ExportContext(bb, tmp_path, asyncio.Semaphore(MAX_REQUESTS), asyncio.Lock(), MAX_REQUESTS)
            item = ({"id": "108611", "name": "Homework"}, {"aid": "11", "uid": "100"}, {"student_id": "PB12345678"})
            with pytest.raises(httpx.ReadError):
                await _attempt_rows(context, item, True, 1)
            files = tmp_path / "files" / "108611" / "_11_1"
            first = files / "_21_1-report.pdf"
            assert first.read_bytes() == b"complete-_21_1"
            assert not (files / "_22_1-code.zip").exists()
            assert not list(files.glob(".partial-*"))

            records = await _attempt_rows(context, item, True, 1)
            assert downloads == ["_21_1", "_22_1", "_22_1"]
            assert first.read_bytes() == b"complete-_21_1"
            assert (files / "_22_1-code.zip").read_bytes() == b"complete-_22_1"
            assert [row["file_id"] for row in records] == ["_21_1", "_22_1"]
            assert [row["file_bytes"] for row in records] == [len(b"complete-_21_1"), len(b"complete-_22_1")]

    asyncio.run(exercise())


def test_parallel_download_overlaps_next_page_and_keeps_csv_order(tmp_path):
    export = script["_export_attempts"]
    next_page_started = asyncio.Event()
    completed = []

    async def respond(request):
        await asyncio.wait_for(next_page_started.wait(), 2)
        completed.append("11")
        return httpx.Response(200, content=b"first attachment")

    class Blackboard:
        def __init__(self, client):
            self._client = client

        async def _follow_redirects(self, url):
            attempt_id = httpx.URL(url).params["attemptId"]
            if attempt_id == "12":
                next_page_started.set()
            if attempt_id != "11":
                completed.append(attempt_id)
            links = (
                '<ul id="currentAttempt_submissionList"><li><a class="dwnldBtn" '
                'href="/webapps/assignment/download?attempt_id=_11_1&amp;file_id=_21_1&amp;fileName=report.pdf">'
                'Download</a></li></ul>'
                if attempt_id == "11" else ""
            )
            html = f'<div id="currentAttempt_content"><span id="currentAttempt_label">尝试 26-10-12 下午12:17</span>{links}</div>'
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_{attempt_id}_1"))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            work = [
                ({"id": "108611", "name": "Homework"}, {"aid": aid, "uid": aid}, {"student_id": f"PB{int(aid):08d}"})
                for aid in ("11", "12", "13")
            ]
            latest = {("108611", aid): int(aid) for aid in ("11", "12", "13")}
            totals = dict.fromkeys(latest, 1)
            context = _ExportContext(Blackboard(client), tmp_path, asyncio.Semaphore(MAX_REQUESTS), asyncio.Lock(), MAX_REQUESTS)
            rows, file_count = await export([context, context], work, latest, totals)
            assert completed == ["12", "11", "13"]
            assert [row["attempt_id"] for row in rows] == ["_11_1", "_12_1", "_13_1"]
            assert file_count == 1
            assert (tmp_path / rows[0]["saved_path"]).read_bytes() == b"first attachment"

    asyncio.run(exercise())


def test_grading_pages_do_not_share_mutable_current_attempt(tmp_path):
    export = script["_export_attempts"]

    class Blackboard:
        current = None
        active = 0
        peak = 0

        async def _follow_redirects(self, url):
            self.current = httpx.URL(url).params["attemptId"]
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            html = '<div id="currentAttempt_content"><span id="currentAttempt_label">尝试 26-10-12 下午12:17</span></div>'
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_{self.current}_1"))

    async def exercise():
        bb = Blackboard()
        work = [
            ({"id": "108611", "name": "Homework"}, {"aid": aid, "uid": aid}, {})
            for aid in ("11", "12")
        ]
        latest = {("108611", aid): int(aid) for aid in ("11", "12")}
        context = _ExportContext(bb, tmp_path, asyncio.Semaphore(MAX_REQUESTS), asyncio.Lock(), MAX_REQUESTS)
        rows, _ = await export([context, context], work, latest, dict.fromkeys(latest, 1))
        assert bb.peak == 1
        assert [row["attempt_id"] for row in rows] == ["_11_1", "_12_1"]

    asyncio.run(exercise())


def test_independent_grading_sessions_read_different_attempts_in_parallel(tmp_path):
    export = script["_export_attempts"]
    both_started = asyncio.Event()
    started = []

    class Blackboard:
        def __init__(self):
            self.current = None

        async def _follow_redirects(self, url):
            self.current = httpx.URL(url).params["attemptId"]
            started.append(self.current)
            if len(started) == MAX_REQUESTS:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), 2)
            html = '<div id="currentAttempt_content"><span id="currentAttempt_label">尝试 26-10-12 下午12:17</span></div>'
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_{self.current}_1"))

    async def exercise():
        work = [
            ({"id": "108611", "name": "Homework"}, {"aid": aid, "uid": aid}, {})
            for aid in ("11", "12")
        ]
        latest = {("108611", aid): int(aid) for aid in ("11", "12")}
        requests = asyncio.Semaphore(MAX_REQUESTS)
        contexts = [
            _ExportContext(Blackboard(), tmp_path, requests, asyncio.Lock(), MAX_REQUESTS)
            for _ in range(MAX_REQUESTS)
        ]
        rows, _ = await export(contexts, work, latest, dict.fromkeys(latest, 1))
        assert started == ["11", "12"]
        assert [row["attempt_id"] for row in rows] == ["_11_1", "_12_1"]

    asyncio.run(exercise())


def test_multiple_attachments_download_in_parallel_with_global_limit(tmp_path):
    started = []
    active = 0
    peak = 0
    two_started = asyncio.Event()

    async def respond(request):
        nonlocal active, peak
        file_id = request.url.params["file_id"]
        active += 1
        peak = max(peak, active)
        started.append(file_id)
        if len(started) == MAX_REQUESTS:
            two_started.set()
        if len(started) <= MAX_REQUESTS:
            await asyncio.wait_for(two_started.wait(), 2)
        if file_id == "_21_1":
            await asyncio.sleep(0.01)
        active -= 1
        return httpx.Response(200, content=file_id.encode())

    class Blackboard:
        def __init__(self, client):
            self._client = client

        async def _follow_redirects(self, url):
            links = "".join(
                f'<li><a class="dwnldBtn" href="/webapps/assignment/download?attempt_id=_11_1&amp;file_id=_{file_id}_1&amp;fileName={file_id}.txt">Download</a></li>'
                for file_id in (21, 22, 23)
            )
            html = f'<div id="currentAttempt_content"><span id="currentAttempt_label">尝试 26-10-12 下午12:17</span><ul id="currentAttempt_submissionList">{links}</ul></div>'
            return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_11_1"))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            item = ({"id": "108611", "name": "Homework"}, {"aid": "11", "uid": "100"}, {"student_id": "PB12345678"})
            context = _ExportContext(Blackboard(client), tmp_path, asyncio.Semaphore(MAX_REQUESTS), asyncio.Lock(), MAX_REQUESTS)
            rows = await _attempt_rows(context, item, True, 1)
            assert peak == MAX_REQUESTS
            assert started == ["_21_1", "_22_1", "_23_1"]
            assert [row["file_id"] for row in rows] == started
            for row in rows:
                assert (tmp_path / row["saved_path"]).read_bytes() == row["file_id"].encode()

    asyncio.run(exercise())


def test_failed_attempt_cancels_other_in_flight_downloads(tmp_path):
    export = script["_export_attempts"]
    first_started = asyncio.Event()
    first_cancelled = asyncio.Event()

    async def respond(request):
        first_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            first_cancelled.set()

    class Blackboard:
        def __init__(self, client):
            self._client = client

        async def _follow_redirects(self, url):
            attempt_id = httpx.URL(url).params["attemptId"]
            if attempt_id == "11":
                links = ('<ul id="currentAttempt_submissionList"><li><a class="dwnldBtn" '
                         'href="/webapps/assignment/download?attempt_id=_11_1&amp;file_id=_21_1&amp;fileName=report.pdf">'
                         'Download</a></li></ul>')
                html = f'<div id="currentAttempt_content"><span id="currentAttempt_label">尝试 26-10-12 下午12:17</span>{links}</div>'
                return httpx.Response(200, text=html, request=httpx.Request("GET", f"{BASE_URL}?attempt_id=_11_1"))
            await first_started.wait()
            raise RuntimeError("grading detail unavailable")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            work = [
                ({"id": "108611", "name": "Homework"}, {"aid": aid, "uid": aid}, {})
                for aid in ("11", "12")
            ]
            latest = {("108611", aid): int(aid) for aid in ("11", "12")}
            context = _ExportContext(Blackboard(client), tmp_path, asyncio.Semaphore(MAX_REQUESTS), asyncio.Lock(), MAX_REQUESTS)
            with pytest.raises(RuntimeError, match="grading detail unavailable"):
                await asyncio.wait_for(export([context, context], work, latest, dict.fromkeys(latest, 1)), 2)
            assert first_cancelled.is_set()

    asyncio.run(exercise())
