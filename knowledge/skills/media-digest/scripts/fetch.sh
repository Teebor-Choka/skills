#!/bin/sh
# Fetch metadata and a transcript for a URL or local media file.
# Usage: fetch.sh SOURCE [--out DIR] [--lang CODE] [--no-auto] [--refresh]
#                 [--cookies FILE] [--model NAME] [--article]
#                 [--text-file FILE|- [--title T] [--author A] [--date YYYYMMDD]]
# SOURCE is a media URL, a local media file, or a web page (article). A URL yt-dlp
# cannot read is fetched as an article; --article skips the yt-dlp attempt.
# --text-file saves text the caller already has (for example the page text of an archive.is
# snapshot read from the user's browser) as an article; nothing is fetched. SOURCE is the URL
# it came from. An archive.is-family snapshot URL is unwrapped: meta.json gets the original
# URL as url, plus archive_url and archived_on. The archive CAPTCHA is never solved: a fetch
# that hits it returns status blocked.
# Prints one JSON line on stdout: {"status","source","dir"}. Logs go to stderr.
# A playlist URL is not fetched: it prints {"status","source","dir","entries":[{index,id,title,duration,url}]}
# and exits 3. Fetch each entry with its own call, e.g. --out DIR/<id>.
# Default DIR is ${MEDIA_DIGEST_OUT:-./media-digest}/<slug>.
# status: ok | cached | no_transcript | blocked | video_unavailable | invalid_input | tool_missing | playlist | error
# source: manual | auto | whisper | article | none
# Text lands in transcript.txt (media) or article.txt (article).
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
log() { printf 'media-digest: %s\n' "$*" >&2; }
emit() { jq -cn --arg s "$1" --arg src "$2" --arg d "${3:-}" '{status:$s,source:$src,dir:$d}'; }

# Tool resolution: PATH first, then one nix shell re-exec, else stop.
need_ytdlp=1
case " $* " in *" --text-file "*) need_ytdlp="" ;; esac
if { [ -n "$need_ytdlp" ] && ! command -v yt-dlp >/dev/null 2>&1; } || ! command -v jq >/dev/null 2>&1; then
  if [ -z "${MEDIA_DIGEST_IN_NIX:-}" ] && command -v nix >/dev/null 2>&1; then
    log "yt-dlp or jq not on PATH; re-running inside nix shell"
    MEDIA_DIGEST_IN_NIX=1 exec nix shell nixpkgs#yt-dlp nixpkgs#ffmpeg nixpkgs#jq -c "$0" "$@"
  fi
  log "need yt-dlp, ffmpeg and jq (try: brew install yt-dlp ffmpeg jq, or pipx install yt-dlp)"
  printf '{"status":"tool_missing","source":"none","dir":""}\n'
  exit 2
fi

src="" out="" lang=en no_auto="" refresh="" cookies="" model=base.en force_article="" text_file=""
a_title="" a_author="" a_date=""
while [ $# -gt 0 ]; do
  case $1 in
  --out | --lang | --cookies | --model | --text-file | --title | --author | --date)
    [ $# -ge 2 ] || {
      log "$1 needs a value"
      emit invalid_input none
      exit 2
    }
    ;;
  esac
  case $1 in
  --out)
    out=$2
    shift 2
    ;;
  --lang)
    lang=$2
    shift 2
    ;;
  --no-auto)
    no_auto=1
    shift
    ;;
  --refresh)
    refresh=1
    shift
    ;;
  --article)
    force_article=1
    shift
    ;;
  --cookies)
    cookies=$2
    shift 2
    ;;
  --text-file)
    text_file=$2
    shift 2
    ;;
  --title)
    a_title=$2
    shift 2
    ;;
  --author)
    a_author=$2
    shift 2
    ;;
  --date)
    a_date=$2
    shift 2
    ;;
  --model)
    model=$2
    shift 2
    ;;
  -*)
    log "unknown flag $1"
    emit invalid_input none
    exit 2
    ;;
  *)
    src=$1
    shift
    ;;
  esac
