# A Release's tracklist comes from Discogs first, else from an uploader's folder

Expansion, Review's checks, tagging, Owned matching and the Mirrored Playlist all work from a Release's tracklist, which comes from Discogs. Discogs often doesn't list brand-new digital Releases yet. When it doesn't, but the title reader's guess names the Release (or the video is a full Release), the tracklist comes from an uploader's Soulseek folder of it: of the folders holding the Source Item's Track (any folder, for a full-Release video), the one with the most audio files. The Release's artist, title, label, year and catalogue number come from the guess. Each file's title and track number come from its own tags, or else its file name, and its cover from the folder's picture, or else the file's embedded art. Discogs stays first because its tracklists are edited by people and give cover art, while a folder's is only what one uploader shared.

## Consequences

- A folder can be incomplete or named oddly, so other folders are still checked against its tracklist, and Review shows where the tracklist came from. The user can paste a Discogs link instead, or pick the Track on the folder's tracklist.
- Uploaders come and go, so while a Source Item whose guess names a Release has neither a Discogs entry nor a folder, the folder is looked for each time the Source Item is searched for: at every Sync while it's Not Found. One proposed as its Track alone, from files found outside such a folder, stays that way unless the user corrects it.
