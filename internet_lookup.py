"""Multi-source free music research for Music Tag Bot v8.2.1.

Primary free sources (no paid key required):
- Deezer public API
- MusicBrainz (+ Cover Art Archive)
- Apple/iTunes Search (kept as optional fallback only; not exclusive)
- LRCLIB public lyrics API (independent lyrics lookup; never blocks metadata)

Optional sources (keys via environment variables, never required):
- Discogs (DISCOGS_TOKEN or DISCOGS_KEY/DISCOGS_SECRET)
- Spotify Web API client-credentials (SPOTIFY_CLIENT_ID + SPOTIFY_CLIENT_SECRET)
- OpenAI-compatible AI analyzer (AI_API_KEY + optional AI_BASE_URL / AI_MODEL)

Rules:
- No source is exclusive. Failures are recorded and search continues.
- Never fabricates metadata.
- Lyrics search is independent: failure or missing lyrics never stops metadata research.
- Lyrics are only offered for Paste when a high-confidence match is found from LRCLIB.
- Missing values never overwrite existing tags (handled by caller).
"""
from __future__ import annotations

import json
import os
import re
import time
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

MUSICBRAINZ_API = "https://musicbrainz.org/ws/2"
DEEZER_API = "https://api.deezer.com"
ITUNES_API = "https://itunes.apple.com/search"
DISCOGS_API = "https://api.discogs.com"
COVERART_PREFIX = "https://coverartarchive.org/"
LRCLIB_API = "https://lrclib.net/api"
USER_AGENT = "MusicTagBot/8.2.1 (multi-source music research + lyrics; contact: bot-owner)"

# Rate-limit polite delay for MusicBrainz (≈1 req/s)
_MB_LAST_CALL = 0.0


def _mb_sleep() -> None:
    global _MB_LAST_CALL
    elapsed = time.time() - _MB_LAST_CALL
    if elapsed < 1.05:
        time.sleep(1.05 - elapsed)
    _MB_LAST_CALL = time.time()


def _get_json(url: str, timeout: int = 15, headers: Optional[dict] = None) -> dict:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = Request(url, headers=hdrs)
    with urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _norm(value: str) -> str:
    value = (value or "").casefold()
    value = re.sub(r"\b(feat(?:uring)?|ft|with)\.?\b", " ", value)
    value = re.sub(r"[^\w\u0600-\u06ff]+", " ", value)
    return " ".join(value.split())


def _similarity(a: str, b: str) -> float:
    aa, bb = _norm(a), _norm(b)
    if not aa or not bb:
        return 0.0
    return SequenceMatcher(None, aa, bb).ratio()


def _artist_credit(credit) -> str:
    parts = []
    for item in credit or []:
        if not isinstance(item, dict):
            continue
        artist = item.get("artist") or {}
        parts.append(item.get("name") or artist.get("name") or "")
        parts.append(item.get("joinphrase") or "")
    return "".join(parts).strip()


def _is_remix_or_live(title: str) -> bool:
    t = (title or "").casefold()
    markers = (
        "remix", "rmx", "bootleg", "live", "acoustic", "instrumental",
        "karaoke", "cover", "remaster", "edit", "version", "radio edit",
        "extended", "club mix", "dub",
    )
    return any(m in t for m in markers)


def _score(title: str, artist: str, album: str, candidate: dict) -> float:
    score = _similarity(title, candidate.get("title", "")) * 0.55
    if artist and candidate.get("artist"):
        score += _similarity(artist, candidate["artist"]) * 0.30
    if album and candidate.get("album"):
        score += _similarity(album, candidate["album"]) * 0.10
    # Prefer non-remix / non-live when the query itself is clean
    if title and not _is_remix_or_live(title) and _is_remix_or_live(candidate.get("title", "")):
        score *= 0.82
    return score


# ---------------------------------------------------------------------------
# Individual free sources
# ---------------------------------------------------------------------------

