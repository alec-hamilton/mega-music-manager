"""The Review page: a small local web app for working through Proposals."""

import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import store
from .app import App
from .candidates import format_length
from .downloads import DownloadWorker
from .identify import (
    CorrectionError, Identification, Scope, identify_from_link, identify_track, identify_whole_release, proposal_scope,
)
from .store import Status

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


@dataclass(frozen=True)
class Section:
    html_id: str
    heading: str
    statuses: tuple[Status, ...]
    hidden_when_empty: bool = False


# Page sections, top to bottom.
SECTIONS: list[Section] = [
    Section("stopped", "Stopped: needs you", (Status.STOPPED,), hidden_when_empty=True),
    Section("possibly-owned", "Possibly Owned: the same thing?", (Status.POSSIBLY_OWNED,), hidden_when_empty=True),
    Section("proposals", "Proposals", (Status.PROPOSED,)),
    Section("downloads", "Downloads", (Status.APPROVED, Status.DOWNLOADING)),
    Section("not-found", "Not Found", (Status.NOT_FOUND,)),
    Section("lost", "Lost: taken down before they were recorded", (Status.LOST,), hidden_when_empty=True),
    Section("imported", "Imported", (Status.IMPORTED,)),
    Section("owned", "Owned", (Status.OWNED,)),
    Section("snoozed", "Snoozed until the next Sync", (Status.SNOOZED,)),
    Section("recorded", "Waiting for a Sync", (Status.RECORDED,)),
    Section("rejected", "Rejected", (Status.REJECTED,)),
]

# The Review page polls a Source Item's download status while it's in one of these.
DOWNLOAD_IN_PROGRESS = (Status.APPROVED, Status.DOWNLOADING)
# Source Items in these show their download status.
AFTER_APPROVAL = (*DOWNLOAD_IN_PROGRESS, Status.IMPORTED, Status.STOPPED)

REVIEW_ACTIONS: dict[str, Callable[[sqlite3.Connection, int, datetime], None]] = {
    "approve": store.approve,
    "reject": store.reject,
    "snooze": store.snooze,
    "undo-reject": store.undo_reject,
    "switch": store.switch_scope,  # between Track and Release
    "same": store.settle_owned,  # a Possibly Owned Source Item's Library Track is the same thing
    "different": store.settle_different,  # ...or isn't
    "send-back": store.send_back,  # an Imported Source Item's files were the wrong Tracks
}
# These change what a Source Item has in its Mirrored Playlists, which the background worker rewrites.
REWRITES_MIRRORED = ("same", "send-back")
# These hand work to the background worker: a download, or a new search.
WAKES_WORKER = ("approve", "switch", "different")


