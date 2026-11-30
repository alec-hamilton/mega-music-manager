"""Scenario tests, from the v1 spec's Testing Decisions."""

from mega_music_manager.titles import TitleGuess

from .conftest import PLAYLIST_URL, World
from .fakes import aac_in_m4a, cover_art, folder, lossless, mp3, picture, release, video, without_tags


def test_a_track_from_a_small_release_is_proposed_as_the_whole_release_and_lands_in_music_tagged(world: World) -> None:
    """Scenario 1, full version: each playlist entry is identified (fake title reader, fake Discogs) and
    proposed as its whole Release; approving leads to MP3 320 files tagged from the Release, with its
    cover, in Music. The Mirrored Playlist gets only the entry's own Track from an Expanded Release,
    and every Track of a full-Release video, in YouTube order whatever order they were approved in.
    Each folder Candidate lists its files against the tracklist; a folder whose file names give nothing
    away is offered only if its lengths fit."""
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [
            video("aaa", "ARTIST ONE - second track (club mix) [LO-001]", description="Label One, 1994. Side A2."),
            video("bbb", "Artist Two - The Album (full LP)", description="00:00 Opening\n04:00 Middle\n08:00 Closing", duration=720),
        ],
    )
    world.title_reader.reads(
        "ARTIST ONE - second track (club mix) [LO-001]",
        TitleGuess(
            artist="Artist One", title="Second Track", mix="Club Mix", label="Label One",
            catalogue_number="LO-001", year=1994,
        ),
    )
    world.title_reader.reads("Artist Two - The Album (full LP)", TitleGuess("Artist Two", "The Album", full_release=True))
    world.discogs.add(
        release(
            101, "Artist One", "The First EP", ["First Track", "Second Track (Club Mix)", "Second Track (Dub)"],
            label="Label One", catalogue_number="LO-001", year=1994,
        ),
        release(202, "Artist Two", "The Album", ["Opening", "Middle", "Closing"], label="Label Two", year=1996),
    )
    world.soulseek.share_release(
        "Artist One",
        "The First EP",
        folder("halfway", "@@music\\Artist One - The First EP", ["02 Second Track (Club Mix).mp3"], bitrate=320),
        folder(
            "vinylfan",
            "@@rips\\Artist One - The First EP (1994) [FLAC]",
            ["01 First Track.flac", "02 Second Track (Club Mix).flac", "03 Second Track (Dub).flac", "folder.jpg"],
        ),
    )
    world.soulseek.share_release(
        "Artist Two", "The Album",
        # Another album that happens to have three Tracks too: its file names give nothing away, and its
        # lengths don't fit, so it isn't offered.
        folder("beatfan", "@@beats\\Beatmaker - The Album Vol 2", ["01 bt.mp3", "02 bt.mp3", "03 bt.mp3"], bitrate=320, length=95),
        folder("mp3fan", "@@mp3\\Artist Two - The Album", ["1-opening.mp3", "2-middle.mp3", "3-closing.mp3"], bitrate=320),
    )

    world.run("sync")

    page = world.review()
    assert page.titles_in("proposals") == ["Artist Two – The Album", "Artist One – Second Track (Club Mix)"]
    ep = page.card_text("Artist One – Second Track (Club Mix)")
    for shown in ("Whole Release", "The First EP", "Label One LO-001", "1994", "First Track", "Second Track (Dub)"):
        assert shown in ep
    assert page.link("Artist One – Second Track (Club Mix)", "Discogs") == "https://www.discogs.com/release/101"
    assert page.image("Artist One – Second Track (Club Mix)", "Cover") == "https://i.discogs.com/101.jpg"
    # The incomplete folder isn't offered while a complete one exists.
    assert [row.split()[0] for row in page.candidates("Artist One – Second Track (Club Mix)")] == ["vinylfan"]
    assert "Length Release 12:00" in ep
    # Each file of a folder, beside the Track it was matched to, so the user can check them before approving.
    assert page.candidate_files("Artist One – Second Track (Club Mix)", "vinylfan") == [
        "01 First Track.flac 4:00 1 First Track 4:00",
        "02 Second Track (Club Mix).flac 4:00 2 Second Track (Club Mix) 4:00",
        "03 Second Track (Dub).flac 4:00 3 Second Track (Dub) 4:00",
    ]
    assert [row.split()[0] for row in page.candidates("Artist Two – The Album")] == ["mp3fan"]

    page.act("Artist Two – The Album", "approve")
    world.work()
    world.review().act("Artist One – Second Track (Club Mix)", "approve")
    world.work()

    assert world.review().titles_in("imported") == ["Artist Two – The Album", "Artist One – Second Track (Club Mix)"]
    for number, title in enumerate(["First Track", "Second Track (Club Mix)", "Second Track (Dub)"], start=1):
        track = world.music.track("Artist One", title)
        assert (track.file.suffix, track.bitrate, track.is_cbr) == (".mp3", 320, True)
        assert track.file.is_relative_to(world.music.media_folder)
        assert track.release_tags == {
            "album": "The First EP", "album artist": "Artist One", "track": f"{number}/3", "year": "1994",
            "label": "Label One", "catalogue number": "LO-001",
        }
        assert track.cover == cover_art(101)
    for number, title in enumerate(["Opening", "Middle", "Closing"], start=1):
        track = world.music.track("Artist Two", title)
        assert track.bitrate == 320
        assert track.release_tags == {
            "album": "The Album", "album artist": "Artist Two", "track": f"{number}/3", "year": "1996",
            "label": "Label Two",
        }
        assert track.cover == cover_art(202)
    assert world.music.playlist("YouTube", "Diggin'") == [
        "Artist One – Second Track (Club Mix)", "Artist Two – Opening", "Artist Two – Middle", "Artist Two – Closing",
    ]
    assert world.staging_files() == []  # the FLAC originals and the folder's picture are gone too