def _deezer_search(title: str, artist: str = "", limit: int = 12) -> List[dict]:
    q_parts = []
    if title:
        q_parts.append(f'track:"{title}"')
    if artist:
        q_parts.append(f'artist:"{artist}"')
    if not q_parts:
        term = " ".join(x for x in (title, artist) if x).strip()
        if not term:
            return []
        url = f"{DEEZER_API}/search?q={quote(term)}&limit={limit}"
    else:
        url = f"{DEEZER_API}/search?q={quote(' '.join(q_parts))}&limit={limit}"
    payload = _get_json(url, timeout=18)
    results = []
    for item in payload.get("data") or []:
        if item.get("type") and item.get("type") != "track":
            continue
        album = item.get("album") or {}
        art = item.get("artist") or {}
        cover = (
            album.get("cover_xl")
            or album.get("cover_big")
            or album.get("cover_medium")
            or ""
        )
        results.append({
            "title": item.get("title") or item.get("title_short") or "",
            "artist": art.get("name") or "",
            "album": album.get("title") or "",
            "albumartist": art.get("name") or "",
            "year": "",
            "genre": "",
            "track": str(item.get("track_position") or ""),
            "cover_url": cover,
            "url": item.get("link") or "",
            "sources": ["Deezer"],
            "provider_id": str(item.get("id") or ""),
            "duration": item.get("duration"),
        })
    return results


def _itunes_search(term: str, limit: int = 12) -> List[dict]:
    """Optional fallback only – never the sole source."""
    if not term:
        return []
    url = ITUNES_API + "?" + urlencode({
        "term": term, "entity": "song", "limit": limit, "media": "music"
    })
    payload = _get_json(url, timeout=18)
    results = []
    for item in payload.get("results") or []:
        if not item.get("trackName"):
            continue
        artwork = item.get("artworkUrl100") or ""
        if artwork:
            artwork = artwork.replace("100x100bb", "600x600bb")
        results.append({
            "title": item.get("trackName") or "",
            "artist": item.get("artistName") or "",
            "album": item.get("collectionName") or "",
            "albumartist": item.get("collectionArtistName") or item.get("artistName") or "",
            "year": (item.get("releaseDate") or "")[:4],
            "genre": item.get("primaryGenreName") or "",
            "track": str(item.get("trackNumber") or ""),
            "cover_url": artwork,
            "url": item.get("trackViewUrl") or "",
            "sources": ["Apple Search"],
            "provider_id": str(item.get("trackId") or ""),
        })
    return results


def _musicbrainz_search(title: str, artist: str, album: str = "") -> List[dict]:
    if not title:
        return []
    query = f'recording:"{title}"'
    if artist:
        query += f' AND artist:"{artist}"'
    _mb_sleep()
    url = MUSICBRAINZ_API + "/recording/?" + urlencode({
        "query": query, "fmt": "json", "limit": 12, "inc": "releases"
    })
    payload = _get_json(url, timeout=20)
    records = payload.get("recordings") or []
    candidates = []
    for record in records:
        rec_artist = _artist_credit(record.get("artist-credit"))
        releases = record.get("releases") or []
        release = None
        if album and releases:
            release = max(releases, key=lambda r: _similarity(album, r.get("title", "")))
            if _similarity(album, release.get("title", "")) < 0.45:
                release = None
        if not release and releases:
            release = next((r for r in releases if r.get("date")), releases[0])
        candidates.append({
            "title": record.get("title") or "",
            "artist": rec_artist,
            "album": (release or {}).get("title") or "",
            "albumartist": _artist_credit((release or {}).get("artist-credit")) or rec_artist,
            "year": (((release or {}).get("date") or "")[:4]),
            "genre": "",
            "track": "",
            "cover_url": "",
            "url": f"https://musicbrainz.org/recording/{record.get('id')}" if record.get("id") else "",
            "sources": ["MusicBrainz"],
            "mbid": record.get("id") or "",
            "release_id": (release or {}).get("id") or "",
        })
    return candidates


