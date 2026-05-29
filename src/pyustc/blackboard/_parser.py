import re
from dataclasses import replace
from datetime import datetime
from html import unescape
from urllib.parse import parse_qs, urljoin, urlparse

from ._course import (
    BlackboardAssignment,
    BlackboardContentArea,
    BlackboardCourse,
    BlackboardLink,
    BlackboardResource,
    BlackboardSubmission,
)
from ._html import HTMLElement, clean_text, parse_html

COURSE_RESOURCE_TITLE = "课程资源"
ASSIGNMENT_AREA_TITLE = "作业区"
_ASSIGNMENT_UPLOAD_PATH = "/webapps/assignment/uploadAssignment"
_ASSIGNMENT_DOWNLOAD_PATH = "/webapps/assignment/download"
_FULLWIDTH_COLON = "\N{FULLWIDTH COLON}"
_LABEL_COLON_PATTERN = f"[:{_FULLWIDTH_COLON}]"

_DATE_STOP_LABELS = (
    "截止日期",
    "截止时间",
    "到期日期",
    "提交日期",
    "提交时间",
    "已提交",
    "最后提交",
    "分值",
    "满分",
    "状态",
    "成绩",
    "可用日期",
    "作业文件",
    "附加文件",
    "已附加文件",
    "Due Date",
    "Due",
    "Date Submitted",
    "Submitted",
    "Last Submitted",
    "Points Possible",
    "Points",
    "Status",
    "Grade",
    "Available",
    "Assignment Files",
    "Attached Files",
)


def parse_course_list(html: str, base_url: str) -> list[BlackboardCourse]:
    courses: dict[str, BlackboardCourse] = {}
    for root in _parse_html_fragments(html):
        for link in root.iter("a"):
            href = link.attrs.get("href", "").strip()
            url = urljoin(base_url, href)
            parsed = urlparse(url)
            query = parse_qs(parsed.query)
            if parsed.path != "/webapps/blackboard/execute/launcher":
                continue
            if query.get("type", [""])[0] != "Course" or "id" not in query:
                continue

            course_id = query["id"][0]
            if course_id in courses:
                continue
            title = clean_text(link.text() or link.attrs.get("title", ""))
            courses[course_id] = BlackboardCourse(course_id, title, url)
    return list(courses.values())


