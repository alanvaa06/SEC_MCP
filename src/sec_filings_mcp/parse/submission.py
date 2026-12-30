"""The complete submission text file: every document of a filing, one after another.

Filings from the 1990s exist only in this form, and it is where XBRL and older attachments can
always be found.
"""

import re
from dataclasses import dataclass

_DOCUMENT = re.compile(rb"<DOCUMENT>(.*?)</DOCUMENT>", re.S)
_HEADER = re.compile(rb"^<(TYPE|SEQUENCE|FILENAME|DESCRIPTION)>([^\r\n]*)", re.M)
_BODY = re.compile(rb"<TEXT>\r?\n?(.*?)\r?\n?</TEXT>", re.S)
_WRAPPERS = (b"XML", b"XBRL", b"PDF")


@dataclass(frozen=True, slots=True)
class SubmittedDocument:
    """One document as it was submitted."""

    type: str
    sequence: int
    name: str
    description: str
    body: bytes


def split_submission(submission: bytes) -> list[SubmittedDocument]:
    """Split a submission into its documents."""
    documents = []
    for match in _DOCUMENT.finditer(submission):
        block = match.group(1)
        body = _BODY.search(block)
        head = block[: body.start()] if body else block
        fields = {
            name.decode(): value.decode("latin-1").strip() for name, value in _HEADER.findall(head)
        }
        content = body.group(1).strip() if body else b""
        for name in _WRAPPERS:
            if content.startswith(b"<%b>" % name) and content.endswith(b"</%b>" % name):
                content = content[len(name) + 2 : -len(name) - 3].strip()
        sequence = fields.get("SEQUENCE", "0")
        documents.append(
            SubmittedDocument(
                type=fields.get("TYPE", ""),
                sequence=int(sequence) if sequence.isdecimal() else 0,
                name=fields.get("FILENAME", ""),
                description=fields.get("DESCRIPTION", ""),
                body=content,
            )
        )
    return documents