def _enrich_musicbrainz(candidate: dict) -> dict:
    """Fetch genre, track position and Cover Art Archive URL for a selected MB result."""
    mbid = candidate.get("mbid")
    release_id = candidate.get("release_id")
    if not mbid:
        return candidate
    _mb_sleep()
    url = MUSICBRAINZ_API + f"/recording/{mbid}?" + urlencode({
        "inc": "releases+genres", "fmt": "json"
    })
    detail = _get_json(url, timeout=20)
    genres = sorted(
        detail.get("genres") or [],
        key=lambda item: int(item.get("count") or 0),
        reverse=True,
    )
    if genres:
        candidate["genre"] = genres[0].get("name") or ""
        if "MusicBrainz genres" not in candidate.get("sources", []):
            candidate.setdefault("sources", []).append("MusicBrainz genres")
    if not release_id:
        releases = detail.get("releases") or []
        if releases:
            preferred = max(
                releases,
                key=lambda r: _similarity(candidate.get("album", ""), r.get("title", "")),
            )
            release_id = preferred.get("id")
            if not candidate.get("album"):
                candidate["album"] = preferred.get("title") or ""
            if not candidate.get("year"):
                candidate["year"] = (preferred.get("date") or "")[:4]
            if not candidate.get("albumartist"):
                candidate["albumartist"] = _artist_credit(preferred.get("artist-credit"))
    if release_id:
        _mb_sleep()
        release_url = MUSICBRAINZ_API + f"/release/{release_id}?" + urlencode({
            "inc": "recordings+artists", "fmt": "json"
        })
        release_detail = _get_json(release_url, timeout=20)
        candidate["albumartist"] = (
            candidate.get("albumartist")
            or _artist_credit(release_detail.get("artist-credit"))
        )
        for medium in release_detail.get("media") or []:
            for pos, track in enumerate(medium.get("tracks") or [], 1):
                rec = track.get("recording") or {}
                if rec.get("id") == mbid:
                    candidate["track"] = str(track.get("position") or track.get("number") or pos)
                    break
            if candidate.get("track"):
                break
        if not candidate.get("cover_url"):
            candidate["cover_url"] = f"{COVERART_PREFIX}release/{release_id}/front-500"
        if "Cover Art Archive" not in candidate.get("sources", []):
            candidate.setdefault("sources", []).append("Cover Art Archive")
        if "MusicBrainz release tracklist" not in candidate.get("sources", []):
            candidate.setdefault("sources", []).append("MusicBrainz release tracklist")
    return candidate


# ---------------------------------------------------------------------------
# Optional paid / key-based sources (never required)
# ---------------------------------------------------------------------------

def _discogs_search(title: str, artist: str = "", limit: int = 8) -> List[dict]:
    token = os.getenv("DISCOGS_TOKEN", "").strip()
    key = os.getenv("DISCOGS_KEY", "").strip()
    secret = os.getenv("DISCOGS_SECRET", "").strip()
    if not token and not (key and secret):
        return []
    params = {"type": "release", "per_page": limit}
    q = " ".join(x for x in (title, artist) if x).strip()
    if not q:
        return []
    params["q"] = q
    url = DISCOGS_API + "/database/search?" + urlencode(params)
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Discogs token={token}"
    else:
        headers["Authorization"] = f"Discogs key={key}, secret={secret}"
    try:
        payload = _get_json(url, timeout=18, headers=headers)
    except Exception:
        return []
    results = []
    for item in payload.get("results") or []:
        title_raw = item.get("title") or ""
        # Discogs often returns "Artist - Title"
        if " - " in title_raw:
            parts = title_raw.split(" - ", 1)
            art, tit = parts[0].strip(), parts[1].strip()
        else:
            art, tit = artist, title_raw
        year = str(item.get("year") or "")
        cover = item.get("cover_image") or item.get("thumb") or ""
        results.append({
            "title": tit or title,
            "artist": art or artist,
            "album": item.get("title") or "",
            "albumartist": art or artist,
            "year": year[:4] if year else "",
            "genre": ", ".join(item.get("genre") or [])[:80],
            "track": "",
            "cover_url": cover if cover.startswith("http") else "",
            "url": f"https://www.discogs.com{item.get('uri', '')}" if item.get("uri") else "",
            "sources": ["Discogs"],
            "provider_id": str(item.get("id") or ""),
        })
    return results