def parse_ajax_module_params(html: str) -> list[dict[str, str]]:
    modules: list[dict[str, str]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    for match in re.finditer(
        r"parameters:\s*'([^']*action=refreshAjaxModule[^']*)'",
        html,
    ):
        params = {
            key: values[0]
            for key, values in parse_qs(unescape(match.group(1))).items()
        }
        key = tuple(sorted(params.items()))
        if key in seen:
            continue
        modules.append(params)
        seen.add(key)
    return modules


def parse_course_menu(
    html: str, base_url: str
) -> dict[str, BlackboardContentArea]:
    root = parse_html(html)
    menu = root.find(id="courseMenuPalette_contents") or root
    areas: dict[str, BlackboardContentArea] = {}

    for link in menu.iter("a"):
        href = link.attrs.get("href", "").strip()
        url = urljoin(base_url, href)
        parsed = urlparse(url)
        if parsed.path != "/webapps/blackboard/content/listContent.jsp":
            continue
        query = parse_qs(parsed.query)
        if "content_id" not in query:
            continue

        title = clean_text(link.text())
        if title not in {COURSE_RESOURCE_TITLE, ASSIGNMENT_AREA_TITLE}:
            continue
        areas[title] = BlackboardContentArea(query["content_id"][0], title, url)

    return areas


def parse_resource_area(html: str, base_url: str) -> list[BlackboardResource]:
    root = parse_html(html)
    resources: list[BlackboardResource] = []
    for item in _content_items(root):
        title, url = _item_title_and_url(item, base_url)
        if not title:
            continue
        text = _generated_text(item)
        raw_text = item.text()
        resources.append(
            BlackboardResource(
                _content_id(item, url),
                title,
                text,
                url,
                _collect_links(item, base_url),
                raw_text,
            )
        )
    return resources


def parse_assignment_area(html: str, base_url: str) -> list[BlackboardAssignment]:
    root = parse_html(html)
    assignments: list[BlackboardAssignment] = []
    for item in _content_items(root):
        title, url = _assignment_title_and_url(item, base_url)
        if not title:
            continue
        raw_text = item.text()
        requirements = _generated_text(item)
        due_text = _extract_labeled_text(raw_text, ("截止日期", "截止时间", "到期日期", "Due Date", "Due"))
        submitted_text = _extract_labeled_text(
            raw_text,
            ("提交日期", "提交时间", "已提交", "最后提交", "Date Submitted", "Submitted", "Last Submitted"),
        )
        points_text = _normalize_points_text(
            _extract_labeled_text(raw_text, ("分值", "满分", "Points Possible", "Points"))
        )

        assignments.append(
            BlackboardAssignment(
                _content_id(item, url),
                title,
                requirements,
                url,
                parse_blackboard_datetime(due_text),
                due_text,
                parse_blackboard_datetime(submitted_text),
                submitted_text,
                points_text,
                _collect_assignment_links(item, base_url, url),
                raw_text,
                _collect_submissions(item, base_url),
            )
        )
    return assignments


def parse_assignment_detail(
    html: str, base_url: str, assignment: BlackboardAssignment
) -> BlackboardAssignment:
    root = parse_html(html)
    detail_root = _assignment_detail_root(root, assignment)
    raw_text = detail_root.text()
    requirements = _generated_text(detail_root) or assignment.requirements
    due_text = _extract_labeled_text(raw_text, ("截止日期", "截止时间", "到期日期", "Due Date", "Due"))
    submitted_text = _extract_labeled_text(
        raw_text,
        ("提交日期", "提交时间", "已提交", "最后提交", "Date Submitted", "Submitted", "Last Submitted"),
    )
    points_text = _normalize_points_text(
        _extract_labeled_text(raw_text, ("分值", "满分", "Points Possible", "Points"))
    )
    title = _detail_title(detail_root, assignment) or assignment.title
    detail_links = (
        _collect_assignment_links(detail_root, base_url, assignment.url)
        if detail_root is not root or _looks_like_content_item(detail_root)
        else []
    )
    detail_submissions = _collect_submissions(detail_root, base_url)

    return replace(
        assignment,
        title=title,
        requirements=requirements,
        due_at=parse_blackboard_datetime(due_text) or assignment.due_at,
        due_text=due_text or assignment.due_text,
        submitted_at=parse_blackboard_datetime(submitted_text)
        or assignment.submitted_at,
        submitted_text=submitted_text or assignment.submitted_text,
        points_text=points_text or assignment.points_text,
        links=_merge_links(assignment.links, detail_links),
        raw_text=raw_text or assignment.raw_text,
        submissions=_merge_submissions(assignment.submissions, detail_submissions),
    )


def parse_blackboard_datetime(value: str | None) -> datetime | None:
    if not value:
        return None

    value = _normalize_datetime_text(value)
    candidates = [value]
    patterns = (
        r"\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?",
        r"\d{1,2}-\d{1,2}-\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?",
        r"[A-Za-z]+\s+\d{1,2},\s+\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?",
    )
    for pattern in patterns:
        match = re.search(pattern, value, flags=re.IGNORECASE)
        if match:
            candidates.insert(0, match.group(0))

    formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %I:%M:%S %p",
        "%Y-%m-%d %I:%M %p",
        "%m-%d-%Y %H:%M:%S",
        "%m-%d-%Y %H:%M",
        "%m-%d-%Y %I:%M:%S %p",
        "%m-%d-%Y %I:%M %p",
        "%B %d, %Y %H:%M:%S",
        "%B %d, %Y %H:%M",
        "%B %d, %Y %I:%M:%S %p",
        "%B %d, %Y %I:%M %p",
        "%b %d, %Y %H:%M:%S",
        "%b %d, %Y %H:%M",
        "%b %d, %Y %I:%M:%S %p",
        "%b %d, %Y %I:%M %p",
    )

    for candidate in candidates:
        for date_format in formats:
            try:
                return datetime.strptime(candidate, date_format)
            except ValueError:
                pass
    return None


def _content_items(root: HTMLElement) -> list[HTMLElement]:
    container = root.find(id="content_listContainer")
    if container is not None:
        direct_items = [
            child
            for child in container.children
            if isinstance(child, HTMLElement)
            and child.tag == "li"
            and _looks_like_content_item(child)
        ]
        if direct_items:
            return direct_items

    items: list[HTMLElement] = []
    for element in root.iter():
        if not _looks_like_content_item(element) or _has_content_item_parent(element):
            continue
        items.append(element)
    return items


def _looks_like_content_item(element: HTMLElement) -> bool:
    id_attr = element.attrs.get("id", "")
    return id_attr.startswith("contentListItem:") or "liItem" in element.classes


def _has_content_item_parent(element: HTMLElement) -> bool:
    parent = element.parent
    while parent is not None:
        if _looks_like_content_item(parent):
            return True
        parent = parent.parent
    return False


def _item_title_and_url(
    item: HTMLElement, base_url: str
) -> tuple[str, str | None]:
    for tag in ("h3", "h2", "h4"):
        for heading in item.iter(tag):
            link = _first_content_link(heading)
            if link is not None:
                return (
                    clean_text(link.text() or link.attrs.get("title", "")),
                    urljoin(base_url, link.attrs["href"]),
                )

            title = _heading_text(heading)
            if title:
                return title, None

    link = _first_content_link(item)
    if link is not None:
        return (
            clean_text(link.text() or link.attrs.get("title", "")),
            urljoin(base_url, link.attrs["href"]),
        )

    text = item.text()
    return (text.split(" ", 1)[0] if text else "", None)


