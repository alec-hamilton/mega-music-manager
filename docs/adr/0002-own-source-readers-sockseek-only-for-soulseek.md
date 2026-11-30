# We read Sources ourselves; Sockseek only talks to Soulseek, on its own account

Sockseek accepts YouTube playlist and Bandcamp wishlist URLs directly, but we don't use that. As of v3.0.6, its Bandcamp reader only sees the first page of a wishlist and turns every entry into an album, and its YouTube reader warns that it may miss videos. Our code reads the Sources instead: yt-dlp for YouTube and Bandcamp's paginated wishlist API. Sockseek gets only Soulseek work: searching in print-only mode to find Candidates, then downloading the exact `slsk://` folder the user approved.

Sockseek logs in with its own Soulseek account, because two clients on one account kick each other off and the user's everyday Soulseek client keeps their main account.

## Consequences

Sockseek's account shares nothing (Sockseek can't share files as of v3), so some uploaders may refuse it. If that becomes a problem, the fallback is Sockseek v4, which adds sharing, or slskd.