def _spotify_search(title: str, artist: str = "", limit: int = 8) -> List[dict]:
    client_id = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return []
    # Client-credentials flow
    import base64
    auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    token_url = "https://accounts.spotify.com/api/token"
    token_data = urlencode({"grant_type": "client_credentials"}).encode()
    token_req = Request(
        token_url,
        data=token_data,
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(token_req, timeout=12) as resp:
            token_payload = json.loads(resp.read().decode())
        access = token_payload.get("access_token")
        if not access:
            return []
    except Exception:
        return []
    q_parts = []
    if title:
        q_parts.append(f'track:"{title}"')
    if artist:
        q_parts.append(f'artist:"{artist}"')
    q = " ".join(q_parts) if q_parts else title
    if not q:
        return []
    search_url = "https://api.spotify.com/v1/search?" + urlencode({
        "q": q, "type": "track", "limit": limit
    })
    try:
        payload = _get_json(
            search_url,
            timeout=15,
            headers={"Authorization": f"Bearer {access}"},
        )
    except Exception:
        return []
    results = []
    for item in (payload.get("tracks") or {}).get("items") or []:
        artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
        album = item.get("album") or {}
        images = album.get("images") or []
        cover = images[0]["url"] if images else ""
        year = (album.get("release_date") or "")[:4]
        results.append({
            "title": item.get("name") or "",
            "artist": artists,
            "album": album.get("name") or "",
            "albumartist": artists.split(",")[0].strip() if artists else "",
            "year": year,
            "genre": "",
            "track": str(item.get("track_number") or ""),
            "cover_url": cover,
            "url": (item.get("external_urls") or {}).get("spotify", ""),
            "sources": ["Spotify"],
            "provider_id": item.get("id") or "",
        })
    return results


# ---------------------------------------------------------------------------
# Optional AI analyzer (OpenAI-compatible, never required)
# ---------------------------------------------------------------------------

def _ai_available() -> bool:
    return bool(os.getenv("AI_API_KEY", "").strip())


def _ai_analyze_candidates(
    title: str,
    artist: str,
    album: str,
    candidates: List[dict],
) -> List[dict]:
    """Use an OpenAI-compatible endpoint to re-rank / clean candidates.

    If the call fails or no key is present, the original list is returned unchanged.
    The model is instructed never to invent missing fields.
    """
    api_key = os.getenv("AI_API_KEY", "").strip()
    if not api_key or not candidates:
        return candidates
    base = (os.getenv("AI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("AI_MODEL") or "gpt-4o-mini"
    # Build a compact summary for the model
    summary = []
    for i, c in enumerate(candidates[:8]):
        summary.append({
            "index": i,
            "title": c.get("title"),
            "artist": c.get("artist"),
            "album": c.get("album"),
            "year": c.get("year"),
            "sources": c.get("sources"),
            "score": c.get("match_score"),
        })
    system = (
        "You are a music metadata analyst. Given a query and candidate results "
        "from multiple databases, rank the candidates by likelihood of being the "
        "correct original recording (prefer studio over live/remix when the query "
        "does not indicate otherwise). Return ONLY a JSON array of integers – the "
        "candidate indexes in best-to-worst order. Do not invent any metadata. "
        "Do not output any text outside the JSON array."
    )
    user = json.dumps({
        "query": {"title": title, "artist": artist, "album": album},
        "candidates": summary,
    }, ensure_ascii=False)
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.1,
        "max_tokens": 200,
    }).encode("utf-8")
    req = Request(
        f"{base}/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=25) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = (
            ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        ).strip()
        # Extract JSON array
        match = re.search(r"\[[\d,\s]+\]", content)
        if not match:
            return candidates
        order = json.loads(match.group(0))
        reordered = []
        seen = set()
        for idx in order:
            if isinstance(idx, int) and 0 <= idx < len(candidates) and idx not in seen:
                c = dict(candidates[idx])
                c["ai_ranked"] = True
                reordered.append(c)
                seen.add(idx)
        # Append any that the model omitted
        for i, c in enumerate(candidates):
            if i not in seen:
                reordered.append(c)
        return reordered
    except Exception as exc:
        # AI is optional; never break the research flow
        for c in candidates:
            c.setdefault("warnings", []).append(f"AI analysis skipped: {type(exc).__name__}")
        return candidates


# ---------------------------------------------------------------------------
# Independent lyrics lookup (LRCLIB) — never blocks metadata research
# ---------------------------------------------------------------------------

def _lrclib_get_json(url: str, timeout: int = 18) -> Any:
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Lrclib-Client": USER_AGENT,
    }
    req = Request(url, headers=hdrs)
    with urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _lyrics_score(query_title: str, query_artist: str, item: dict) -> float:
    """Score an LRCLIB hit; prefer clean original matches over remix/live."""
    t = item.get("trackName") or ""
    a = item.get("artistName") or ""
    score = _similarity(query_title, t) * 0.60
    if query_artist:
        score += _similarity(query_artist, a) * 0.35
    else:
        score += 0.10
    # Prefer non-remix / non-live when the query itself is clean
    if query_title and not _is_remix_or_live(query_title) and _is_remix_or_live(t):
        score *= 0.75
    if item.get("instrumental"):
        score *= 0.4
    return score


