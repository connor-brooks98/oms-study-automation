"""The Hub's MCP server: ``oms-hub mcp``.

An assistant on the same computer (School Scout) starts it over stdio to see which
lectures lack files, hand over the files it downloaded, and follow them. It only
talks to the running Hub's own web routes on loopback, so every upload passes the
same checks as one made in the browser. It cannot replace, confirm, discard or
delete anything: those stay with the owner, in the Hub.
"""

import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, Self

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from oms_hub.document_processing.lecture_intake import (
    SLIDE_UPLOAD_SUFFIXES,
    SUPPORTED_LECTURE_SUFFIXES,
)
from oms_hub.domain import V2StepName
from oms_hub.lecture_materials import REMOVED_DETAIL

FileKind = Literal["slides", "transcripts"]
STEPS: dict[FileKind, tuple[str, ...]] = {
    "slides": tuple(
        name.value
        for name in V2StepName
        if name.value.startswith("slides_") or name is V2StepName.PDF_CONVERTED
    ),
    "transcripts": tuple(name.value for name in V2StepName if name.value.startswith("transcript_")),
}
SUFFIXES: dict[FileKind, tuple[str, ...]] = {
    "slides": SLIDE_UPLOAD_SUFFIXES,
    "transcripts": SUPPORTED_LECTURE_SUFFIXES,
}
OWNER_STATES = {"quarantined", "awaiting_confirmation", "needs_review", "failed"}
# MacRemote cuts long answers off without telling the assistant; the spring's 232
# lectures were too many. The largest course has about 50.
MOST_ROWS = 100
_BATCH_ID = re.compile(r"[0-9a-fA-F-]{36}")
INSTRUCTIONS = (
    "Study Hub keeps Connor's lecture slides and transcripts. Call list_lectures for one "
    "subject at a time to find a lecture's id and what it is missing, "
    "upload_file once per file, then upload_status until the upload is done. "
    "Study Hub cleans transcripts, makes the PDF, names and files "
    "everything itself, so upload the files exactly as downloaded. If a lecture's subject, "
    "number and title do not all match the file, do not guess: tell Connor."
)


class HubError(ToolError):
    """The Hub is not running or refused a request; the text is shown to the assistant."""


