"""Free multi-source music research for Music Tag Bot.

Uses public iTunes Search API and MusicBrainz APIs; no Genius token or paid AI API.
The module never fabricates metadata and never downloads copyrighted lyrics.
"""
from __future__ import annotations

import json
import re
import time
from difflib import SequenceMatcher
from urllib.parse import urlencode
from urllib.request import Request, urlopen

MUSICBRAINZ_API = "https://musicbrainz.org/ws/2"
ITUNES_API = "https://itunes.apple.com/search"
USER_AGENT = "MusicTagBot/8.1.2 (music metadata research; contact: bot-owner)"


def _get_json(url: str, timeout: int = 15) -> dict:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _norm(value: str) -> str:
    value = (value or "").casefold()
    value = re.sub(r"\b(feat(?:uring)?|ft)\.?\b", " ", value)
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


def _score(title: str, artist: str, album: str, candidate: dict) -> float:
    score = _similarity(title, candidate.get("title", "")) * 0.58
    if artist and candidate.get("artist"):
        score += _similarity(artist, candidate["artist"]) * 0.34
    if album and candidate.get("album"):
        score += _similarity(album, candidate["album"]) * 0.08
    return score


def _itunes_search(term: str, limit: int = 15) -> list[dict]:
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
            "sources": ["Apple/iTunes Search"],
            "provider_id": str(item.get("trackId") or ""),
        })
    return results


def _musicbrainz_search(title: str, artist: str, album: str = "") -> list[dict]:
    if not title:
        return []
    query = f'recording:"{title}"'
    if artist:
        query += f' AND artist:"{artist}"'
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
            if _similarity(album, release.get("title", "")) < .45:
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
    """Fetch genre and exact release track position for one selected candidate."""
    mbid = candidate.get("mbid")
    release_id = candidate.get("release_id")
    if not mbid:
        return candidate
    time.sleep(1.05)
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
        candidate["sources"].append("MusicBrainz genres")
    if not release_id:
        releases = detail.get("releases") or []
        if releases:
            preferred = max(releases, key=lambda r: _similarity(candidate.get("album", ""), r.get("title", "")))
            release_id = preferred.get("id")
            if not candidate.get("album"):
                candidate["album"] = preferred.get("title") or ""
            if not candidate.get("year"):
                candidate["year"] = (preferred.get("date") or "")[:4]
            if not candidate.get("albumartist"):
                candidate["albumartist"] = _artist_credit(preferred.get("artist-credit"))
    if release_id:
        time.sleep(1.05)
        release_url = MUSICBRAINZ_API + f"/release/{release_id}?" + urlencode({
            "inc": "recordings+artists", "fmt": "json"
        })
        release_detail = _get_json(release_url, timeout=20)
        candidate["albumartist"] = candidate.get("albumartist") or _artist_credit(release_detail.get("artist-credit"))
        for medium in release_detail.get("media") or []:
            for pos, track in enumerate(medium.get("tracks") or [], 1):
                rec = track.get("recording") or {}
                if rec.get("id") == mbid:
                    candidate["track"] = str(track.get("position") or track.get("number") or pos)
                    break
            if candidate.get("track"):
                break
        candidate["cover_url"] = candidate.get("cover_url") or f"https://coverartarchive.org/release/{release_id}/front-500"
        candidate["sources"].append("MusicBrainz release tracklist")
    return candidate


def research_music(title: str, artist: str = "", album: str = "") -> list[dict]:
    """Run up to six free searches across iTunes and MusicBrainz; return ranked candidates."""
    title, artist, album = (title or "").strip(), (artist or "").strip(), (album or "").strip()
    if not title and not artist:
        return []

    queries = []
    if title and artist:
        queries.append(" ".join((title, artist)))
    if title:
        queries.append(title)
    if title and artist and album:
        queries.append(" ".join((title, artist, album)))
    # De-duplicate, limit to three iTunes + one MusicBrainz query (up to six logical passes).
    queries = list(dict.fromkeys(q for q in queries if q))[:3]

    combined = []
    errors = []
    for term in queries:
        try:
            combined.extend(_itunes_search(term, limit=12))
        except Exception as exc:
            errors.append(f"iTunes: {type(exc).__name__}")
    try:
        combined.extend(_musicbrainz_search(title, artist, album))
    except Exception as exc:
        errors.append(f"MusicBrainz: {type(exc).__name__}")

    # Merge duplicate provider results without losing source provenance.
    merged = {}
    for item in combined:
        key = (_norm(item.get("title")), _norm(item.get("artist")), _norm(item.get("album")))
        if not key[0]:
            continue
        if key not in merged:
            merged[key] = item
        else:
            old = merged[key]
            for field in ("album", "albumartist", "year", "genre", "track", "cover_url", "url", "mbid", "release_id"):
                if not old.get(field) and item.get(field):
                    old[field] = item[field]
            old["sources"] = sorted(set(old.get("sources", []) + item.get("sources", [])))

    ranked = sorted(
        merged.values(),
        key=lambda item: _score(title, artist, album, item),
        reverse=True,
    )
    output = []
    for candidate in ranked:
        candidate["match_score"] = round(_score(title, artist, album, candidate), 3)
        if candidate["match_score"] < 0.48:
            continue
        candidate["confidence"] = (
            "High" if candidate["match_score"] >= .82
            else "Medium" if candidate["match_score"] >= .65
            else "Low"
        )
        output.append(candidate)
        if len(output) >= 5:
            break

    # Do not spend more requests on weak/ambiguous results; enrich only the best
    # candidate now, and the selected candidate can be enriched on demand.
    for item in output:
        item.setdefault("cover_url", "")
        item.setdefault("sources", [])
        item["source_text"] = ", ".join(item["sources"]) or "Unknown"
    if errors and not output:
        raise RuntimeError("No free music source responded: " + "; ".join(errors))
    return output


def enrich_selected(candidate: dict) -> dict:
    """Enrich the user-selected MusicBrainz result; failures leave known values intact."""
    result = dict(candidate)
    result["sources"] = list(result.get("sources") or [])
    if result.get("mbid"):
        try:
            result = _enrich_musicbrainz(result)
        except Exception as exc:
            result.setdefault("warnings", []).append(f"MusicBrainz enrichment unavailable: {type(exc).__name__}")
    result["source_text"] = ", ".join(dict.fromkeys(result.get("sources") or []))
    return result


def download_cover(url: str) -> bytes:
    allowed = (
        "https://coverartarchive.org/",
        "https://is1-ssl.mzstatic.com/",
        "https://is2-ssl.mzstatic.com/",
        "https://is3-ssl.mzstatic.com/",
        "https://is4-ssl.mzstatic.com/",
        "https://is5-ssl.mzstatic.com/",
    )
    if not url or not url.startswith(allowed):
        raise ValueError("Unsupported artwork host")
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=20) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("Cover image is too large")
    return data