def _assignment_title_and_url(
    item: HTMLElement, base_url: str
) -> tuple[str, str | None]:
    for tag in ("h3", "h2", "h4"):
        for heading in item.iter(tag):
            title = _heading_text(heading)
            link = _first_assignment_upload_link(heading)
            if link is not None:
                return (
                    clean_text(link.text() or link.attrs.get("title", "") or title),
                    urljoin(base_url, link.attrs["href"]),
                )
            if title:
                fallback_link = _first_assignment_upload_link(item)
                return (
                    title,
                    urljoin(base_url, fallback_link.attrs["href"])
                    if fallback_link is not None
                    else None,
                )

    link = _first_assignment_upload_link(item)
    if link is not None:
        return (
            clean_text(link.text() or link.attrs.get("title", "")),
            urljoin(base_url, link.attrs["href"]),
        )

    text = item.text()
    return (text.split(" ", 1)[0] if text else "", None)


def _heading_text(heading: HTMLElement) -> str:
    parts: list[str] = []
    for child in heading.children:
        if isinstance(child, HTMLElement):
            if _is_heading_control(child):
                continue
            parts.append(child.text())
        else:
            parts.append(child)
    return clean_text(" ".join(parts))


def _is_heading_control(element: HTMLElement) -> bool:
    class_tokens = element.classes
    if class_tokens & {"contextMenuContainer", "cmimg", "reorder", "item_icon"}:
        return True
    role = element.attrs.get("role", "").lower()
    return role in {"button", "menu", "menuitem"}


def _first_content_link(element: HTMLElement) -> HTMLElement | None:
    for link in element.iter("a"):
        href = link.attrs.get("href", "").strip()
        if _is_content_href(href):
            return link
    return None


def _first_assignment_upload_link(element: HTMLElement) -> HTMLElement | None:
    for link in element.iter("a"):
        href = link.attrs.get("href", "").strip()
        if _is_assignment_upload_href(href):
            return link
    return None


def _is_content_href(href: str) -> bool:
    if not href:
        return False
    href_lower = href.lower()
    return not (
        href_lower.startswith("#")
        or href_lower.startswith("javascript:")
        or href_lower.startswith("mailto:")
    )


def _is_assignment_upload_href(href: str) -> bool:
    return _is_content_href(href) and urlparse(href).path == _ASSIGNMENT_UPLOAD_PATH


def _is_assignment_upload_url(url: str) -> bool:
    return urlparse(url).path == _ASSIGNMENT_UPLOAD_PATH


def _is_submission_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.path == _ASSIGNMENT_DOWNLOAD_PATH
        and "attempt_id" in parse_qs(parsed.query)
    )


def _content_id(item: HTMLElement, url: str | None) -> str | None:
    id_attr = item.attrs.get("id", "")
    if id_attr.startswith("contentListItem:"):
        return id_attr.split(":", 1)[1]
    if url:
        query = parse_qs(urlparse(url).query)
        if "content_id" in query:
            return query["content_id"][0]
    return None


def _generated_text(element: HTMLElement) -> str:
    texts = [
        generated.text()
        for generated in element.iter()
        if "vtbegenerated" in generated.classes
    ]
    return max(texts, key=len) if texts else ""


def _collect_links(element: HTMLElement, base_url: str) -> list[BlackboardLink]:
    links: list[BlackboardLink] = []
    seen: set[str] = set()
    for link in element.iter("a"):
        href = link.attrs.get("href", "").strip()
        if not _is_content_href(href):
            continue
        url = urljoin(base_url, href)
        if url in seen:
            continue
        title = clean_text(link.text() or link.attrs.get("title", "") or href)
        links.append(BlackboardLink(title, url))
        seen.add(url)
    return links


def _collect_assignment_links(
    element: HTMLElement, base_url: str, assignment_url: str | None
) -> list[BlackboardLink]:
    links: list[BlackboardLink] = []
    for link in _collect_links(element, base_url):
        if assignment_url is not None and link.url == assignment_url:
            continue
        if _is_assignment_upload_url(link.url) or _is_submission_url(link.url):
            continue
        if _is_assignment_navigation_link(link):
            continue
        links.append(link)
    return links