def test_a_release_discogs_does_not_list_takes_its_tracklist_from_an_uploaders_folder(world: World) -> None:
    """Scenario 1, for Releases Discogs doesn't list (common for brand-new digital ones): when the guess
    names the Release, or the video is a full Release, the uploader's folder of it with the most audio
    files gives its tracklist, and the Source Item is proposed as the whole Release. Approving leads to
    MP3 320 files tagged from the guess and from each file's own tags (or else its name), with the
    folder's cover, in Music. Of a partly Owned Release only the missing Tracks go in. The Mirrored
    Playlist gets the entry's own Track from an Expanded Release, and every Track of a full-Release video.
    A Track the folder holds twice, in two formats, counts and is imported once."""
    world.music.has("Artist Two", "Middle", album="Greatest Hits")
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [video("aaa", "Other Joe - Inhale the Mist"), video("bbb", "Artist Two - The Album (full LP)", duration=720)],
    )
    world.title_reader.reads(
        "Other Joe - Inhale the Mist",
        TitleGuess(
            artist="Other Joe", title="Inhale the Mist", release_title="The Best Is Yet to Come", label="Theory Therapy",
            catalogue_number="TT014", year=2026,
        ),
    )
    world.title_reader.reads("Artist Two - The Album (full LP)", TitleGuess("Artist Two", "The Album", full_release=True))
    web_folder = "@@flac\\Other_Joe-The_Best_Is_Yet_To_Come-(TT014)-WEB-FLAC-2026"
    world.soulseek.share_release(
        "Other Joe",
        "The Best Is Yet to Come",
        # Named like the Release, but without its Track: it neither gives the tracklist nor is offered.
        folder("mixfan", "@@mixes\\Other Joe - The Best Is Yet to Come (DJ Mix)", [f"0{n} Part {n}.mp3" for n in range(1, 5)], bitrate=320),
        folder("halfway", "@@mp3\\Other Joe - The Best Is Yet to Come", ["01 Inhale the Mist.mp3", "02 Exhale.mp3"], bitrate=320),
        # Each Track twice, in FLAC and again as MP3 in a subfolder: one Track all the same.
        folder(
            "webfan",
            web_folder,
            [
                *(f"{subfolder}{name}.{extension}"
                  for subfolder, extension in (("", "flac"), ("[mp3]\\", "mp3"))
                  for name in ("01-other_joe-inhale_the_mist", "02-other_joe-exhale", "other_joe-the_best_is_yet_to_come")),
                "cover.jpg",
            ],
            bitrate=320,
            tagged={
                "01-other_joe-inhale_the_mist.flac": ("Inhale the Mist", 1),
                "other_joe-the_best_is_yet_to_come.flac": ("The Best Is Yet to Come", 3),
            },
        ),
    )
    world.soulseek.share_release(
        "Artist Two",
        "The Album",
        folder("partial", "@@mp3\\Artist Two - The Album", ["01 Opening.mp3", "02 Middle.mp3"], bitrate=320),
        folder("mp3fan", "@@mp3\\Artist Two - The Album (2026)", ["01 Opening.mp3", "02 Middle.mp3", "03 Closing.mp3"], bitrate=320),
    )

    world.run("sync")

    page = world.review()
    assert page.titles_in("proposals") == ["Artist Two – The Album", "Other Joe – Inhale the Mist"]
    card = page.card_text("Other Joe – Inhale the Mist")
    for shown in (
        "On The Best Is Yet to Come", "Theory Therapy TT014 · 2026", "Whole Release · 3 Tracks",
        "Not on Discogs: tracklist from the uploader's folder Other_Joe-The_Best_Is_Yet_To_Come-(TT014)-WEB-FLAC-2026",
        "1 inhale the mist 4:00", "2 exhale 4:00", "3 the best is yet to come 4:00",
    ):
        assert shown in card
    assert "Unsure" not in card
    assert "Discogs" not in page.link_texts("Other Joe – Inhale the Mist")
    # The incomplete folder isn't offered while a complete one exists.
    assert [row.split()[0] for row in page.candidates("Other Joe – Inhale the Mist")] == ["webfan"]
    assert "Whole Release · 3 Tracks" in page.card_text("Artist Two – The Album")
    assert [row.split()[0] for row in page.candidates("Artist Two – The Album")] == ["mp3fan"]

    page.act("Other Joe – Inhale the Mist", "approve")
    page.act("Artist Two – The Album", "approve")
    world.work()

    assert world.review().titles_in("imported") == ["Artist Two – The Album", "Other Joe – Inhale the Mist"]
    from_the_guess = {
        "album": "The Best Is Yet to Come", "album artist": "Other Joe", "year": "2026", "label": "Theory Therapy",
        "catalogue number": "TT014",
    }
    # Titles and numbers from the files' own tags where they have them, or else their names.
    for number, title in enumerate(["Inhale the Mist", "exhale", "The Best Is Yet to Come"], start=1):
        track = world.music.track("Other Joe", title)
        assert (track.file.suffix, track.bitrate, track.is_cbr) == (".mp3", 320, True)
        assert track.file.is_relative_to(world.music.media_folder)
        assert track.release_tags == {**from_the_guess, "track": f"{number}/3"}
        assert track.cover == picture(f"{web_folder}\\cover.jpg")
    assert world.music.track("Artist Two", "Closing").release_tags == {"album": "The Album", "album artist": "Artist Two", "track": "3/3"}
    assert world.music.track("Artist Two", "Middle").album == "Greatest Hits"  # not imported a second time
    assert world.music.playlist("YouTube", "Diggin'") == [
        "Other Joe – Inhale the Mist", "Artist Two – Opening", "Artist Two – Middle", "Artist Two – Closing",
    ]
    assert world.staging_files() == []


