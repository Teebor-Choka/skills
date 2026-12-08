# Tooling

## Resolution order

1. `yt-dlp`, `ffmpeg`, `jq` on `PATH`.
2. Else, with Nix: `scripts/fetch.sh` re-runs itself under
   `nix shell nixpkgs#yt-dlp nixpkgs#ffmpeg nixpkgs#jq -c`. Nothing is installed globally.
3. Else it stops with status `tool_missing`. Suggest `brew install yt-dlp ffmpeg jq` or `pipx install yt-dlp`.

`scripts/transcribe.sh` does the same with `nix shell nixpkgs#whisper-cpp nixpkgs#ffmpeg`.
The article path uses `trafilatura` (`nix shell nixpkgs#python3Packages.trafilatura`, or `pipx install trafilatura`).
`scripts/shell.nix` lists the same tools for an interactive `nix-shell`.

`MEDIA_DIGEST_OUT` sets the base directory for output (default `./media-digest`); `--out` overrides it.
Call `yt-dlp` only through `scripts/fetch.sh`; a bare call fails when it is not on `PATH`.

## Transcript sources

| Order | Source                         | Flag                                                        |
| ----- | ------------------------------ | ----------------------------------------------------------- |
| 1     | Creator-made captions          | default                                                     |
| 2     | Auto-generated captions        | skipped with `--no-auto`                                    |
| 3     | Local whisper.cpp on the audio | `--model base.en` (default); `small`, `medium` for accuracy |
| 4     | Video description only         | status `no_transcript`, low confidence                      |

Whisper models cache in `${XDG_CACHE_HOME:-~/.cache}/media-digest/models`. `base.en` is about
150 MB and downloads once. For non-English media use a multilingual model (`base`, `small`) and `--lang`.

## Articles

A URL that yt-dlp reports as unsupported, or cannot download, is fetched as a web page: trafilatura
extracts the main text as markdown into `article.txt`, with title, author, site and date in `meta.json`
(`kind: article`). `--article` skips the yt-dlp attempt. Pages that need JavaScript or a login
extract little or nothing: the script then returns `no_transcript`. Paywalls are not bypassed.

## Archive snapshots

`fetch.sh` unwraps `https://archive.<is|ph|today|md|vn|fo|li>/<14-digit time>/<original URL>` and
`.../newest/<original URL>`. It fetches the snapshot, extracts the text, and writes `meta.json` with `url` set to
the original page plus `archive_url` and `archived_on` (`YYYYMMDD`, `null` for `newest`). Short-id links
(`archive.is/AbCd1`) cannot be unwrapped and are fetched as ordinary pages.

archive.is often answers a script with a CAPTCHA. The script detects it (status `blocked`, exit 1) and stops. The
CAPTCHA is never solved or bypassed, and no cookie is copied. Browser route:

1. The user opens the snapshot in their own browser and passes the check.
2. The agent reads the page text of that tab (with the Chrome MCP: `get_page_text`, passing `max_chars`; the default
   cuts at 50,000 characters, and the tool result is cut again at about 66,000).
3. Strip the tool's own header lines (title, URL, "Source element"), save the text to a scratch file, and run
   `fetch.sh SNAPSHOT_URL --text-file FILE --title T --author A --date YYYYMMDD --out DIR`. `--text-file -` reads
   stdin. The text must hold at least 200 characters, else the status is `no_transcript`.
4. A page longer than the tool limit comes back cut. Read the rest in parts, for example by blanking the text
   already saved in the tab (it is restored by a reload) and calling the tool again, then join the parts.
   Check that `article.txt` ends where the page ends (closing section, author links, references) and that no
   heading in the middle is missing before you write the summary. Never delete page elements that you have not saved.

`--text-file` also works for any page whose text the caller already has (a login-gated page the user is allowed
to read, a pasted article). Nothing is fetched in that mode, so `--cookies` has no effect and `--lang` only sets `transcript_lang`.
The title comes from `--title`, else the first line that has a letter. A directory that already holds the article
counts as cached: pass `--refresh` to replace it.
Do not write friend-link tokens, cookies or session ids into `meta.json`.

## Blocked or age-gated media

yt-dlp reports 403 or "sign in". Export cookies from the user's browser to a file and pass
`--cookies FILE`. Never copy that file into the output directory.

## Caching

A directory with `transcript.txt` (or `article.txt`) and `meta.json` counts as done. `--refresh` refetches.
`meta.json` stores `transcript_sha256`, so a summary can be tied to the transcript it covered.

## Prior art

Ideas from these projects (no code copied): khou/watch-video (caption, then local whisper, then
fallback tiers), ewro/didntwatch (fetch script separate from summarizing, status codes, cache),
summarize.sh (creator captions before auto captions, description fallback), trafilatura (article extraction).
