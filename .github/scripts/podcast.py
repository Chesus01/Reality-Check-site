#!/usr/bin/env python3
"""Reality Check podcast import for the Watch pages.

Runs inside the existing site refresh (build_site.py). It reads the public
podcast RSS feed, matches each episode to an existing /watch/<youtubeId>/ page
and keeps the last verified result in data/podcast.json.

Rules (from the Dec 16 2026 brief):
- Only episodes in the public RSS feed are listed. Podcast Studio decides what
  is published; this script never infers approval from a YouTube upload.
- Matching is exact: the final filename of the enclosure URL, without ".mp3",
  must equal an archived YouTube video id (case sensitive). Titles are never
  used for matching.
- The GUID to video id mapping is persisted in data/podcast.json. A GUID never
  moves to another video and a video never gets a second GUID, so a repeat
  import cannot create a duplicate.
- The feed is untrusted input: HTTPS only, approved origins only (redirects
  included), size limits, no DTD or entity declarations, and only a few plain
  text fields are kept. The full XML never reaches the browser, and the owner
  email is never read.
- If anything fails, the last verified listings stay as they are.
"""
import datetime as dt
import email.utils
import json
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
CONFIG_PATH = DATA / "podcast-config.json"
CACHE_PATH = DATA / "podcast.json"

MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_CHAPTERS_BYTES = 512 * 1024
TIMEOUT = 20
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

NS = {
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "podcast": "https://podcastindex.org/namespace/1.0",
}


class FeedError(Exception):
    pass


# ───────────────────────── config ─────────────────────────
def load_config(path=CONFIG_PATH):
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return cfg if isinstance(cfg, dict) else None


def origin_of(url):
    p = urllib.parse.urlsplit(url or "")
    if p.scheme != "https" or not p.hostname:
        return None
    port = f":{p.port}" if p.port and p.port != 443 else ""
    return f"https://{p.hostname.lower()}{port}"


def allowed(url, cfg):
    o = origin_of(url)
    return bool(o) and o in {origin_of(x) for x in cfg.get("allowed_origins", [])}


# Show links: each one is shown only when enabled and the URL is the expected
# public listing page (never a sign in page, search page or guess).
LINK_RULES = {
    "spotify": re.compile(r"^https://open\.spotify\.com/show/[A-Za-z0-9]{22}/?$"),
    "apple": re.compile(r"^https://podcasts\.apple\.com/[a-z]{2}/podcast/[a-z0-9-]+/id\d+/?$"),
}


def feed_ok(cache):
    """True when the last refresh read the feed successfully."""
    return bool(cache.get("updated")) and not cache.get("last_error")


def show_links(cfg, feed_working=True):
    """Returns [(key, label, url)] for the enabled, valid show links. The RSS
    button is hidden while the feed itself is failing."""
    if not cfg:
        return []
    links = []
    show = cfg.get("show_links", {})
    for key, label in (("spotify", "Spotify"), ("apple", "Apple Podcasts")):
        item = show.get(key) or {}
        url = (item.get("url") or "").strip()
        if item.get("enabled") and LINK_RULES[key].match(url):
            links.append((key, label, url))
    rss = show.get("rss") or {}
    if rss.get("enabled") and feed_working and allowed(cfg.get("feed_url"), cfg):
        links.append(("rss", "RSS", cfg["feed_url"]))
    return links