def test_what_the_user_corrects_or_switches_in_review_is_what_lands_in_music(world: World) -> None:
    """Scenario 1, as Review changes it: an unsure Identification is flagged, and pasting a Discogs
    link corrects it, with the Proposal, Candidates and tags following. A Track from a Release of more
    than 30 Tracks is proposed alone, and switched to its whole Release, an incomplete one, flagged."""
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [video("aaa", "dj someone - untitled b2 (white label)"), video("bbb", "Comp Artist - Compiled Track")],
    )
    world.title_reader.reads("dj someone - untitled b2 (white label)", TitleGuess("DJ Someone", "Untitled B2", confidence="low"))
    compilation = [(f"Artist {n}", f"Cut {n}") for n in range(1, 32)]
    compilation[4] = ("Comp Artist", "Compiled Track")
    world.discogs.add(
        release(303, "Someone", "Untitled", ["Untitled A1", "Untitled B2"], label="White", catalogue_number="WHITE 1", year=1999),
        release(404, "Various", "Huge Comp", list(compilation), label="Comp Records", year=2001),
    )
    world.soulseek.share_release("Someone", "Untitled", folder("whitefan", "@@vinyl\\Someone - Untitled", ["a1.flac", "b2.flac"]))
    world.soulseek.share("Comp Artist", "Compiled Track", mp3("trackfan"))
    world.soulseek.share_release(
        None, "Huge Comp",
        folder("compfan", "@@comps\\Huge Comp", [f"{n:02d} {a} - {t}.mp3" for n, (a, t) in enumerate(compilation[:30], 1)], bitrate=320),
    )

    world.run("sync")

    page = world.review()
    assert page.titles_in("not-found") == ["DJ Someone – Untitled B2"]
    assert "Unsure: the video's title was hard to read (low confidence); not found on Discogs" in page.card_text("DJ Someone – Untitled B2")
    assert page.titles_in("proposals") == ["Comp Artist – Compiled Track"]
    assert "Just the Track · its Release has 31 Tracks" in page.card_text("Comp Artist – Compiled Track")
    assert [row.split()[0] for row in page.candidates("Comp Artist – Compiled Track")] == ["trackfan"]

    page.act("DJ Someone – Untitled B2", "correct", discogs_link="https://www.discogs.com/release/303-Someone-Untitled")
    world.review().act("Comp Artist – Compiled Track", "switch")
    world.work()

    page = world.review()
    assert page.titles_in("proposals") == ["Comp Artist – Compiled Track", "Someone – Untitled B2"]
    assert "Unsure" not in page.card_text("Someone – Untitled B2")
    assert "Whole Release · 2 Tracks" in page.card_text("Someone – Untitled B2")
    assert [row.split()[0] for row in page.candidates("Someone – Untitled B2")] == ["whitefan"]
    assert "Whole Release · 31 Tracks" in page.card_text("Comp Artist – Compiled Track")
    assert page.candidates("Comp Artist – Compiled Track")[0].startswith("compfan")
    assert "incomplete: 30 of 31 Tracks" in page.candidates("Comp Artist – Compiled Track")[0]

    page.act("Someone – Untitled B2", "approve")
    page.act("Comp Artist – Compiled Track", "approve")
    world.work()

    assert world.music.track("Someone", "Untitled B2").release_tags == {
        "album": "Untitled", "album artist": "Someone", "track": "2/2", "year": "1999", "label": "White",
        "catalogue number": "WHITE 1",
    }
    assert world.music.track("Someone", "Untitled A1").release_tags["track"] == "1/2"
    assert world.music.track("Artist 30", "Cut 30").release_tags["album artist"] == "Various"
    compiled = world.music.track("Comp Artist", "Compiled Track")
    assert compiled.release_tags == {
        "album": "Huge Comp", "album artist": "Various", "track": "5/31", "year": "2001", "label": "Comp Records",
    }
    assert len(world.music.tracks) == 32
    assert world.music.playlist("YouTube", "Diggin'") == ["Someone – Untitled B2", "Comp Artist – Compiled Track"]


