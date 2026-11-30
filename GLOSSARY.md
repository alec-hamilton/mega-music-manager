# Mega Music Manager

A personal tool that notices music its user wants (in YouTube playlists and, later, on a Bandcamp wishlist), finds it on Soulseek, and brings it into the user's Music library after the user approves each download.

## Language

### Where wanted music comes from

**Source**:
A place outside the Library where the user collects wanted music: one of the named YouTube Playlists, or the Bandcamp Wishlist. Sources are only ever read, never changed.
_Avoid_: feed, input

**Source Item**:
One entry in a Source: a single YouTube video in a playlist, or a single entry on the Bandcamp Wishlist (which can be a Track or a whole Release).
_Avoid_: item, video, entry (when meaning the domain concept)

**Takedown**:
A Source Item that disappears from its Source because the uploader or YouTube removed it. The tool assumes the user never removes Source Items, so a disappearance is always a Takedown.
_Avoid_: deletion, removal

**Lost**:
A Source Item that was taken down before the tool ever recorded it, so its title is unknown and it can only be identified by hand.

**Snapshot**:
A light, scheduled read of every Source that records new Source Items and their details, without producing Proposals.

### Music

**Library**:
The user's Apple Music app library on the Mac: the music already there and the place new music is imported into.
_Avoid_: iTunes, collection

**Release**:
A published record with a fixed tracklist: a single, EP, LP or compilation. Its tracklist comes from Discogs or, when Discogs doesn't list the Release, from an uploader's Soulseek folder of it.
_Avoid_: album (except when it really is an LP), record

**Track**:
One recording on a Release.
_Avoid_: song, file

**Owned**:
A Track that is already in the Library. **Possibly Owned** means the Library has something close, such as a different version, a different mix or different spelling, and the user has to decide.

### Getting music

**Sync**:
One run of the tool that the user starts: it takes a Snapshot, retries anything Not Found, and produces Proposals.

**Identification**:
The tool's conclusion about which Track and Release a Source Item is. It can be corrected during Review.

**Proposal**:
The tool's suggested plan for one Source Item: its Identification, whether to fetch just the Track or the whole Release, and which Candidate to download.
_Avoid_: suggestion, recommendation, job

**Expansion**:
Proposing a Source Item's whole Release instead of only its Track.

**Candidate**:
A specific set of files, offered by one Soulseek user, that could fulfil a Proposal.
_Avoid_: source, result, match

**Review**:
Working through pending Proposals. Each one is approved, rejected, snoozed, switched between Track and Release, or given a different Candidate.
_Avoid_: inbox, queue

**Rejected**:
A Proposal, or a Not Found Source Item, that was turned down. The tool never proposes or searches for that Source Item again.

**Snoozed**:
A Proposal that was put off. It comes back at the next Sync.

**Sent Back**:
An imported Source Item whose files turned out to be the wrong Tracks. It's proposed again without the Candidate they came from, and its Tracks come out of its Mirrored Playlists. The user deletes the wrong Tracks from the Library by hand; the tool never deletes from the Library.

**Not Found**:
A Source Item with no acceptable Candidate on Soulseek. It is retried at every Sync, because Soulseek users come and go.

**Mirrored Playlist**:
A Music playlist that copies one YouTube Playlist into the Library. It only grows: a Takedown on YouTube never removes the Track from the Mirrored Playlist.
_Avoid_: synced playlist, copy
