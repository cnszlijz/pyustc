import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser

_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


@dataclass(slots=True)
class HTMLElement:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["HTMLElement | str"] = field(default_factory=list)
    parent: "HTMLElement | None" = field(default=None, repr=False)

    def iter(self, tag: str | None = None) -> Iterator["HTMLElement"]:
        if tag is None or self.tag == tag:
            yield self
        for child in self.children:
            if isinstance(child, HTMLElement):
                yield from child.iter(tag)

    def find(
        self,
        tag: str | None = None,
        *,
        id: str | None = None,
        class_name: str | None = None,
    ) -> "HTMLElement | None":
        for element in self.iter(tag):
            if id is not None and element.attrs.get("id") != id:
                continue
            if class_name is not None and class_name not in element.classes:
                continue
            return element
        return None

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def text(self) -> str:
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, HTMLElement):
                parts.append(child.text())
            else:
                parts.append(child)
        return clean_text(" ".join(parts))


class _HTMLTreeParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = HTMLElement("[document]")
        self._stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        element = HTMLElement(
            tag.lower(),
            {key: value or "" for key, value in attrs},
            parent=self._stack[-1],
        )
        self._stack[-1].children.append(element)
        if element.tag not in _VOID_TAGS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]):
        self.handle_starttag(tag, attrs)
        if self._stack[-1].tag == tag.lower():
            self._stack.pop()

    def handle_endtag(self, tag: str):
        tag = tag.lower()
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str):
        if data:
            self._stack[-1].children.append(data)


def parse_html(html: str) -> HTMLElement:
    parser = _HTMLTreeParser()
    parser.feed(html)
    parser.close()
    return parser.root