def test_an_owned_track_is_not_proposed_but_still_lands_in_the_mirrored_playlist(world: World) -> None:
    """Scenario 2: a Source Item whose Track is in the Library, on whatever Release, is Owned: it
    isn't proposed, but its Library Track goes into the Mirrored Playlist. A different mix is a
    different Track. A near match is Possibly Owned until the user says whether it's the same thing. Of a
    partly Owned Release, the whole folder is downloaded but only the missing Tracks are imported. A
    video the title reader takes for a whole Release, but too short to be one, is the Track named like
    the Release: only that Track goes into the Mirrored Playlist, though the Library has them all."""
    world.music.has("Artist One", "Track One", album="Some Compilation")
    world.music.has("Artist Two", "Track Two (Radio Edit)")
    world.music.has("Artist Three", "Can U Feel It")
    world.music.has("Artist Four", "Track Four")
    world.music.has("Artist Five", "Opening", album="Greatest Hits")
    for title in ("Vacuum", "Round The Bend", "Agitate", "Perspective"):
        world.music.has("Artist Six", title, album="Vacuum")
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [
            video("aaa", "Artist One - Track One"),
            video("bbb", "Artist Two - Track Two (Extended Mix)"),
            video("ccc", "Artist Three - Can You Feel It"),
            video("ddd", "Artist Four - Track Four (Club Mix)"),
            video("eee", "Artist Five - The Album (full LP)", duration=720),
            video("fff", "Artist Six - Vacuum [SIX01]", duration=302),
        ],
    )
    world.title_reader.reads("Artist Five - The Album (full LP)", TitleGuess("Artist Five", "The Album", full_release=True))
    world.title_reader.reads("Artist Six - Vacuum [SIX01]", TitleGuess("Artist Six", "Vacuum", full_release=True))
    world.discogs.add(
        release(101, "Artist One", "Track One EP", ["Track One", "Another One"]),
        release(505, "Artist Five", "The Album", ["Opening", "Middle", "Closing"]),
        release(606, "Artist Six", "Vacuum", ["Vacuum", "Round The Bend", "Agitate", "Perspective"]),
    )
    world.soulseek.share_release(
        "Artist Five", "The Album",
        folder("albumfan", "@@flac\\Artist Five - The Album", ["01 Opening.flac", "02 Middle.flac", "03 Closing.flac"]),
    )
    world.soulseek.share_release(
        "Artist One", "Track One EP", folder("epfan", "@@mp3\\Artist One - Track One EP", ["1.mp3", "2.mp3"], bitrate=320)
    )
    world.soulseek.share("Artist Two", "Track Two (Extended Mix)", mp3("twofan"))
    world.soulseek.share("Artist Four", "Track Four (Club Mix)", mp3("fourfan"))

    world.run("sync")

    page = world.review()
    assert page.titles_in("owned") == ["Artist Six – Vacuum", "Artist One – Track One"]
    assert "In your Library: Artist One – Track One · Some Compilation" in page.card_text("Artist One – Track One")
    assert page.titles_in("proposals") == ["Artist Five – The Album", "Artist Two – Track Two (Extended Mix)"]
    assert page.titles_in("possibly-owned") == ["Artist Four – Track Four (Club Mix)", "Artist Three – Can You Feel It"]
    assert "Close, in your Library: Artist Three – Can U Feel It" in page.card_text("Artist Three – Can You Feel It")
    assert "Close, in your Library: Artist Four – Track Four" in page.card_text("Artist Four – Track Four (Club Mix)")
    assert world.music.playlist("YouTube", "Diggin'") == ["Artist One – Track One", "Artist Six – Vacuum"]

    page.act("Artist Three – Can You Feel It", "same")
    page.act("Artist Four – Track Four (Club Mix)", "different")
    world.work()

    page = world.review()
    assert page.titles_in("owned") == ["Artist Six – Vacuum", "Artist Three – Can You Feel It", "Artist One – Track One"]
    assert page.titles_in("proposals") == [
        "Artist Five – The Album", "Artist Four – Track Four (Club Mix)", "Artist Two – Track Two (Extended Mix)",
    ]
    assert world.music.playlist("YouTube", "Diggin'") == [
        "Artist One – Track One", "Artist Three – Can U Feel It", "Artist Six – Vacuum",
    ]

    for identification in page.titles_in("proposals"):
        page.act(identification, "approve")
    world.work()

    assert world.music.track("Artist Five", "Opening").album == "Greatest Hits"  # not imported a second time
    assert world.music.track("Artist Five", "Closing").album == "The Album"
    assert world.music.playlist("YouTube", "Diggin'") == [
        "Artist One – Track One", "Artist Two – Track Two (Extended Mix)", "Artist Three – Can U Feel It",
        "Artist Four – Track Four (Club Mix)", "Artist Five – Opening", "Artist Five – Middle", "Artist Five – Closing",
        "Artist Six – Vacuum",
    ]
    assert world.staging_files() == []