def _collect_submissions(
    element: HTMLElement, base_url: str
) -> list[BlackboardSubmission]:
    submissions: list[BlackboardSubmission] = []
    seen: set[str] = set()
    for link in element.iter("a"):
        href = link.attrs.get("href", "").strip()
        if not _is_content_href(href):
            continue

        url = urljoin(base_url, href)
        if url in seen or not _is_submission_url(url):
            continue

        query = parse_qs(urlparse(url).query)
        file_name = _first_query_value(query, "fileName", "filename")
        title = clean_text(
            link.text() or link.attrs.get("title", "") or file_name or href
        )
        submissions.append(
            BlackboardSubmission(
                title=title,
                url=url,
                attempt_id=_first_query_value(query, "attempt_id"),
                file_id=_first_query_value(query, "file_id"),
                file_name=file_name,
                course_id=_first_query_value(query, "course_id"),
            )
        )
        seen.add(url)
    return submissions


def _merge_links(
    original_links: list[BlackboardLink], new_links: list[BlackboardLink]
) -> list[BlackboardLink]:
    links = list(original_links)
    seen = {link.url for link in links}
    for link in new_links:
        if link.url not in seen:
            links.append(link)
            seen.add(link.url)
    return links


def _merge_submissions(
    original_submissions: list[BlackboardSubmission],
    new_submissions: list[BlackboardSubmission],
) -> list[BlackboardSubmission]:
    submissions = list(original_submissions)
    seen = {submission.url for submission in submissions}
    for submission in new_submissions:
        if submission.url not in seen:
            submissions.append(submission)
            seen.add(submission.url)
    return submissions


def _is_assignment_navigation_link(link: BlackboardLink) -> bool:
    parsed = urlparse(link.url)
    return (
        parsed.path == "/webapps/blackboard/content/listContent.jsp"
        and link.title in {"确定", "返回", "取消", "OK", "Ok", "Back", "Cancel"}
    )


def _first_query_value(
    query: dict[str, list[str]], *names: str
) -> str | None:
    for name in names:
        values = query.get(name)
        if values:
            return values[0]
    return None


def _assignment_detail_root(
    root: HTMLElement, assignment: BlackboardAssignment
) -> HTMLElement:
    if assignment.id is not None:
        for item in _content_items(root):
            _, item_url = _item_title_and_url(item, assignment.url or "")
            if _content_id(item, item_url) == assignment.id:
                return item

    items = _content_items(root)
    if len(items) == 1:
        return items[0]

    for id_value in (
        "contentPanel",
        "content",
        "contentBox",
        "containerdiv",
        "dataCollectionContainer",
    ):
        element = root.find(id=id_value)
        if element is not None:
            return element
    return root


def _detail_title(root: HTMLElement, assignment: BlackboardAssignment) -> str:
    if not _looks_like_content_item(root):
        return ""

    title, _ = _item_title_and_url(root, assignment.url or "")
    if title and title != assignment.title:
        return title
    return ""


def _extract_labeled_text(text: str, labels: tuple[str, ...]) -> str | None:
    for label in labels:
        match = re.search(
            rf"(?:^|\s){re.escape(label)}\s*{_LABEL_COLON_PATTERN}?\s*",
            text,
            flags=re.IGNORECASE,
        )
        if match is None:
            continue

        start = match.end()
        end = len(text)
        for stop_label in _DATE_STOP_LABELS:
            stop_match = re.search(
                rf"\s{re.escape(stop_label)}\s*{_LABEL_COLON_PATTERN}?",
                text[start:],
                flags=re.IGNORECASE,
            )
            if stop_match is not None and stop_match.start() > 0:
                end = min(end, start + stop_match.start())
        value = text[start:end].strip(f" -:{_FULLWIDTH_COLON}")
        return value or None
    return None


def _normalize_datetime_text(value: str) -> str:
    value = clean_text(value)
    value = re.sub(r"星期[一二三四五六日天]|周[一二三四五六日天]", "", value)
    value = re.sub(
        r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"\b(CST|UTC|GMT)\b", "", value, flags=re.IGNORECASE)
    value = re.sub(r"上午\s*(\d{1,2}:\d{2}(?::\d{2})?)", r"\1 AM", value)
    value = re.sub(r"下午\s*(\d{1,2}:\d{2}(?::\d{2})?)", r"\1 PM", value)
    value = value.replace("上午", " AM ").replace("下午", " PM ")
    value = re.sub(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?", r"\1-\2-\3", value)
    value = value.replace("/", "-").replace(".", "-")
    return clean_text(value)


def _normalize_points_text(value: str | None) -> str | None:
    if value is None:
        return None
    match = re.match(r"\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)?", value)
    return match.group(0) if match else value


def _parse_html_fragments(html: str) -> list[HTMLElement]:
    fragments = [parse_html(html)]
    fragments.extend(
        parse_html(match.group(1))
        for match in re.finditer(r"<!\[CDATA\[(.*?)\]\]>", html, flags=re.DOTALL)
    )
    return fragments
