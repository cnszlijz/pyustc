from dataclasses import dataclass, field
from datetime import datetime


@dataclass(slots=True)
class BlackboardLink:
    title: str
    url: str


@dataclass(slots=True)
class BlackboardContentArea:
    id: str
    title: str
    url: str


@dataclass(slots=True)
class BlackboardResource:
    id: str | None
    title: str
    text: str
    url: str | None = None
    links: list[BlackboardLink] = field(default_factory=list)
    raw_text: str = ""


@dataclass(slots=True)
class BlackboardSubmission:
    title: str
    url: str
    attempt_id: str | None = None
    file_id: str | None = None
    file_name: str | None = None
    course_id: str | None = None


@dataclass(slots=True)
class BlackboardAssignment:
    id: str | None
    title: str
    requirements: str
    url: str | None = None
    due_at: datetime | None = None
    due_text: str | None = None
    submitted_at: datetime | None = None
    submitted_text: str | None = None
    points_text: str | None = None
    links: list[BlackboardLink] = field(default_factory=list)
    raw_text: str = ""
    submissions: list[BlackboardSubmission] = field(default_factory=list)


@dataclass(slots=True)
class BlackboardCourse:
    id: str
    name: str
    url: str
    resource_area: BlackboardContentArea | None = None
    assignment_area: BlackboardContentArea | None = None
    resources: list[BlackboardResource] = field(default_factory=list)
    assignments: list[BlackboardAssignment] = field(default_factory=list)

    @property
    def has_content(self) -> bool:
        return bool(self.resource_area or self.assignment_area)