def test_a_taken_down_track_keeps_its_place_in_its_mirrored_playlist(world: World) -> None:
    """Scenario 3: the daily Snapshot notices a video gone from YouTube, and its Track keeps its place
    in the Mirrored Playlist. Otherwise the Mirrored Playlist follows YouTube's order, and hand edits
    to it in Music don't last. A video already taken down when first seen is Lost: the user identifies it
    by pasting a Discogs link, and it fills its place in the Mirrored Playlist like any other."""
    one, two, three, four = (video(f"v{n}", f"Artist {n} - Track {n}") for n in range(1, 5))
    lost = video("v0", "Lost Artist - B Side", taken_down=True)
    world.youtube.add_playlist(PLAYLIST_URL, "Diggin'", [one, lost, two, three])
    for n in range(1, 5):
        world.soulseek.share(f"Artist {n}", f"Track {n}", mp3(f"fan{n}"))
    world.discogs.add(release(707, "Lost Artist", "Lost EP", ["A Side", "B Side"]))
    world.soulseek.share_release(
        "Lost Artist", "Lost EP", folder("lostfan", "@@mp3\\Lost Artist - Lost EP", ["a side.mp3", "b side.mp3"], bitrate=320)
    )

    world.run("sync")

    page = world.review()
    assert page.titles_in("proposals") == ["Artist 3 – Track 3", "Artist 2 – Track 2", "Artist 1 – Track 1"]
    assert "[Deleted video]" in page.text_in("lost")
    for identification in page.titles_in("proposals"):
        page.act(identification, "approve")
    page.act("[Deleted video]", "correct", discogs_link="https://www.discogs.com/release/707")
    world.work()
    world.review().act("Lost Artist – Lost EP", "track-1")  # The user picks the Track from the tracklist
    world.work()
    world.review().act("Lost Artist – B Side", "approve")
    world.work()
    assert world.music.playlist("YouTube", "Diggin'") == [
        "Artist 1 – Track 1", "Lost Artist – B Side", "Artist 2 – Track 2", "Artist 3 – Track 3",
    ]

    # On YouTube, Track 2 is taken down, Track 3 is moved to the top and Track 4 is added at the end.
    # In Music, the user drags Track 1 out of the Mirrored Playlist.
    world.youtube.add_playlist(PLAYLIST_URL, "Diggin'", [three, one, lost, four])
    world.music.playlists[("YouTube", "Diggin'")].pop(0)
    world.clock.advance(days=1)
    world.run("snapshot")

    assert "Taken down from YouTube on 2026-11-12" in world.review().card_text("Artist 2 – Track 2")

    world.run("sync")

    assert world.music.playlist("YouTube", "Diggin'") == [
        "Artist 3 – Track 3", "Artist 1 – Track 1", "Lost Artist – B Side", "Artist 2 – Track 2",
    ]
    world.review().act("Artist 4 – Track 4", "approve")
    world.work()
    assert world.music.playlist("YouTube", "Diggin'") == [
        "Artist 3 – Track 3", "Artist 1 – Track 1", "Lost Artist – B Side", "Artist 2 – Track 2", "Artist 4 – Track 4",
    ]