class HubClient:
    def __init__(self, base_url: str, client: httpx.Client | None = None) -> None:
        # trust_env off: a proxy setting must never carry lecture files off the computer.
        self._client = client or httpx.Client(base_url=base_url, timeout=120.0, trust_env=False)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._client.close()

    def lectures(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self._send("GET", "/api/lectures")
        return found

    def upload(self, kind: FileKind, lecture_id: int, path: Path) -> str:
        with path.open("rb") as file:
            answer = self._send(
                "POST",
                f"/uploads/{kind}",
                data={"lecture_id": str(lecture_id)},
                files={"files": (path.name, file)},
            )
        return str(answer["batch_id"])

    def batch(self, batch_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self._send("GET", f"/api/upload-batches/{batch_id}")
        return found

    def _send(self, method: str, url: str, **options: Any) -> Any:
        try:
            response = self._client.request(method, url, **options)
        except httpx.TimeoutException as error:
            raise HubError(
                "Study Hub took too long to answer. The request may still have gone through: "
                "check list_lectures before trying again."
            ) from error
        except httpx.HTTPError as error:
            raise HubError("Study Hub did not answer. It may not be running.") from error
        if response.is_success:
            return response.json()
        raise HubError(f"Study Hub refused this: {_reason(response)}")


def _reason(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"error {response.status_code}"
    if isinstance(body, dict):
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            return "; ".join(
                str(item.get("detail", item)) if isinstance(item, dict) else str(item)
                for item in errors
            )
        if body.get("detail"):
            return str(body["detail"])
    return f"error {response.status_code}"


def _file_state(lecture: dict[str, Any], kind: FileKind) -> str:
    """``missing``, ``in progress``, ``filed``, ``needs Connor`` or ``removed by Connor``."""
    steps = [step for step in lecture["steps"] if step["name"] in STEPS[kind]]
    statuses = {step["status"] for step in steps}
    if any(step["detail"] == REMOVED_DETAIL for step in steps):
        return "removed by Connor"
    if statuses & {"failed", "needs_review"}:
        return "needs Connor"
    if steps and statuses <= {"complete", "skipped"}:
        return "filed"
    return "missing" if statuses <= {"waiting"} else "in progress"


def lecture_summaries(lectures: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {lecture["id"]: lecture for lecture in lectures}
    found = []
    for lecture in by_id.values():
        # One slide deck serves every hour of a combined lecture, kept on the first hour.
        holder = by_id.get(lecture.get("combined_into_id"), lecture)
        found.append(
            {
                "lecture_id": lecture["id"],
                "subject": lecture["subject"],
                "exam": lecture["exam_number"],
                "lecture": lecture["lecture_number"],
                "title": lecture["topic"],
                "lecturer": lecture["lecturer"],
                "scheduled": lecture["scheduled_start_utc"],
                "slides": _file_state(holder, "slides"),
                "transcript": _file_state(lecture, "transcripts"),
            }
        )
    return sorted(found, key=lambda row: (row["subject"], row["exam"], row["lecture"]))


def build_server(hub: HubClient) -> FastMCP:
    server = FastMCP("study-hub", instructions=INSTRUCTIONS, log_level="WARNING")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def list_lectures(
        subject: str = "", exam: int | None = None, missing_only: bool = False
    ) -> list[dict[str, Any]]:
        """Lectures in Study Hub, and whether each has its slides and transcript.

        Ask for one subject at a time: more than 100 lectures are refused, with the
        subjects to choose from. subject matches any part of the course name;
        missing_only keeps lectures that still lack slides or a transcript.
        """
        rows = [
            row
            for row in lecture_summaries(hub.lectures())
            if subject.strip().casefold() in row["subject"].casefold()
            and exam in (None, row["exam"])
            and (not missing_only or "missing" in (row["slides"], row["transcript"]))
        ]
        if len(rows) > MOST_ROWS:
            counts = Counter(row["subject"] for row in rows)
            raise HubError(
                f"{len(rows)} lectures are too many for one answer. Ask again for each subject: "
                + ", ".join(f"{name} ({count})" for name, count in counts.items())
            )
        return rows

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def upload_file(lecture_id: int, kind: FileKind, path: str) -> dict[str, Any]:
        """Give Study Hub one downloaded file for a lecture.

        path is the full path of the file on this computer. Only a lecture whose
        file is missing takes one; Connor replaces files in Study Hub.
        Returns an upload_id for upload_status.
        """
        file = Path(path).expanduser()
        if not file.is_absolute():
            raise HubError("Give the file's full path.")
        if file.suffix.casefold() not in SUFFIXES[kind]:
            raise HubError(f"Study Hub takes {kind} as {', '.join(SUFFIXES[kind])}.")
        if not file.is_file():
            raise HubError(f"There is no file at {file}.")
        row = next(
            (row for row in lecture_summaries(hub.lectures()) if row["lecture_id"] == lecture_id),
            None,
        )
        if row is None:
            raise HubError("There is no lecture with that id. Use list_lectures.")
        state = row["slides" if kind == "slides" else "transcript"]
        name = f"{row['subject']} Lecture {row['lecture']}: {row['title']}"
        if state != "missing":
            raise HubError(f"{name} needs no {kind} ({state}), so nothing was uploaded.")
        return {"upload_id": hub.upload(kind, lecture_id, file), "lecture": name}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def upload_status(upload_id: str) -> dict[str, Any]:
        """Whether an upload is finished, still being processed, or needs Connor."""
        if not _BATCH_ID.fullmatch(upload_id):
            raise HubError("That is not an upload_id from upload_file.")
        files = [
            {
                "file": item["original_filename"],
                "state": item["state"],
                "error": item["error"],
            }
            for item in hub.batch(upload_id)["items"]
        ]
        states = {file["state"] for file in files}
        return {
            "done": bool(files) and states <= {"complete"},
            "needs_connor": bool(states & OWNER_STATES),
            "files": files,
        }

    return server