# ───────────────────────── safe fetch ─────────────────────────
class _AllowlistRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, cfg):
        self.cfg = cfg

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        if not allowed(newurl, self.cfg):
            raise FeedError(f"redirect to an origin that is not approved: {origin_of(newurl) or 'non HTTPS'}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_bytes(url, cfg, limit, opener=None):
    if not allowed(url, cfg):
        raise FeedError(f"origin not approved: {origin_of(url) or 'non HTTPS URL'}")
    opener = opener or urllib.request.build_opener(_AllowlistRedirect(cfg))
    req = urllib.request.Request(url, headers={"User-Agent": "rcweb3.xyz site refresh"})
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            if r.status != 200:
                raise FeedError(f"HTTP {r.status}")
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise FeedError(f"HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise FeedError(f"network error: {e.reason}") from None
    if len(data) > limit:
        raise FeedError("response too large")
    return data


# ───────────────────────── parsing ─────────────────────────
def parse_xml(raw):
    # No DTDs or entity declarations at all: this rules out external entities
    # and entity expansion before the parser sees the document.
    low = raw.lower()
    if b"<!doctype" in low or b"<!entity" in low:
        raise FeedError("feed contains a DTD or entity declaration")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise FeedError(f"XML parse error: {e}") from None
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise FeedError("not an RSS 2.0 feed")
    return channel


def clean_text(s, limit=300):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s[:limit]


def parse_duration(s):
    s = (s or "").strip()
    if re.fullmatch(r"\d+", s):
        return int(s)
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", s)
    if m:
        h, mi, sec = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
        return h * 3600 + mi * 60 + sec
    return 0


def parse_explicit(s):
    s = (s or "").strip().lower()
    if s in ("true", "yes", "explicit"):
        return True
    if s in ("false", "no", "clean"):
        return False
    return None  # not stated in the feed: show nothing


def parse_date(s):
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except Exception:
        return ""


def video_id_from_enclosure(url):
    """Final filename of the URL path, without .mp3, exactly as written."""
    path = urllib.parse.urlsplit(url).path
    name = path.rsplit("/", 1)[-1]
    if not name.endswith(".mp3"):
        return None
    stem = name[: -len(".mp3")]
    return stem if VIDEO_ID_RE.match(stem) else None


def parse_items(channel, cfg):
    """Returns (podcast_guid, [item dicts], [warnings]). No network calls here."""
    warnings = []
    pguid = clean_text(channel.findtext("podcast:guid", default="", namespaces=NS), 80)
    items = []
    for it in channel.findall("item"):
        guid = clean_text(it.findtext("guid", default=""), 200)
        enc = it.find("enclosure")
        if not guid or enc is None:
            warnings.append("item without guid or enclosure skipped")
            continue
        url = (enc.get("url") or "").strip()
        if not allowed(url, cfg):
            warnings.append(f"{guid}: enclosure origin not approved, skipped")
            continue
        vid = video_id_from_enclosure(url)
        if not vid:
            warnings.append(f"{guid}: enclosure filename is not a YouTube id, skipped")
            continue
        try:
            length = int(enc.get("length") or 0)
        except ValueError:
            length = 0
        chap = it.find("podcast:chapters", NS)
        chap_url = (chap.get("url") or "").strip() if chap is not None else ""
        items.append({
            "guid": guid,
            "video_id": vid,
            "title": clean_text(it.findtext("title", default=""), 200),
            "audio_url": url,
            "length": length,
            "type": (enc.get("type") or "").strip()[:40],
            "duration_seconds": parse_duration(it.findtext("itunes:duration", default="", namespaces=NS)),
            "published": parse_date(it.findtext("pubDate", default="")),
            "explicit": parse_explicit(it.findtext("itunes:explicit", default="", namespaces=NS)),
            "chapters_url": chap_url,
        })
    return pguid, items, warnings


def parse_chapters_json(raw, duration):
    doc = json.loads(raw.decode("utf-8"))
    out = []
    for c in doc.get("chapters", []) if isinstance(doc, dict) else []:
        if not isinstance(c, dict) or c.get("toc") is False:
            continue
        t, title = c.get("startTime"), c.get("title")
        if not isinstance(t, (int, float)) or isinstance(t, bool) or t < 0 or not isinstance(title, str):
            continue
        if duration and t >= duration:
            continue
        title = clean_text(title, 120)
        if title:
            out.append({"t": int(t), "title": title})
    out.sort(key=lambda c: c["t"])
    if len(out) < 2 or out[0]["t"] != 0 or any(b["t"] <= a["t"] for a, b in zip(out, out[1:])):
        return []  # not a usable chapter list
    return out


# ───────────────────────── refresh ─────────────────────────
def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def empty_cache():
    return {"updated": None, "last_attempt": None, "last_error": None, "podcast_guid": "", "guid_map": {}, "episodes": {}}


def load_cache(path=CACHE_PATH):
    try:
        c = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(c, dict) and isinstance(c.get("episodes"), dict) and isinstance(c.get("guid_map"), dict):
            return c
    except Exception:
        pass
    return empty_cache()


def build_listing(items, archive_ids, cache, cfg, fetch=None):
    """Applies the matching rules. Returns (episodes, guid_map, warnings)."""
    guid_map = dict(cache.get("guid_map", {}))
    old_eps = cache.get("episodes", {})
    episodes, warnings = {}, []
    for it in items:
        guid, vid = it["guid"], it["video_id"]
        if vid not in archive_ids:
            warnings.append(f"{guid}: no Watch page for {vid}, audio not shown")
            continue
        mapped = guid_map.get(guid)
        if mapped and mapped != vid:
            warnings.append(f"{guid}: already mapped to {mapped}, refusing to move it to {vid}")
            continue
        owner = next((g for g, v in guid_map.items() if v == vid and g != guid), None)
        if owner:
            warnings.append(f"{guid}: {vid} already belongs to {owner}, duplicate skipped")
            continue
        if vid in episodes:
            warnings.append(f"{guid}: {vid} appears twice in the feed, duplicate skipped")
            continue
        guid_map[guid] = vid
        ep = {k: it[k] for k in ("guid", "title", "audio_url", "length", "type", "duration_seconds", "published", "explicit", "chapters_url")}
        ep["chapters"] = []
        if it["chapters_url"]:
            prev = old_eps.get(vid, {})
            try:
                raw = (fetch or fetch_bytes)(it["chapters_url"], cfg, MAX_CHAPTERS_BYTES)
                ep["chapters"] = parse_chapters_json(raw, it["duration_seconds"])
                if not ep["chapters"]:
                    warnings.append(f"{guid}: chapters file has no usable chapters")
            except Exception as e:
                # keep the last verified chapters for this same file, if any
                if prev.get("guid") == guid and prev.get("chapters_url") == it["chapters_url"]:
                    ep["chapters"] = prev.get("chapters", [])
                warnings.append(f"{guid}: chapters fetch failed ({e})")
        episodes[vid] = ep
    return episodes, guid_map, warnings


def refresh(archive_ids, cfg=None, cache_path=CACHE_PATH, fetch=None):
    """Fetches the feed and updates the cache. Never raises: on any failure the
    last verified listings are kept and the error is recorded."""
    cfg = cfg if cfg is not None else load_config()
    cache = load_cache(cache_path)
    if not cfg or not cfg.get("feed_url"):
        print("Podcast: no feed configured; skipping")
        return cache
    cache["last_attempt"] = now_iso()
    try:
        raw = (fetch or fetch_bytes)(cfg["feed_url"], cfg, MAX_FEED_BYTES)
        channel = parse_xml(raw)
        pguid, items, warnings = parse_items(channel, cfg)
        if not items:
            raise FeedError("feed has no usable episodes; keeping the last verified list")
        episodes, guid_map, more = build_listing(items, set(archive_ids), cache, cfg, fetch)
        warnings += more
        cache.update({
            "updated": now_iso(), "last_error": None, "podcast_guid": pguid or cache.get("podcast_guid", ""),
            "guid_map": guid_map, "episodes": episodes, "warnings": warnings,
        })
        for w in warnings:
            print(f"::warning::Podcast: {w}")
        print(f"Podcast: {len(episodes)} episodes with audio")
    except Exception as e:
        cache["last_error"] = str(e)[:300]
        print(f"::warning::Podcast feed refresh failed, keeping the last verified listings: {e}")
    save_cache(cache, cache_path)
    return cache


def save_cache(cache, path=CACHE_PATH):
    old = load_cache(path)
    # Skip commit noise when only the attempt stamps changed.
    strip = lambda c: {k: v for k, v in c.items() if k not in ("updated", "last_attempt")}
    if path.exists() and strip(old) == strip(cache):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True