def test_when_music_does_not_copy_the_file_staging_is_kept_and_a_warning_shows(world: World) -> None:
    """Scenario 4: Music adds the file but reports a location outside its media folder, so the
    import stops, the staging file stays, and the Review page says what happened."""
    world.youtube.add_playlist(PLAYLIST_URL, "Diggin'", [video("aaa", "Artist One - Track One")])
    world.soulseek.share("Artist One", "Track One", mp3("uploader1", bitrate=320, filename="@@music\\track one.mp3"))
    world.music.copies_files = False

    world.run("sync")
    world.review().act("Artist One – Track One", "approve")
    world.work()

    page = world.review()
    assert page.titles_in("stopped") == ["Artist One – Track One"]
    assert "Music didn't copy track one.mp3 into its media folder" in page.text_in("stopped")
    assert page.titles_in("imported") == []
    assert world.staging_files() == ["track one.mp3"]
    assert world.music.playlist("YouTube", "Diggin'") == []


def test_a_failed_uploader_is_replaced_by_the_next_candidate_and_all_failing_is_not_found(world: World) -> None:
    """Scenario 6: when the chosen uploader fails or stalls, the next Candidate is used without
    asking, but never one whose length doesn't fit the Track's; when every Candidate fails, the Source
    Item becomes Not Found and is retried."""
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [
            video("aaa", "Artist One - Track One"),
            video("bbb", "Artist Two - Track Two"),
        ],
    )
    world.soulseek.share(
        "Artist One", "Track One",
        lossless("radioedit", length=150), lossless("refuser"), mp3("staller", bitrate=320), mp3("reliable", bitrate=256),
    )
    world.soulseek.share("Artist Two", "Track Two", mp3("shortcut", length=100), mp3("gone1"), mp3("gone2"))
    for uploader in ("refuser", "gone1", "gone2"):
        world.soulseek.fail(uploader)
    world.soulseek.stall("staller")

    world.run("sync")
    page = world.review()
    # Lossless still comes first, but within that, a length that doesn't fit the video's comes last.
    candidates = page.candidates("Artist One – Track One")
    assert [row.split()[0] for row in candidates] == ["refuser", "radioedit", "staller", "reliable"]
    assert "2:30, but the video is 4:00" in candidates[1]
    assert "Length video 4:00" in page.card_text("Artist One – Track One")
    page.act("Artist One – Track One", "approve")
    page.act("Artist Two – Track Two", "approve")
    world.work()

    page = world.review()
    assert page.titles_in("imported") == ["Artist One – Track One"]
    # From the one fitting uploader that delivered: radioedit's and shortcut's files were never fetched.
    assert world.music.track("Artist One", "Track One").bitrate == 256
    assert world.music.playlist("YouTube", "Diggin'") == ["Artist One – Track One"]
    assert page.titles_in("not-found") == ["Artist Two – Track Two"]
    assert "Every Candidate failed to download (leaving out 1 whose lengths don't fit" in page.text_in("not-found")
    assert world.staging_files() == []

    world.soulseek.share("Artist Two", "Track Two", mp3("newcomer"))
    world.run("sync")

    assert world.review().titles_in("proposals") == ["Artist Two – Track Two"]