def create_review_app(app: App, worker: DownloadWorker) -> FastAPI:
    """The Review page. Serving it runs `worker` in the background, so approving starts a download."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        worker.start()
        yield
        worker.stop()

    web = FastAPI(title="Mega Music Manager", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
    templates.env.globals.update(
        Status=Status,
        Scope=Scope,
        STATUS_LABELS=store.STATUS_LABELS,
        CAN_SEARCH_AGAIN=store.CAN_SEARCH_AGAIN,
        CAN_SWITCH_SCOPE=store.CAN_SWITCH_SCOPE,
        DOWNLOAD_IN_PROGRESS=DOWNLOAD_IN_PROGRESS,
        AFTER_APPROVAL=AFTER_APPROVAL,
    )
    templates.env.filters["duration"] = format_length  # seconds as m:ss

    @contextmanager
    def connection() -> Iterator[sqlite3.Connection]:
        conn = app.connect()
        try:
            yield conn
        finally:
            conn.close()

    @web.get("/", response_class=HTMLResponse)
    def index(request: Request) -> Response:
        with connection() as conn:
            sections = [(section, store.source_items_with_status(conn, *section.statuses)) for section in SECTIONS]
            latest = store.latest_proposed_seq(conn)
        return templates.TemplateResponse(request, "index.html", {"sections": sections, "latest_proposed_seq": latest})

    @web.get("/proposals/newer", response_class=HTMLResponse)
    def newer_proposals(request: Request, after: int) -> Response:
        """Polled while a Sync runs, so Proposals appear as soon as each one is ready."""
        with connection() as conn:
            source_items = store.proposals_ready_after(conn, after)
        latest = max([after, *(s.proposed_seq or 0 for s in source_items)])
        return templates.TemplateResponse(
            request, "_newer.html", {"source_items": source_items, "latest_proposed_seq": latest}
        )

    @web.get("/embed/{video_id}", response_class=HTMLResponse)
    def embed(request: Request, video_id: str) -> Response:
        if not _VIDEO_ID.match(video_id):
            raise HTTPException(404)
        return templates.TemplateResponse(request, "_embed.html", {"video_id": video_id})

    @web.get("/source-items/{seq}/download-status", response_class=HTMLResponse)
    def download_status(request: Request, seq: int) -> Response:
        """Polled while a download is in progress."""
        with connection() as conn:
            source_item = store.source_item_view(conn, seq)
        if source_item is None:
            raise HTTPException(404)
        return templates.TemplateResponse(request, "_download_status.html", {"source_item": source_item})

    @web.get("/source-items/{seq}/card", response_class=HTMLResponse)
    def card(request: Request, seq: int) -> Response:
        """Polled while a Source Item is searched for again, until its new Proposal is ready."""
        with connection() as conn:
            source_item = store.source_item_view(conn, seq)
        if source_item is None:
            raise HTTPException(404)
        return templates.TemplateResponse(request, "_after_action.html", {"source_item": source_item})

    def correct_with(
        request: Request, seq: int, identify: Callable[[sqlite3.Connection, store.SourceItemView], Identification]
    ) -> Response:
        """The user's correction replaces the Identification, and the Source Item is searched for again."""
        error = None
        with connection() as conn:
            source_item = store.source_item_view(conn, seq)
            if source_item is None:
                raise HTTPException(404)
            try:
                identification = identify(conn, source_item)
                scope = proposal_scope(identification, app.settings.max_release_tracks)
                store.correct_identification(conn, seq, identification, scope, app.clock.now())
            except CorrectionError as e:
                error = str(e)
            except store.InvalidTransition as e:
                raise HTTPException(409, str(e)) from e
            source_item = store.source_item_view(conn, seq)
        if error is None:
            worker.wake()
        return after_action(request, source_item, correction_error=error)

    @web.post("/source-items/{seq}/correct")
    def correct(request: Request, seq: int, discogs_link: Annotated[str, Form()]) -> Response:
        """The user pastes a Discogs link: that's the Release."""
        return correct_with(
            request, seq,
            lambda conn, source_item: identify_from_link(
                discogs_link, store.guess_for(conn, seq), app.release_lookup, source_item.duration
            ),
        )

    @web.post("/source-items/{seq}/track")
    def pick_track(request: Request, seq: int, track_index: Annotated[int, Form()]) -> Response:
        """The user picks the Source Item's Track from its Release's tracklist."""

        def identify(_: sqlite3.Connection, source_item: store.SourceItemView) -> Identification:
            if source_item.release is None:
                raise CorrectionError("Paste the Release's Discogs link first")
            return identify_track(source_item.release, track_index)

        return correct_with(request, seq, identify)

    @web.post("/source-items/{seq}/whole-release")
    def pick_whole_release(request: Request, seq: int) -> Response:
        """The user says the video is the whole Release, not one Track on it."""

        def identify(_: sqlite3.Connection, source_item: store.SourceItemView) -> Identification:
            if source_item.release is None:
                raise CorrectionError("Paste the Release's Discogs link first")
            return identify_whole_release(source_item.release)

        return correct_with(request, seq, identify)

    def after_action(request: Request, source_item: store.SourceItemView | None, **context: object) -> Response:
        if request.headers.get("HX-Request") != "true":
            return RedirectResponse("/", status_code=303)
        # htmx swaps this in place of the card or row the action came from.
        return templates.TemplateResponse(request, "_after_action.html", {"source_item": source_item, **context})

    @web.post("/source-items/{seq}/candidate")
    def choose_candidate(seq: int, candidate_id: Annotated[int, Form()]) -> Response:
        with connection() as conn:
            try:
                store.choose_candidate(conn, seq, candidate_id)
            except store.InvalidTransition as e:
                raise HTTPException(409, str(e)) from e
        return Response(status_code=204)

    @web.post("/source-items/{seq}/{action}")
    def review_action(
        request: Request, seq: int, action: str, candidate_id: Annotated[int | None, Form()] = None
    ) -> Response:
        apply = REVIEW_ACTIONS.get(action)
        if apply is None:
            raise HTTPException(404)
        with connection() as conn:
            try:
                if candidate_id is not None:
                    store.choose_candidate(conn, seq, candidate_id)
                apply(conn, seq, app.clock.now())
            except store.InvalidTransition as e:
                raise HTTPException(409, str(e)) from e
            source_item = store.source_item_view(conn, seq)
        if action in REWRITES_MIRRORED and source_item:
            worker.rewrite_mirrored_playlists(source_item.id)
        elif action in WAKES_WORKER:
            worker.wake()
        return after_action(request, source_item)

    return web
