"""The test harness: drives the app the way the user does, through the CLI commands,
the Review page and the background download worker, with the outside world faked."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from mega_music_manager import cli
from mega_music_manager.app import App
from mega_music_manager.config import Settings, YouTubePlaylist
from mega_music_manager.downloads import DownloadWorker
from mega_music_manager.review import create_review_app

from .fakes import FakeClock, FakeDiscogs, FakeMusic, FakeSoulseek, FakeTitleReader, FakeYouTube

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLdiggin"


class ReviewPage:
    def __init__(self, client: TestClient, html: str) -> None:
        self._client = client
        self._soup = BeautifulSoup(html, "html.parser")

    def titles_in(self, section_id: str) -> list[str]:
        return [el.get_text(strip=True) for el in self._section(section_id).select(".identification")]

    def text_in(self, section_id: str) -> str:
        return " ".join(self._section(section_id).get_text(" ", strip=True).split())

    def chosen_candidate(self, identification: str) -> str:
        """The uploader of the Candidate picked for the Proposal showing `identification`."""
        checked = self._card(identification).select_one("input[name=candidate_id][checked]")
        assert isinstance(checked, Tag), f"no Candidate picked for {identification!r}"
        label = self._soup.find("label", attrs={"for": checked["id"]})
        assert isinstance(label, Tag)
        return label.get_text(strip=True)

    def card_text(self, identification: str) -> str:
        """Everything the Proposal (or row) showing `identification` says."""
        return " ".join(self._card(identification).get_text(" ", strip=True).split())

    def link(self, identification: str, text: str) -> str:
        """Where the link reading `text` on the Proposal showing `identification` goes."""
        link = next((a for a in self._card(identification).find_all("a") if a.get_text(strip=True) == text), None)
        assert isinstance(link, Tag), f"no {text!r} link for {identification!r}"
        return str(link["href"])

    def link_texts(self, identification: str) -> list[str]:
        """What each link on the Proposal (or row) showing `identification` reads."""
        return [a.get_text(strip=True) for a in self._card(identification).find_all("a")]

    def image(self, identification: str, alt: str) -> str:
        image = self._card(identification).find("img", attrs={"alt": alt})
        assert isinstance(image, Tag), f"no {alt!r} image for {identification!r}"
        return str(image["src"])

    def candidates(self, identification: str) -> list[str]:
        """Each Candidate row's text, best first."""
        return [
            " ".join(row.get_text(" ", strip=True).split())
            for row in self._card(identification).select("table.candidates tbody tr.candidate")
        ]

    def candidate_files(self, identification: str, uploader: str) -> list[str]:
        """The text of each row in the list of `uploader`'s Candidate's files, against the tracklist."""
        label = self._card(identification).find("label", string=uploader)
        assert isinstance(label, Tag), f"no Candidate from {uploader!r} for {identification!r}"
        row = label.find_parent("tr")
        files = row.find_next_sibling("tr") if row else None
        assert isinstance(files, Tag) and "candidate-files" in files.get_attribute_list("class"), f"{uploader!r} lists no files"
        return [" ".join(r.get_text(" ", strip=True).split()) for r in files.select("table.files tbody tr")]

    def act(self, identification: str, action: str, **fields: str) -> None:
        """Press the button for `action` on the Source Item showing `identification`, having filled in `fields`."""
        form = self._card(identification).find("form", attrs={"data-action": action})
        assert isinstance(form, Tag), f"no {action!r} action for {identification!r}"
        data = {
            str(i["name"]): str(i.get("value", ""))
            for i in form.find_all("input")
            if isinstance(i, Tag) and i.get("name") and (i.get("type") != "radio" or i.has_attr("checked"))
        }
        assert set(fields) <= set(data), f"the {action!r} form has no field among {sorted(set(fields) - set(data))}"
        response = self._client.post(str(form["action"]), data={**data, **fields})
        assert response.status_code == 200, response.text

    def _section(self, section_id: str) -> Tag:
        section = self._soup.find(id=section_id)
        assert isinstance(section, Tag), f"no section #{section_id} on the Review page"
        return section

    def _card(self, identification: str) -> Tag:
        """The Source Item showing `identification`, or its YouTube title until it has one."""
        card = next(
            (
                el.find_parent(attrs={"data-source-item": True})
                for el in self._soup.select(".identification, .source-title")
                if el.get_text(strip=True) == identification
            ),
            None,
        )
        assert isinstance(card, Tag), f"{identification!r} is not on the Review page"
        return card


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.youtube = FakeYouTube()
        self.title_reader = FakeTitleReader()
        self.discogs = FakeDiscogs()
        self.soulseek = FakeSoulseek()
        self.music = FakeMusic(tmp_path / "Music Media")
        self.clock = FakeClock()
        self.settings = Settings(
            data_dir=tmp_path / "data",
            playlists=[YouTubePlaylist(PLAYLIST_URL)],
            music_media_folder=self.music.media_folder,
        )
        self.app = App(
            settings=self.settings,
            youtube=self.youtube,
            title_reader=self.title_reader,
            release_lookup=self.discogs,
            soulseek=self.soulseek,
            music=self.music,
            clock=self.clock,
        )
        self._worker = DownloadWorker(self.app)
        # The client isn't entered as a context manager, so the app's lifespan never starts the
        # worker's background thread: tests run the worker step by step with work().
        self._client = TestClient(create_review_app(self.app, self._worker))

    def run(self, *argv: str) -> None:
        assert cli.main(list(argv), app=self.app) == 0

    def review(self) -> ReviewPage:
        response = self._client.get("/")
        assert response.status_code == 200, response.text
        return ReviewPage(self._client, response.text)

    def work(self) -> None:
        """Let the background worker deal with everything approved so far."""
        self._worker.run_pending()

    def staging_files(self) -> list[str]:
        staging = self.settings.staging_dir
        return sorted(p.name for p in staging.rglob("*") if p.is_file()) if staging.exists() else []


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)