done
[ -n "$src" ] || {
  log "missing SOURCE"
  emit invalid_input none
  exit 2
}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ck=""
[ -z "$cookies" ] || ck="--cookies $cookies"

# shasum is missing on some Linux images (CI); fall back to coreutils. $1 is the SHA algorithm (1 or 256).
hashsum() { if command -v shasum >/dev/null 2>&1; then shasum -a "$1"; else "sha$1sum"; fi; }
slugify() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]\{1,\}/-/g; s/^-//; s/-$//' | cut -c1-60; }

# Archive snapshot (archive.is family): ARCH_* hold the unwrapped URL and snapshot date.
arch_orig="" arch_url="" arch_when=""
if info=$(python3 -I "$HERE/archive.py" parse "$src" 2>/dev/null); then
  arch_orig=$(printf '%s' "$info" | jq -r .original)
  arch_when=$(printf '%s' "$info" | jq -r '.snapshot // ""')
  arch_url=$src
fi

# Write article.txt and meta.json for text in $1; $2 is the extractor name, $3 a JSON object of
# metadata (title, author, sitename, date YYYYMMDD, description). Emits the status line.
save_article() {
  slug=$(slugify "$(printf '%s' "$3" | jq -r '.title // "article"')")-$(printf '%s' "${arch_orig:-$src}" | hashsum 1 | cut -c1-8)
  dir=${out:-${MEDIA_DIGEST_OUT:-./media-digest}/$slug}
  mkdir -p "$dir"
  if [ -s "$dir/article.txt" ] && [ -s "$dir/meta.json" ] && [ -z "$refresh" ]; then
    log "cached: $dir (use --refresh to refetch)"
    emit cached article "$dir"
    exit 0
  fi
  cp "$1" "$dir/article.txt"
  printf '%s' "$3" | jq --arg u "${arch_orig:-$src}" --arg lang "$lang" --arg ex "$2" \
    --arg au "$arch_url" --arg aw "$arch_when" \
    '{kind:"article",title:(.title // "article"),id:null,channel:.author,sitename:.sitename,
      upload_date:((.date // "") | gsub("-";"")),duration:null,chapters:[],description:(.description // ""),
      url:$u,extractor:$ex,transcript_source:"article",transcript_lang:$lang}
     + (if $au != "" then {archive_url:$au,archived_on:(if $aw != "" then $aw[0:8] else null end)} else {} end)' \
    >"$dir/meta.json"
  sha=$(hashsum 256 <"$dir/article.txt" | cut -d' ' -f1)
  jq --arg h "$sha" '.transcript_sha256=$h' "$dir/meta.json" >"$tmp/m" && mv "$tmp/m" "$dir/meta.json"
  emit ok article "$dir"
  exit 0
}

# Text the caller already has: no network.
from_text() {
  if [ "$text_file" = "-" ]; then
    cat >"$tmp/t.txt"
  elif [ -f "$text_file" ]; then
    cp "$text_file" "$tmp/t.txt"
  else
    log "no such file: $text_file"
    emit invalid_input none
    exit 2
  fi
  if [ "$(tr -d '[:space:]' <"$tmp/t.txt" | wc -c)" -lt 200 ]; then
    log "text too short to be an article"
    emit no_transcript none
    exit 1
  fi
  [ -n "$a_title" ] || a_title=$(grep -m1 '[[:alpha:]]' "$tmp/t.txt" | sed 's/^#* *//' | cut -c1-120)
  [ -n "$a_title" ] || a_title=article
  meta=$(jq -n --arg t "$a_title" --arg a "$a_author" --arg d "$a_date" --arg h "$(printf '%s' "${arch_orig:-$src}" | sed 's|^[a-z]*://||; s|/.*||')" \
    '{title:$t,author:(if $a == "" then null else $a end),sitename:$h,date:$d,description:""}')
  save_article "$tmp/t.txt" "text file supplied by the caller" "$meta"
}

# Article path: extract the main text of a web page as markdown with trafilatura.
article() {
  traf() {
    if command -v trafilatura >/dev/null 2>&1; then
      trafilatura "$@"
    elif command -v nix >/dev/null 2>&1; then
      nix shell nixpkgs#python3Packages.trafilatura -c trafilatura "$@"
    else
      log "need trafilatura (pipx install trafilatura)"
      return 127
    fi
  }
  # An explicit --out that already holds a saved article is a cache hit, whatever the network says now.
  if [ -n "$out" ] && [ -s "$out/article.txt" ] && [ -s "$out/meta.json" ] && [ -z "$refresh" ]; then
    log "cached: $out (use --refresh to refetch)"
    emit cached article "$out"
    exit 0
  fi
  # Page to extract from: an archive snapshot is fetched once, checked for the CAPTCHA, then read from disk.
  if [ -n "$arch_url" ]; then
    curl -fsSL -A "Mozilla/5.0 (compatible; media-digest)" -o "$tmp/snap.html" "$arch_url" 2>"$tmp/err" || : >"$tmp/snap.html"
    if [ -z "$(tr -d '[:space:]' <"$tmp/snap.html")" ] || python3 -I "$HERE/archive.py" blocked "$tmp/snap.html"; then
      log "archive snapshot not readable (CAPTCHA or empty). It is not bypassed: open $arch_url in a browser, then rerun with --text-file FILE (see references/tooling.md)"
      emit blocked none
      exit 1
    fi
    traf --json --with-metadata --no-comments <"$tmp/snap.html" >"$tmp/a.json" 2>"$tmp/err" || true
  else
    traf -u "$src" --json --with-metadata --no-comments >"$tmp/a.json" 2>"$tmp/err" || true
  fi
  len=$(jq -r '(.raw_text // "") | length' "$tmp/a.json" 2>/dev/null || true)
  if [ "${len:-0}" -lt 200 ]; then
    cat "$tmp/err" >&2
    log "no article text extracted from $src"
    emit no_transcript none
    exit 1
  fi
  if [ -n "$arch_url" ]; then
    traf --markdown --no-comments <"$tmp/snap.html" >"$tmp/body.txt" 2>/dev/null
  else
    traf -u "$src" --markdown --no-comments >"$tmp/body.txt" 2>/dev/null
  fi
  save_article "$tmp/body.txt" trafilatura "$(jq '{title,author,sitename:.hostname,date,description}' "$tmp/a.json")"
}

[ -z "$text_file" ] || from_text
if { [ -n "$force_article" ] || [ -n "$arch_url" ]; } && [ ! -f "$src" ]; then article; fi

# Playlist: --no-playlist below would silently fetch one video, so list the entries instead.
if [ ! -f "$src" ] && printf '%s' "$src" | grep -qE '(/playlist\?|[?&]list=)' && ! printf '%s' "$src" | grep -qE '[?&]v='; then
  # shellcheck disable=SC2086
  yt-dlp $ck --flat-playlist --dump-json --no-warnings "$src" >"$tmp/list.json" 2>"$tmp/err" || {
    cat "$tmp/err" >&2
    emit error none
    exit 1
  }
  jq -sc '{status:"playlist",source:"none",dir:"",
    entries:(to_entries | map(.value as $e | {index:($e.playlist_index // (.key + 1)),id:$e.id,title:$e.title,
      duration:$e.duration,url:("https://www.youtube.com/watch?v=" + $e.id)}))}' "$tmp/list.json"
  exit 3
fi

if [ -f "$src" ]; then
  is_file=1
  base=$(basename "$src")
  slug=$(slugify "${base%.*}")
  jq -n --arg t "${base%.*}" --arg u "$src" '{title:$t,url:$u,id:null,channel:null,upload_date:null,duration:null,chapters:[],description:""}' >"$tmp/raw.json"
else
  is_file=""
  # shellcheck disable=SC2086
  if ! yt-dlp $ck --skip-download --dump-single-json --no-warnings --no-playlist "$src" >"$tmp/raw.json" 2>"$tmp/err"; then
    cat "$tmp/err" >&2
    if grep -qiE 'sign in|bot|403|cookies' "$tmp/err"; then
      log "blocked: retry with --cookies FILE (exported from your browser)"
      emit blocked none
    elif grep -qiE 'unsupported url|no video formats|no media found|unable to download webpage' "$tmp/err" && printf '%s' "$src" | grep -qE '^https?://'; then
      log "not a media URL; trying article extraction"
      article
    elif grep -qiE 'unavailable|private|removed|not exist' "$tmp/err"; then
      emit video_unavailable none
    else emit error none; fi
    exit 1
  fi
  slug=$(slugify "$(jq -r '.title' "$tmp/raw.json")")-$(jq -r '.id' "$tmp/raw.json")
fi

dir=${out:-${MEDIA_DIGEST_OUT:-./media-digest}/$slug}
mkdir -p "$dir"

if [ -s "$dir/transcript.txt" ] && [ -s "$dir/meta.json" ] && [ -z "$refresh" ]; then
  log "cached: $dir (use --refresh to refetch)"
  emit cached "$(jq -r '.transcript_source' "$dir/meta.json")" "$dir"
  exit 0
fi

meta() { # $1 = transcript source
  jq --arg src "$1" --arg lang "$lang" \
    '{kind:"media",title,id,channel:(.uploader // .channel // null),upload_date,duration,chapters:(.chapters // []),
      description,url:(.webpage_url // .url),extractor:(.extractor_key // "file"),
      transcript_source:$src,transcript_lang:$lang}' "$tmp/raw.json" >"$dir/meta.json"
  sha=$(shasum -a 256 "$dir/transcript.txt" | cut -d' ' -f1)
  jq --arg h "$sha" '.transcript_sha256=$h' "$dir/meta.json" >"$tmp/m" && mv "$tmp/m" "$dir/meta.json"
}

# 1. Captions: creator-made first, auto-generated unless --no-auto.
source=none
if [ -z "$is_file" ]; then
  if jq -e --arg l "$lang" '(.subtitles // {}) | keys | any(startswith($l))' "$tmp/raw.json" >/dev/null; then
    flag=--write-subs
    source=manual
  elif [ -z "$no_auto" ] && jq -e --arg l "$lang" '(.automatic_captions // {}) | keys | any(startswith($l))' "$tmp/raw.json" >/dev/null; then
    flag=--write-auto-subs
    source=auto
  fi
  if [ "$source" != none ]; then
    # shellcheck disable=SC2086
    yt-dlp $ck --skip-download $flag --sub-langs "$lang,$lang-*" --sub-format vtt --no-warnings --no-playlist \
      -o "$dir/subs" "$src" >&2 || true
    vtt=$(find "$dir" -maxdepth 1 -name "subs*.vtt" | head -n1)
    if [ -n "$vtt" ] && python3 -I "$HERE/vtt2txt.py" "$vtt" >"$dir/transcript.txt" 2>/dev/null; then
      meta "$source"
      emit ok "$source" "$dir"
      exit 0
    fi
    log "caption download or parse failed; falling back to local transcription"
    source=none
  fi
fi

# 2. Local whisper on the audio track.
if [ -n "$is_file" ]; then
  cp "$src" "$dir/audio.src"
  audio="$dir/audio.src"
else
  # shellcheck disable=SC2086
  yt-dlp $ck -x --audio-format wav --postprocessor-args "ffmpeg:-ar 16000 -ac 1" --no-warnings --no-playlist \
    -o "$dir/audio.%(ext)s" "$src" >&2 || {
      emit error none "$dir"
      exit 1
    }
  audio="$dir/audio.wav"
fi
if "$HERE/transcribe.sh" "$audio" "$model" "$lang" >"$tmp/w.vtt" &&
  python3 -I "$HERE/vtt2txt.py" "$tmp/w.vtt" >"$dir/transcript.txt"; then
  rm -f "$dir/audio.wav" "$dir/audio.src"
  meta whisper
  emit ok whisper "$dir"
  exit 0
fi

# 3. Description only: the summary must flag low confidence.
if [ "$(jq -r '.description // "" | length' "$tmp/raw.json")" -gt 0 ]; then
  jq -r '.description' "$tmp/raw.json" >"$dir/description.txt"
fi
log "no transcript could be produced for $src"
emit no_transcript none "$dir"
exit 1
