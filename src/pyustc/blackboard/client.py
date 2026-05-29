import re
from html import unescape
from types import TracebackType
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse

from fake_useragent import UserAgent
from httpx import AsyncClient, HTTPError, Response

from pyustc._url import generate_url, root_url
from pyustc.cas import CASClient

from ._course import BlackboardCourse
from ._parser import (
    ASSIGNMENT_AREA_TITLE,
    COURSE_RESOURCE_TITLE,
    parse_ajax_module_params,
    parse_assignment_area,
    parse_assignment_detail,
    parse_course_list,
    parse_course_menu,
    parse_resource_area,
)

_ua = UserAgent(platforms="desktop")
_NGINX_AUTH_COOKIES = {
    "PHPSESSID",
    "nginx_auth_uid",
    "nginx_auth_expire",
    "nginx_auth_hash",
}
_COURSE_LIST_PATH = "/webapps/portal/execute/tabs/tabAction"
_COURSE_LIST_PARAMS = {"tab_tab_group_id": "_2_1"}


class BlackboardClient:
    """The Blackboard Learn client for USTC."""

    def __init__(self, user_agent: str | None = None):
        self._client = AsyncClient(
            base_url=root_url["blackboard"],
            follow_redirects=False,
            headers={"User-Agent": user_agent or _ua.random},
        )

    @classmethod
    async def create(cls, cas_client: CASClient, user_agent: str | None = None):
        """Create a BlackboardClient instance by logging in through the provided CASClient.

        :param cas_client: The CASClient instance to use for authentication.
        :type cas_client: CASClient
        :param user_agent: User-Agent string to use for the client. If None, a random one will be used.
        :type user_agent: str | None
        """
        return await cls(user_agent).login(cas_client)

    async def __aenter__(self):
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        await self._client.aclose()

    async def login(self, cas_client: CASClient):
        """Login to Blackboard Learn through CAS."""
        await self._login_nginx_auth(cas_client, "/webapps/login/")
        await self._login_blackboard_sso(cas_client)
        return self

    async def get_courses(
        self,
        *,
        load_content: bool = False,
        load_assignment_details: bool = True,
    ):
        """Get all courses shown in the Blackboard course tab.

        :param load_content: Whether to load the ``课程资源`` and ``作业区`` areas for each course.
        :type load_content: bool
        :param load_assignment_details: Whether to fetch each assignment page for richer metadata.
        :type load_assignment_details: bool
        """
        res = await self._client.get(_COURSE_LIST_PATH, params=_COURSE_LIST_PARAMS)
        res = await self._follow_response_redirects(res)
        if res.is_error:
            raise RuntimeError("Failed to get Blackboard course list")

        courses = parse_course_list(res.text, str(res.url))
        for params in parse_ajax_module_params(res.text):
            module_res = await self._client.post(_COURSE_LIST_PATH, data=params)
            if module_res.is_error:
                raise RuntimeError(
                    f"Failed to get Blackboard course module {params.get('modId', '')}"
                )
            courses.extend(parse_course_list(module_res.text, str(module_res.url)))
        courses = list({course.id: course for course in courses}.values())
        if load_content:
            for course in courses:
                await self.load_course(
                    course,
                    load_assignment_details=load_assignment_details,
                )
        return courses

    async def load_course(
        self,
        course: BlackboardCourse | str,
        *,
        load_assignment_details: bool = True,
    ):
        """Load ``课程资源`` and ``作业区`` data for a Blackboard course."""
        if isinstance(course, str):
            url = generate_url(
                "blackboard",
                f"/webapps/blackboard/execute/launcher?type=Course&id={course}",
            )
            course = BlackboardCourse(course, "", url)

        course_page = await self._follow_redirects(course.url)
        if course_page.is_error:
            raise RuntimeError(f"Failed to load Blackboard course {course.id}")

        areas = parse_course_menu(course_page.text, str(course_page.url))
        course.resource_area = areas.get(COURSE_RESOURCE_TITLE)
        course.assignment_area = areas.get(ASSIGNMENT_AREA_TITLE)

        if course.resource_area is not None:
            res = await self._follow_redirects(course.resource_area.url)
            if res.is_error:
                raise RuntimeError(f"Failed to load Blackboard course resources for {course.id}")
            course.resources = parse_resource_area(res.text, str(res.url))

        if course.assignment_area is not None:
            res = await self._follow_redirects(course.assignment_area.url)
            if res.is_error:
                raise RuntimeError(f"Failed to load Blackboard assignments for {course.id}")
            course.assignments = parse_assignment_area(res.text, str(res.url))
            if load_assignment_details:
                course.assignments = [
                    await self._load_assignment_detail(assignment)
                    for assignment in course.assignments
                ]

        return course

    async def _login_nginx_auth(self, cas_client: CASClient, target_path: str):
        target_url = generate_url("blackboard", target_path)
        service = self._nginx_auth_service(target_url)
        ticket = await cas_client.get_ticket(service)
        res = await self._follow_redirects(f"{service}&ticket={ticket}")
        if res.is_error:
            raise RuntimeError("Failed to login to Blackboard nginx_auth")

        cookie_names = {cookie.name for cookie in self._client.cookies.jar}
        if not cookie_names & _NGINX_AUTH_COOKIES:
            raise RuntimeError("Failed to get Blackboard nginx_auth cookies")

    async def _login_blackboard_sso(self, cas_client: CASClient):
        login_page = await self._client.get("/webapps/login/")
        if login_page.is_error:
            raise RuntimeError("Failed to get Blackboard login page")

        service = self._extract_sso_service(login_page.text)
        ticket = await cas_client.get_ticket(service)
        res = await self._follow_redirects(f"{service}&ticket={ticket}")
        if not self._is_logged_in(res):
            raise RuntimeError("Failed to login to Blackboard")

    async def _follow_redirects(self, url: str, max_redirects: int = 12) -> Response:
        res = await self._client.get(url)
        return await self._follow_response_redirects(res, max_redirects)

    async def _follow_response_redirects(
        self, res: Response, max_redirects: int = 12
    ) -> Response:
        for _ in range(max_redirects):
            if not res.has_redirect_location:
                return res
            location = res.headers["Location"]
            res = await self._client.get(urljoin(str(res.url), location))
        raise RuntimeError("Too many redirects")

    async def _load_assignment_detail(self, assignment):
        if assignment.url is None:
            return assignment
        try:
            res = await self._follow_redirects(assignment.url)
        except HTTPError:
            return assignment
        if res.is_error:
            return assignment
        return parse_assignment_detail(res.text, str(res.url), assignment)

    @staticmethod
    def _nginx_auth_service(target_url: str) -> str:
        parsed = urlparse(root_url["blackboard"])
        service_base = urlunparse(("http", parsed.netloc, "/nginx_auth/login.php", "", "", ""))
        return f"{service_base}?next={target_url.encode().hex()}"

    @staticmethod
    def _extract_sso_service(html: str) -> str:
        for match in re.finditer(r"""href=["']([^"']+)["']""", html):
            href = unescape(match.group(1))
            parsed = urlparse(href)
            if parsed.netloc != "passport.ustc.edu.cn" or parsed.path != "/login":
                continue
            service = parse_qs(parsed.query).get("service")
            if service:
                return service[0]
        raise RuntimeError("Failed to get Blackboard SSO service")

    @staticmethod
    def _is_logged_in(res: Response) -> bool:
        return (
            res.url.path == "/webapps/portal/execute/tabs/tabAction"
            and "Blackboard Learn" in res.text
            and "logout" in res.text.lower()
        )