def test_format_rules_lossless_becomes_mp3_320_and_good_mp3s_are_left_untouched(world: World) -> None:
    """Scenario 7: any lossless download ffmpeg can decode is encoded to MP3 320 kbps CBR and the
    original deleted, and an .m4a that looks lossless but holds AAC is passed over; MP3s at 256 kbps
    or above go into Music unchanged; lower bitrates are offered, flagged, only when nothing else exists."""
    lossless_files = {
        "WAV": lossless("wavfan", "wav"),
        "AIFF": lossless("aifffan", "aiff"),
        "ALAC": lossless("alacfan", "m4a", bitrate=900),
        "WavPack": lossless("wvfan", "wv"),
    }
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [
            *(video(f"v-{kind}", f"{kind} Artist - {kind} Track") for kind in lossless_files),
            video("v-aac", "AAC Artist - AAC Track"),
            video("v-good", "Good Artist - Good Track"),
            video("v-low", "Low Artist - Low Track"),
        ],
    )
    for kind, file in lossless_files.items():
        world.soulseek.share(f"{kind} Artist", f"{kind} Track", file)
    world.soulseek.share("AAC Artist", "AAC Track", aac_in_m4a("aacfan", reported_bitrate=900), mp3("mp3fan320"))
    world.soulseek.share("Good Artist", "Good Track", mp3("lowfan", bitrate=128), mp3("mp3fan", bitrate=256))
    world.soulseek.share("Low Artist", "Low Track", mp3("lowfan", bitrate=192))

    world.run("sync")

    page = world.review()
    assert [row.split()[0] for row in page.candidates("Good Artist – Good Track")] == ["mp3fan"]
    assert [row.split()[0] for row in page.candidates("Low Artist – Low Track")] == ["lowfan"]
    assert "low bitrate" in page.candidates("Low Artist – Low Track")[0]
    assert page.chosen_candidate("AAC Artist – AAC Track") == "aacfan"  # its reported bitrate looks lossless
    for identification in page.titles_in("proposals"):
        if identification != "Low Artist – Low Track":
            page.act(identification, "approve")
    world.work()

    for kind in lossless_files:
        track = world.music.track(f"{kind} Artist", f"{kind} Track")
        assert (track.file.suffix, track.bitrate, track.is_cbr) == (".mp3", 320, True), kind
    # The AAC wasn't transcoded: the next Candidate's MP3 went in instead. Only its tags were rewritten.
    assert world.music.track("AAC Artist", "AAC Track").audio() == without_tags(world.soulseek.served["mp3fan320"])
    untouched = world.music.track("Good Artist", "Good Track")
    assert untouched.bitrate == 256
    assert untouched.audio() == without_tags(world.soulseek.served["mp3fan"])
    assert world.staging_files() == []  # no lossless original left behind