def fetch_lyrics(
    title: str,
    artist: str = "",
    album: str = "",
    duration: Optional[float] = None,
) -> Dict[str, Any]:
    """Independent lyrics lookup via LRCLIB public API.

    Returns a dict with:
      status: "found" | "found_link_only" | "not_found" | "error"
      lyrics: plain text when status == "found" (usable for local MP3 tag)
      source: "LRCLIB"
      confidence: High | Medium | Low | —
      match_title / match_artist / match_album
      link: public page or search link
      message: short human-readable note

    Never raises; failures become status=error/not_found so metadata research continues.
    """
    title = (title or "").strip()
    artist = (artist or "").strip()
    album = (album or "").strip()
    empty = {
        "status": "not_found",
        "lyrics": "",
        "source": "LRCLIB",
        "confidence": "—",
        "match_title": "",
        "match_artist": "",
        "match_album": "",
        "link": "",
        "message": "Lyrics Not Found",
    }
    if not title and not artist:
        return empty

    try:
        # Prefer structured search parameters for precise matching
        params: Dict[str, str] = {}
        if title:
            params["track_name"] = title
        if artist:
            params["artist_name"] = artist
        if album:
            params["album_name"] = album
        search_url = f"{LRCLIB_API}/search?{urlencode(params)}"
        results = _lrclib_get_json(search_url)
        if not isinstance(results, list):
            results = []

        # Fallback plain query if structured search returned nothing useful
        if not results and (title or artist):
            q = " ".join(x for x in (title, artist) if x).strip()
            results = _lrclib_get_json(f"{LRCLIB_API}/search?q={quote(q)}")
            if not isinstance(results, list):
                results = []

        scored: List[Tuple[float, dict]] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            sc = _lyrics_score(title, artist, item)
            if sc < 0.50:
                continue
            scored.append((sc, item))
        scored.sort(key=lambda x: x[0], reverse=True)

        if not scored:
            empty["link"] = f"https://lrclib.net/search?q={quote(' '.join(x for x in (title, artist) if x))}"
            return empty

        best_score, best = scored[0]
        # Ambiguity guard: if second is very close and different track, refuse to auto-paste
        if len(scored) > 1:
            second_score, second = scored[1]
            if (
                second_score >= best_score - 0.05
                and _norm(best.get("trackName", "")) != _norm(second.get("trackName", ""))
            ):
                return {
                    "status": "found_link_only",
                    "lyrics": "",
                    "source": "LRCLIB",
                    "confidence": "Low",
                    "match_title": best.get("trackName") or "",
                    "match_artist": best.get("artistName") or "",
                    "match_album": best.get("albumName") or "",
                    "link": f"https://lrclib.net/search?q={quote(title + ' ' + artist)}",
                    "message": "Multiple close matches — open source to choose the correct lyrics.",
                }

        plain = (best.get("plainLyrics") or "").strip()
        if best.get("instrumental") and not plain:
            return {
                "status": "not_found",
                "lyrics": "",
                "source": "LRCLIB",
                "confidence": "—",
                "match_title": best.get("trackName") or "",
                "match_artist": best.get("artistName") or "",
                "match_album": best.get("albumName") or "",
                "link": f"https://lrclib.net/{best.get('id')}" if best.get("id") else "",
                "message": "Track is instrumental — no lyrics.",
            }

        conf = "High" if best_score >= 0.85 else "Medium" if best_score >= 0.68 else "Low"
        link = f"https://lrclib.net/{best.get('id')}" if best.get("id") else (
            f"https://lrclib.net/search?q={quote(title + ' ' + artist)}"
        )

        # High/Medium confidence with plain lyrics → allow Paste
        if plain and conf in ("High", "Medium"):
            return {
                "status": "found",
                "lyrics": plain,
                "source": "LRCLIB",
                "confidence": conf,
                "match_title": best.get("trackName") or "",
                "match_artist": best.get("artistName") or "",
                "match_album": best.get("albumName") or "",
                "link": link,
                "message": f"Lyrics found ({conf} confidence via LRCLIB).",
            }

        # Low confidence or empty text → show link only, no Paste
        if plain:
            return {
                "status": "found_link_only",
                "lyrics": "",
                "source": "LRCLIB",
                "confidence": conf,
                "match_title": best.get("trackName") or "",
                "match_artist": best.get("artistName") or "",
                "match_album": best.get("albumName") or "",
                "link": link,
                "message": "Lyrics match is uncertain — open the source link instead of auto-paste.",
            }

        return {
            "status": "not_found",
            "lyrics": "",
            "source": "LRCLIB",
            "confidence": conf,
            "match_title": best.get("trackName") or "",
            "match_artist": best.get("artistName") or "",
            "match_album": best.get("albumName") or "",
            "link": link,
            "message": "Lyrics Not Found",
        }
    except Exception as exc:
        return {
            "status": "error",
            "lyrics": "",
            "source": "LRCLIB",
            "confidence": "—",
            "match_title": "",
            "match_artist": "",
            "match_album": "",
            "link": f"https://lrclib.net/search?q={quote(' '.join(x for x in (title, artist) if x))}",
            "message": f"Lyrics service unavailable ({type(exc).__name__}). Metadata research continues.",
        }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def research_music(title: str, artist: str = "", album: str = "") -> List[dict]:
    """Search multiple free (and optional) sources; return ranked candidates.

    Never raises solely because one source failed. Raises only when *every*
    attempted free source failed and no candidates were produced.
    """
    title = (title or "").strip()
    artist = (artist or "").strip()
    album = (album or "").strip()
    if not title and not artist:
        return []

    combined: List[dict] = []
    errors: List[str] = []
    sources_tried: List[str] = []

    # 1) Deezer (primary free)
    try:
        sources_tried.append("Deezer")
        combined.extend(_deezer_search(title, artist, limit=12))
        if artist and title:
            # second pass with plain text query
            combined.extend(_deezer_search(f"{title} {artist}", limit=8))
    except Exception as exc:
        errors.append(f"Deezer: {type(exc).__name__}")

    # 2) MusicBrainz
    try:
        sources_tried.append("MusicBrainz")
        combined.extend(_musicbrainz_search(title, artist, album))
    except Exception as exc:
        errors.append(f"MusicBrainz: {type(exc).__name__}")

    # 3) Apple Search as non-exclusive fallback
    try:
        sources_tried.append("Apple Search")
        terms = []
        if title and artist:
            terms.append(f"{title} {artist}")
        if title:
            terms.append(title)
        for term in list(dict.fromkeys(terms))[:2]:
            combined.extend(_itunes_search(term, limit=10))
    except Exception as exc:
        errors.append(f"Apple Search: {type(exc).__name__}")

    # 4) Optional Discogs
    try:
        discogs = _discogs_search(title, artist)
        if discogs:
            sources_tried.append("Discogs")
            combined.extend(discogs)
    except Exception as exc:
        errors.append(f"Discogs: {type(exc).__name__}")

    # 5) Optional Spotify
    try:
        spotify = _spotify_search(title, artist)
        if spotify:
            sources_tried.append("Spotify")
            combined.extend(spotify)
    except Exception as exc:
        errors.append(f"Spotify: {type(exc).__name__}")

    # Merge duplicates while preserving source provenance
    merged: Dict[Tuple[str, str, str], dict] = {}
    for item in combined:
        key = (
            _norm(item.get("title", "")),
            _norm(item.get("artist", "")),
            _norm(item.get("album", "")),
        )
        if not key[0]:
            continue
        if key not in merged:
            merged[key] = dict(item)
            merged[key]["sources"] = list(item.get("sources") or [])
            # per-field source tracking
            merged[key]["field_sources"] = {
                f: (item.get("sources") or ["?"])[0]
                for f in ("title", "artist", "album", "albumartist", "year", "genre", "track", "cover_url")
                if item.get(f)
            }
        else:
            old = merged[key]
            for field in (
                "album", "albumartist", "year", "genre", "track",
                "cover_url", "url", "mbid", "release_id", "provider_id",
            ):
                if not old.get(field) and item.get(field):
                    old[field] = item[field]
                    old.setdefault("field_sources", {})[field] = (item.get("sources") or ["?"])[0]
            old["sources"] = sorted(set(old.get("sources", []) + item.get("sources", [])))

    ranked = sorted(
        merged.values(),
        key=lambda item: _score(title, artist, album, item),
        reverse=True,
    )
    output: List[dict] = []
    for candidate in ranked:
        candidate["match_score"] = round(_score(title, artist, album, candidate), 3)
        if candidate["match_score"] < 0.42:
            continue
        candidate["confidence"] = (
            "High" if candidate["match_score"] >= 0.82
            else "Medium" if candidate["match_score"] >= 0.62
            else "Low"
        )
        candidate.setdefault("cover_url", "")
        candidate.setdefault("sources", [])
        candidate["source_text"] = ", ".join(dict.fromkeys(candidate["sources"])) or "Unknown"
        candidate.setdefault("field_sources", {})
        candidate["ai_analysis"] = "Pending" if _ai_available() else "Not configured"
        output.append(candidate)
        if len(output) >= 6:
            break

    # Optional AI re-ranking
    if output and _ai_available():
        try:
            output = _ai_analyze_candidates(title, artist, album, output)
            for item in output:
                item["ai_analysis"] = "Completed"
        except Exception:
            for item in output:
                item["ai_analysis"] = "Failed (non-fatal)"

    if errors and not output:
        raise RuntimeError(
            "No music source responded successfully: " + "; ".join(errors)
            + f" (tried: {', '.join(sources_tried)})"
        )
    return output


