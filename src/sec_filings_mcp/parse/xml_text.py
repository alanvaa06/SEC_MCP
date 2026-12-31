"""XML forms (Form D, 144, N-CEN, 13F cover pages...) as an indented `name: value` outline."""

from lxml import etree

from sec_filings_mcp.parse.sections import Section
from sec_filings_mcp.parse.text import Line, TextDocument

_PARSER = etree.XMLParser(
    resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True, recover=True
)


def parse_xml(body: bytes) -> etree._Element:
    """Parse untrusted XML: no entities, no DTD, no network."""
    return etree.fromstring(body.strip(), _PARSER)


def local_name(element: etree._Element) -> str:
    """Return a tag without its namespace."""
    return etree.QName(element).localname


def is_xml_form(body: bytes) -> bool:
    """Tell an XML form from HTML, including XHTML that opens with an XML declaration."""
    head = body[:2000].lstrip().lower()
    return head.startswith((b"<?xml", b"<ownershipdocument", b"<edgarsubmission")) and (
        b"<html" not in head
    )


def render_xml(body: bytes) -> tuple[TextDocument, list[Section]]:
    """Return the outline, with one section per top-level part of the form."""
    root = parse_xml(body)
    lines: list[Line] = []
    starts: list[tuple[str, int]] = []
    children = [child for child in root if isinstance(child.tag, str)]
    while len(children) == 1 and len(children[0]):
        children = [child for child in children[0] if isinstance(child.tag, str)]
    position = 0
    for child in children:
        starts.append((local_name(child), position))
        before = len(lines)
        _outline(child, lines)
        position += sum(len(line.text) + 1 for line in lines[before:])
    document = TextDocument(lines)
    end = len(document.text)
    bounds = [*(start for _, start in starts), end]
    names: dict[str, int] = {}
    sections = []
    for (name, start), stop in zip(starts, bounds[1:], strict=True):
        names[name] = names.get(name, 0) + 1
        unique = name if names[name] == 1 else f"{name}-{names[name]}"
        sections.append(Section(unique, name, start, stop))
    return document, sections


def _outline(root: etree._Element, lines: list[Line]) -> None:
    to_visit = [(root, 0)]
    while to_visit:
        element, depth = to_visit.pop()
        text = " ".join((element.text or "").split())
        attributes = " ".join(
            f"{etree.QName(str(k)).localname}={v!s}" for k, v in element.attrib.items()
        )
        children = [child for child in element if isinstance(child.tag, str)]
        if not text and not attributes and not children:
            continue
        label = "  " * depth + local_name(element) + (f" [{attributes}]" if attributes else "")
        # Values are often wrapped in a lone <value>: put them on the same line.
        if len(children) == 1 and not len(children[0]) and local_name(children[0]) == "value":
            text, children = " ".join((children[0].text or "").split()), []
        lines.append(Line(f"{label}: {text}" if text else f"{label}:"))
        to_visit.extend((child, depth + 1) for child in reversed(children))