def test_rejected_stays_rejected_not_found_is_retried_and_wrong_tracks_are_sent_back(world: World) -> None:
    """Scenario 5: a Rejected Source Item is never proposed again; a Not Found Source Item is
    searched for again at the next Sync. An imported one whose files were the wrong Tracks, once the user
    has deleted them from Music, is sent back: proposed again without that Candidate, and out of its
    Mirrored Playlist until the next import."""
    world.youtube.add_playlist(
        PLAYLIST_URL,
        "Diggin'",
        [
            video("aaa", "Artist One - Track One"),
            video("bbb", "Artist Two - Track Two"),
        ],
    )
    world.soulseek.share("Artist One", "Track One", mp3(bitrate=320))

    world.run("sync")

    page = world.review()
    assert page.titles_in("proposals") == ["Artist One – Track One"]
    assert page.titles_in("not-found") == ["Artist Two – Track Two"]

    page.act("Artist One – Track One", "reject")
    world.soulseek.share(
        "Artist Two", "Track Two",
        mp3("mislabeller", bitrate=256, filename="@@music\\Track Two.mp3"),
        mp3("rightfan", bitrate=320, filename="@@music\\Track Two.mp3"),
    )
    world.clock.advance(days=1)

    world.run("sync")

    page = world.review()
    assert page.titles_in("rejected") == ["Artist One – Track One"]
    assert page.titles_in("proposals") == ["Artist Two – Track Two"]
    assert page.titles_in("not-found") == []

    page.act("Artist Two – Track Two", "approve")
    world.work()
    assert world.music.playlist("YouTube", "Diggin'") == ["Artist Two – Track Two"]

    # Played in Music, mislabeller's file turns out to be another Track altogether.
    world.music.delete("Artist Two", "Track Two")
    world.review().act("Artist Two – Track Two", "send-back")
    world.work()

    page = world.review()
    assert page.titles_in("imported") == []
    assert page.titles_in("proposals") == ["Artist Two – Track Two"]
    assert [row.split()[0] for row in page.candidates("Artist Two – Track Two")] == ["rightfan"]
    assert page.chosen_candidate("Artist Two – Track Two") == "rightfan"
    # Its Mirrored Playlist was rewritten without the deleted Track, rather than failing over it.
    assert "couldn't be updated" not in page.card_text("Artist Two – Track Two")

    world.run("sync")  # still proposed, not Owned: the wrong Track is out of the Library
    page = world.review()
    assert page.titles_in("proposals") == ["Artist Two – Track Two"]

    page.act("Artist Two – Track Two", "approve")
    world.work()

    assert world.review().titles_in("imported") == ["Artist Two – Track Two"]
    assert world.music.track("Artist Two", "Track Two").bitrate == 320
    assert world.music.playlist("YouTube", "Diggin'") == ["Artist Two – Track Two"]