def enrich_selected(candidate: dict) -> dict:
    """Enrich a user-selected candidate (MusicBrainz details + cover). Failures leave known values intact."""
    result = dict(candidate)
    result["sources"] = list(result.get("sources") or [])
    if result.get("mbid"):
        try:
            result = _enrich_musicbrainz(result)
        except Exception as exc:
            result.setdefault("warnings", []).append(
                f"MusicBrainz enrichment unavailable: {type(exc).__name__}"
            )
    result["source_text"] = ", ".join(dict.fromkeys(result.get("sources") or []))
    return result


def download_cover(url: str) -> bytes:
    """Download cover art from known public hosts only."""
    allowed_prefixes = (
        "https://coverartarchive.org/",
        "https://is1-ssl.mzstatic.com/",
        "https://is2-ssl.mzstatic.com/",
        "https://is3-ssl.mzstatic.com/",
        "https://is4-ssl.mzstatic.com/",
        "https://is5-ssl.mzstatic.com/",
        "https://cdn-images.dzcdn.net/",
        "https://e-cdns-images.dzcdn.net/",
        "https://i.scdn.co/",
        "https://i.discogs.com/",
        "https://img.discogs.com/",
    )
    if not url or not any(url.startswith(p) for p in allowed_prefixes):
        raise ValueError("Unsupported artwork host")
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=20) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("Cover image is too large")
    return data


