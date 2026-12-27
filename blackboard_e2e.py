"""End-to-end smoke test for downstream Blackboard usage."""

import argparse
import asyncio
import os

from pyustc import BlackboardClient, CASClient
from pyustc.blackboard import (
    BlackboardAssignment,
    BlackboardCourse,
    BlackboardResource,
)


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be >= 1")
    return parsed


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Login through CAS, fetch Blackboard courses, then load course resources "
            "and assignments. CAS credentials are read by CASClient.login_by_pwd()."
        )
    )
    parser.add_argument(
        "--max-courses",
        type=_positive_int,
        default=None,
        help="Only enter and parse the first N courses.",
    )
    parser.add_argument(
        "--max-items",
        type=_positive_int,
        default=5,
        help="Maximum resources and assignments to print for each course.",
    )
    parser.add_argument(
        "--max-text",
        type=_positive_int,
        default=240,
        help="Maximum text length for resource and assignment descriptions.",
    )
    parser.add_argument(
        "--skip-assignment-details",
        action="store_true",
        help="Only parse assignment list pages, without entering each assignment.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Overall timeout in seconds.",
    )
    parser.add_argument(
        "--trust-env-proxy",
        action="store_true",
        help="Keep HTTP(S)/SOCKS proxy environment variables for httpx.",
    )
    return parser.parse_args()


def _clip(text: str | None, limit: int) -> str:
    if not text:
        return ""
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3] + "..."


def _format_time(value) -> str:
    return value.isoformat(sep=" ") if value is not None else "-"


def _disable_proxy_env():
    proxy_names = (
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    )
    removed = [name for name in proxy_names if name in os.environ]
    for name in removed:
        del os.environ[name]
    if removed:
        print(f"proxy_env: disabled {', '.join(removed)}")


def _print_resource(resource: BlackboardResource, index: int, max_text: int):
    print(f"    resource[{index}] {resource.title}")
    print(f"      id: {resource.id or '-'}")
    if resource.url:
        print(f"      url: {resource.url}")
    if resource.text:
        print(f"      text: {_clip(resource.text, max_text)}")
    if resource.links:
        print(f"      links: {len(resource.links)}")
        for link in resource.links[:3]:
            print(f"        - {link.title}: {link.url}")


def _print_assignment(assignment: BlackboardAssignment, index: int, max_text: int):
    print(f"    assignment[{index}] {assignment.title}")
    print(f"      id: {assignment.id or '-'}")
    if assignment.url:
        print(f"      url: {assignment.url}")
    print(f"      due_at: {_format_time(assignment.due_at)}")
    if assignment.due_text:
        print(f"      due_text: {_clip(assignment.due_text, max_text)}")
    print(f"      submitted_at: {_format_time(assignment.submitted_at)}")
    if assignment.submitted_text:
        print(f"      submitted_text: {_clip(assignment.submitted_text, max_text)}")
    if assignment.points_text:
        print(f"      points: {assignment.points_text}")
    if assignment.requirements:
        print(f"      requirements: {_clip(assignment.requirements, max_text)}")
    if assignment.links:
        print(f"      links: {len(assignment.links)}")
        for link in assignment.links[:3]:
            print(f"        - {link.title}: {link.url}")
    if assignment.submissions:
        print(f"      submissions: {len(assignment.submissions)}")
        for submission in assignment.submissions[:3]:
            print(
                "        - "
                f"{submission.title}: attempt={submission.attempt_id or '-'}, "
                f"file={submission.file_id or '-'}, url={submission.url}"
            )


def _print_course(course: BlackboardCourse, index: int, args: argparse.Namespace):
    print(f"\ncourse[{index}] {course.name}")
    print(f"  id: {course.id}")
    print(f"  url: {course.url}")
    print(
        "  areas: "
        f"resource={course.resource_area.title if course.resource_area else '-'}, "
        f"assignment={course.assignment_area.title if course.assignment_area else '-'}"
    )
    print(f"  resource_count: {len(course.resources)}")
    for item_index, resource in enumerate(course.resources[: args.max_items], 1):
        _print_resource(resource, item_index, args.max_text)
    print(f"  assignment_count: {len(course.assignments)}")
    for item_index, assignment in enumerate(course.assignments[: args.max_items], 1):
        _print_assignment(assignment, item_index, args.max_text)


async def _run(args: argparse.Namespace):
    print("stage: cas_login")
    async with CASClient.load_token("token.json") as cas:
        print("stage: blackboard_login")
        async with await BlackboardClient.create(cas) as blackboard:
            print("stage: get_courses")
            courses = await blackboard.get_courses()
            selected_courses = courses[: args.max_courses]
            print(f"course_count: {len(courses)}")
            print(f"selected_course_count: {len(selected_courses)}")

            required_ids=["_33444_1", "_28647_1", "_33455_1", "_30222_1",
                          "_33040_1","_34238_1", "_35860_1", "_33083_1", "_30550_1",
                          "_30773_1", "_32477_1", "_26546_1", "_33449_1"]
            for index, course in enumerate(selected_courses, 1):
                if course.id not in required_ids:
                    continue
                print(f"stage: load_course {index}/{len(selected_courses)} {course.id}")
                await blackboard.load_course(
                    course,
                    load_assignment_details=not args.skip_assignment_details,
                )
                if course.resources or course.assignments:
                    # print(course.id, len(course.resources), len(course.assignments))
                    _print_course(course, index, args)


async def _run_with_timeout(args: argparse.Namespace):
    async with asyncio.timeout(args.timeout):
        await _run(args)


def main() -> int:
    args = _parse_args()
    if not args.trust_env_proxy:
        _disable_proxy_env()
    try:
        asyncio.run(_run_with_timeout(args))
    except TimeoutError:
        print(f"error: E2E timed out after {args.timeout} seconds")
        return 124
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
