# The title reader uses Google's Gemini API, on its free tier

The original spec had the title reader (turning a YouTube video's title and description into a structured guess at its Track and Release) call the Claude API. It calls Gemini instead, a small Flash-Lite model, because its free tier costs nothing and the job is plain extraction that a small model handles. The guess, the prompt and the title reader's interface are unchanged; only the adapter talks to a different service.

## Consequences

The free tier allows a limited number of requests a minute and a day. The adapter retries rate-limited calls for up to about a minute, and a Source Item whose call still fails stays Recorded and is read again at the next Sync, so a long first Sync may take more than one run to identify everything. Once the day's requests are used up (500 for Flash-Lite in November 2026), a Sync stops asking Gemini and only searches for Source Items it has already read; the rest wait for a Sync after the requests come back at midnight Pacific time. Google may use free-tier requests to improve its models; what's sent is public YouTube titles and descriptions only.