def format_research_result(song: dict, pending: Optional[dict] = None) -> str:
    """Produce a clean, multi-line research summary for Telegram (real newlines)."""
    p = pending or song
    lines = [
        "🔎 MUSIC RESEARCH RESULTS",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "",
        f"🎵 Title: {song.get('title') or 'Not found'}",
        f"👤 Artist: {song.get('artist') or 'Not found'}",
        f"💿 Album: {song.get('album') or 'Not found'}",
        f"🎙️ Album Artist: {song.get('albumartist') or 'Not found'}",
        f"📅 Year: {song.get('year') or 'Not found'}",
        f"🎼 Genre: {song.get('genre') or 'Not found'}",
        f"🔢 Track Number: {song.get('track') or 'Not found'}",
        f"🖼️ Cover Art: {'Available' if song.get('cover_url') or song.get('cover') else 'Not found'}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "",
        f"📚 Sources: {p.get('source_text') or song.get('source_text') or '—'}",
        f"🎯 Match Confidence: {p.get('confidence') or song.get('confidence') or 'Unverified'}",
        f"🧠 AI Analysis: {p.get('ai_analysis') or song.get('ai_analysis') or 'Not configured'}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "",
    ]

    # Lyrics section (independent lookup result stored on pending / song)
    lyrics_info = p.get("lyrics_info") or song.get("lyrics_info") or {}
    status = lyrics_info.get("status") or "not_found"
    lines.append("📝 Lyrics:")
    if status == "found" and lyrics_info.get("lyrics"):
        body = lyrics_info["lyrics"].strip()
        # Keep room for the rest of the message; full text is stored for Paste
        max_preview = 1800
        if len(body) > max_preview:
            preview = body[:max_preview].rsplit("\n", 1)[0] + "\n… (truncated — full text will be pasted)"
        else:
            preview = body
        lines.append(preview)
        lines.append("")
        lines.append(
            f"Source: {lyrics_info.get('source') or 'LRCLIB'} · "
            f"Confidence: {lyrics_info.get('confidence') or '—'}"
        )
        if lyrics_info.get("match_title") or lyrics_info.get("match_artist"):
            lines.append(
                f"Matched: {lyrics_info.get('match_artist') or '?'} — "
                f"{lyrics_info.get('match_title') or '?'}"
            )
        lines.append("Use the Paste Lyrics button to write this text into the MP3 Lyrics tag.")
    elif status == "found_link_only":
        lines.append(lyrics_info.get("message") or "Lyrics match is uncertain.")
        if lyrics_info.get("link"):
            lines.append(f"Link: {lyrics_info['link']}")
        lines.append("Paste Lyrics is disabled for this result.")
    elif status == "error":
        lines.append(lyrics_info.get("message") or "Lyrics service unavailable.")
        lines.append("Metadata research is unaffected.")
    else:
        lines.append(lyrics_info.get("message") or "Lyrics Not Found")
        if lyrics_info.get("link"):
            lines.append(f"Search: {lyrics_info['link']}")

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "Select the fields you want to apply.",
        "Lyrics are only written when you press Paste Lyrics.",
    ])
    text = "\n".join(lines)
    # Telegram caption limit is 1024; message limit 4096
    return text[:4000]
