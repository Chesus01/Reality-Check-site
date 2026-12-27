#!/usr/bin/env python3
"""Reality Check video feed and Watch section builder.

1. Fetch (only when YOUTUBE_API_KEY is set): reads the channel uploads playlist
   (playlistItems, 1 quota unit a call) and video details (videos, 1 unit per
   50 ids). Writes data/episodes.json, data/shorts.json, data/interviews.json,
   data/latest-videos.json and keeps every episode ever seen in
   data/episode-archive.json so episode pages never disappear.
2. Render (always): writes /watch/<id>/index.html for every archived episode,
   fills the BUILD markers in watch/index.html and index.html, and writes
   sitemap.xml and robots.txt.

If the API call fails, the last good data is kept and the pages still render.
"""
import datetime as dt
import html
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
SITE = "https://rcweb3.xyz"
CHANNEL_ID = "UCoXM9ehSmDW-VaRltwiWXwQ"
UPLOADS_PLAYLIST = "UU" + CHANNEL_ID[2:]
INTERVIEWS_PLAYLIST_ID = os.environ.get("INTERVIEWS_PLAYLIST_ID", "").strip()
MAX_EPISODES = 60
MAX_SHORTS = 12
SHORT_MAX_SECONDS = 180
NEWSLETTER_HOOK = "https://hook.us2.make.com/jh06mlsk6gid56s52oypwek3sb4cotaj"

# Used until an interviews playlist id is set (the Abstract one is removed).
FALLBACK_INTERVIEWS = [
    {"id": "UpkfbNVKi1Y", "title": "Reality Check with Diam: L1 Quantum Safe Blockchain"},
    {"id": "umWTtU-U4Z8", "title": "Reality Check: Chimpers / Online Shop & Dojo"},
]

TOPICS = [
    ("Crypto & Markets", r"(\$[a-z]{2,12}\b|\b(crypto|hacks?|exploits?|binance|coinbase|kraken|ledger|bitget|pump ?fun|defi|robinhood chain|onchain|chain|stablecoins?|airdrops?|cpi|inflation|rates?|jobs report|recession|bitcoin|btc|eth|ethereum|solana|sol|xrp|altcoins?|memecoins?|tokens?|markets?|trading|perps|etfs?|fed|macro|stocks?|nasdaq|bull|bear(ish)? market|bottom|pump|dump|price|\d+k)\b)"),
    ("NFTs & Culture", r"\b(nfts?|pfps?|mint(ing|s)?|opensea|blur|ordinals|creepz|chimpers|pudgy|penguins|culture|memes?|art|collectors?|genuine undead)\b"),
    ("Pokémon & TCG", r"(pok[eé]mon|\btcg\b|card ?wall|one piece|\bslabs?\b|\bpsa\b|\bcards?\b|\bpulls?\b|booster|graded)"),
    ("Gaming", r"\b(gaming|games?|gamers?|esports|blinko|arcade|steam|play to earn|playtest|gta ?6?|nintendo|switch 2|playstation|ps5|xbox|fortnite|roblox|casino|ryft)\b"),
    ("Interviews", r"(\binterviews?\b|\bfounders?\b|\bama\b|\bceo\b|\bcto\b|\bsits? down\b|\b1 ?on ?1\b|\bone on one\b|^reality check with\b|\bjoins reality check\b|\bof \w+ joins\b)"),
    ("AI & Tech", r"\b(ai|a\.i\.|anthropic|openai|chatgpt|claude|grok|gemini|nvidia|tech|quantum|robots?|apple|google|tesla|agents?)\b"),
]

# Opening words of the standard paragraphs every episode description repeats.
BOILERPLATE = (
    "plus our daily cardwall segment", "today's partners", "todays partners", "reality check is a live",
    "live monday through friday", "every show includes", "we question everything", "follow along for",
    "follow on x", "question. think. verify", "#", "http", "shop graded cards",
)

CHAPTER_RE = re.compile(r"^\s*[\(\[]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]?\s*[-–—:|•>]*\s*(.+?)\s*$")


# ───────────────────────── helpers ─────────────────────────
def esc(s):
    return html.escape(s or "", quote=True)


def parse_iso_duration(iso):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def dur_text(sec):
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m" if m else f"{h}h"
    if m:
        return f"{m}m"
    return f"{s}s"


def iso_duration(sec):
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    out = "PT"
    if h:
        out += f"{h}H"
    if m:
        out += f"{m}M"
    if s or out == "PT":
        out += f"{s}S"
    return out


def ts_to_sec(ts):
    parts = [int(p) for p in ts.split(":")]
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec


def parse_chapters(desc):
    chapters = []
    for line in (desc or "").splitlines():
        m = CHAPTER_RE.match(line)
        if m and m.group(2):
            chapters.append({"t": ts_to_sec(m.group(1)), "time": m.group(1), "label": m.group(2)[:120]})
    # Only real chapter lists count: at least 2 and in time order.
    if len(chapters) < 2 or any(b["t"] <= a["t"] for a, b in zip(chapters, chapters[1:])):
        return []
    return chapters


def summary(desc, limit=220):
    """Short readable summary: drops chapter lines, links and hashtag lines."""
    keep = []
    for line in (desc or "").splitlines():
        if CHAPTER_RE.match(line) or re.match(r"^\s*#", line):
            continue
        line = re.sub(r"https?://\S+", "", line).strip()
        if line:
            keep.append(line)
    text = re.sub(r"\s+", " ", " ".join(keep)).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "..."
    return text


def topic_tags(title, desc, is_interview=False):
    # Topics read the title plus the start of the description (boilerplate links
    # and sponsor reads usually sit lower down). Interviews come from the title
    # or the interviews playlist only, so "with Kenny" in a description doesn't count.
    title_l = (title or "").lower()
    # The episode's own summary is the first paragraph. Later paragraphs are the
    # standard show text that every episode repeats, so they would tag everything.
    first_para = ""
    for para in re.split(r"\n\s*\n", (desc or "").strip()):
        lines = [l for l in para.splitlines() if not l.strip().lower().startswith(BOILERPLATE)]
        if lines:
            first_para = "\n".join(lines)
            break
    text = f"{title_l}\n{first_para[:400].lower()}"
    tags = []
    for name, rx in TOPICS:
        hay = title_l if name == "Interviews" else text
        if re.search(rx, hay, re.I):
            tags.append(name)
    if is_interview and "Interviews" not in tags:
        tags.append("Interviews")
    return tags


def nice_date(iso):
    try:
        d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return d.strftime("%b %-d, %Y")
    except Exception:
        return ""


def best_thumb(thumbs, vid):
    for k in ("maxres", "standard", "high", "medium", "default"):
        if thumbs.get(k, {}).get("url"):
            return thumbs[k]["url"].split("?")[0]
    return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"


def card_thumb(vid):
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, obj):
    """Write JSON, but skip the write when only the "updated" stamp would change."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and isinstance(obj, dict):
        old = read_json(path, None)
        if isinstance(old, dict) and {k: v for k, v in old.items() if k != "updated"} == {k: v for k, v in obj.items() if k != "updated"}:
            return False
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def write_if_changed(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


# ───────────────────────── fetch ─────────────────────────
def api(endpoint, **params):
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    url = f"https://www.googleapis.com/youtube/v3/{endpoint}?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


def playlist_ids(playlist_id, max_pages):
    ids, token = [], None
    for _ in range(max_pages):
        p = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
        if token:
            p["pageToken"] = token
        data = api("playlistItems", **p)
        ids += [it["contentDetails"]["videoId"] for it in data.get("items", [])]
        token = data.get("nextPageToken")
        if not token:
            break
    return ids


def video_details(ids):
    items = []
    for i in range(0, len(ids), 50):
        data = api("videos", part="snippet,contentDetails,liveStreamingDetails", id=",".join(ids[i:i + 50]), maxResults=50)
        items += data.get("items", [])
    order = {v: n for n, v in enumerate(ids)}
    return sorted(items, key=lambda it: order.get(it["id"], 10 ** 9))


def to_record(item, interview_ids=()):
    sn, cd = item["snippet"], item["contentDetails"]
    live = item.get("liveStreamingDetails") or {}
    secs = parse_iso_duration(cd.get("duration"))
    desc = sn.get("description", "")
    published = live.get("actualStartTime") or sn.get("publishedAt", "")
    vid = item["id"]
    return {
        "id": vid,
        "title": sn.get("title", "").strip(),
        "published": published,
        "duration_seconds": secs,
        "duration": dur_text(secs),
        "description": desc[:400],
        "description_full": desc,
        "thumbnail": best_thumb(sn.get("thumbnails", {}), vid),
        "live_stream": bool(live.get("actualStartTime")),
        "chapters": parse_chapters(desc),
        "tags": topic_tags(sn.get("title", ""), desc, vid in interview_ids),
        "broadcast": sn.get("liveBroadcastContent", "none"),
    }


def public(rec):
    out = {k: v for k, v in rec.items() if k not in ("description_full", "broadcast")}
    return out


def fetch():
    interview_items = []
    if INTERVIEWS_PLAYLIST_ID:
        iids = playlist_ids(INTERVIEWS_PLAYLIST_ID, 2)
        interview_items = video_details(iids)
    interview_ids = {it["id"] for it in interview_items} or {v["id"] for v in FALLBACK_INTERVIEWS}

    ids = playlist_ids(UPLOADS_PLAYLIST, 6)
    episodes, shorts = [], []
    for item in video_details(ids):
        rec = to_record(item, interview_ids)
        if rec["broadcast"] != "none" or rec["duration_seconds"] == 0:
            continue  # live right now or scheduled; picked up once it is a VOD
        if rec["duration_seconds"] > SHORT_MAX_SECONDS:
            if len(episodes) < MAX_EPISODES:
                episodes.append(rec)
        elif len(shorts) < MAX_SHORTS:
            shorts.append(rec)
    if not episodes:
        raise RuntimeError("YouTube returned no episodes")
    episodes.sort(key=lambda r: r["published"], reverse=True)

    if interview_items:
        interviews = [public(to_record(it, interview_ids)) for it in interview_items
                      if it["snippet"].get("liveBroadcastContent", "none") == "none"]
        interviews.sort(key=lambda r: r["published"], reverse=True)
    else:
        interviews = [dict(v, thumbnail=f"https://i.ytimg.com/vi/{v['id']}/hqdefault.jpg") for v in FALLBACK_INTERVIEWS]

    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"
    archive = read_json(DATA / "episode-archive.json", {"episodes": {}})
    for rec in episodes:
        archive["episodes"][rec["id"]] = {k: v for k, v in rec.items() if k != "broadcast"}
    archive["updated"] = now

    write_json(DATA / "episodes.json", {"updated": now, "episodes": [public(r) for r in episodes]})
    write_json(DATA / "shorts.json", {"updated": now, "shorts": [public(r) for r in shorts]})
    write_json(DATA / "interviews.json", {"updated": now, "playlist_id": INTERVIEWS_PLAYLIST_ID or None, "interviews": interviews})
    write_json(DATA / "episode-archive.json", archive)
    write_json(DATA / "latest-videos.json", {
        "videos": [{"id": r["id"], "title": r["title"], "thumbnail": r["thumbnail"]} for r in episodes[:6]],
        "updated": now,
    })
    print(f"Fetched {len(episodes)} episodes, {len(shorts)} shorts, {len(interviews)} interviews")


# ───────────────────────── shared markup ─────────────────────────
ICONS = {
    "tiktok": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M19.6 6.7a4.8 4.8 0 0 1-3.8-4.2V2h-3.4v13.4a2.9 2.9 0 1 1-2-2.7V9.2a6.3 6.3 0 1 0 5.4 6.2V8.6a8.2 8.2 0 0 0 4.8 1.5V6.7h-1z"/></svg>',
    "instagram": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r="1.2" fill="currentColor" stroke="none"/></svg>',
    "youtube": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.5 12 3.5 12 3.5s-7.5 0-9.4.6A3 3 0 0 0 .5 6.2 31 31 0 0 0 0 12a31 31 0 0 0 .5 5.8 3 3 0 0 0 2.1 2.1c1.9.6 9.4.6 9.4.6s7.5 0 9.4-.6a3 3 0 0 0 2.1-2.1A31 31 0 0 0 24 12a31 31 0 0 0-.5-5.8zM9.6 15.6V8.4l6.2 3.6-6.2 3.6z"/></svg>',
    "x": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-4.714-6.231-5.401 6.231H2.748l7.73-8.835L1.254 2.25H8.08l4.253 5.622L18.244 2.25zm-1.161 17.52h1.833L7.084 4.126H5.117z"/></svg>',
    "kick": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M3 3h5v4h2V5h2V3h9v6h-2v2h-2v2h2v2h2v6h-9v-2h-2v-2H8v4H3V3z"/></svg>',
}
SOCIALS = [
    ("tiktok", "TikTok", "https://www.tiktok.com/@chesus_02"),
    ("instagram", "Instagram", "https://www.instagram.com/chesus02/"),
    ("youtube", "YouTube", "https://www.youtube.com/@RealityCheckWeb3"),
    ("x", "X", "https://x.com/chesus"),
    ("kick", "Kick", "https://kick.com/chesus"),
]


def social_icons(cls="social-icons"):
    links = "".join(
        f'<a href="{url}" target="_blank" rel="noopener" aria-label="Chesus on {label}" title="{label}">{ICONS[key]}</a>'
        for key, label, url in SOCIALS
    )
    return f'<div class="{cls}">{links}</div>'


NAV = """<nav>
  <a href="/" class="nav-logo">
    <img src="/assets/RC Favicon Logo.png" alt="Reality Check" />
    <span class="nav-logo-text">Reality Check</span>
  </a>
  <ul class="nav-links">
    <li><a href="/">Home</a></li>
    <li><a href="/watch">Watch</a></li>
    <li><a href="/sponsors">Sponsors</a></li>
    <li><a href="/newsletter">Newsletter</a></li>
    <li><a href="/partners">Partner With Us</a></li>
    <li class="nav-dropdown">
      <a href="#">The Team &#9660;</a>
      <div class="nav-dropdown-menu">
        <a href="/chesus">Chesus</a>
        <a href="/kennypowerz">Kenny Powerz</a>
        <a href="/anidiot">AnIdiot</a>
      </div>
    </li>
  </ul>
  <div class="nav-cta">
    <a href="https://x.com/RealityCheck_RR" target="_blank" rel="noopener">
      <svg class="x-icon" viewBox="0 0 24 24"><path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-4.714-6.231-5.401 6.231H2.748l7.73-8.835L1.254 2.25H8.08l4.253 5.622L18.244 2.25zm-1.161 17.52h1.833L7.084 4.126H5.117z"/></svg>
      Follow on X
    </a>
  </div>
  <div class="hamburger" aria-label="Toggle navigation" role="button" tabindex="0">
    <span></span><span></span><span></span>
  </div>
</nav>
<div class="mobile-nav">
  <a href="/">Home</a>
  <a href="/watch">Watch</a>
  <a href="/sponsors">Sponsors</a>
  <a href="/newsletter">Newsletter</a>
  <a href="/partners">Partner With Us</a>
  <span class="mobile-nav-label">The Team</span>
  <a href="/chesus" class="mobile-nav-sub">Chesus</a>
  <a href="/kennypowerz" class="mobile-nav-sub">Kenny Powerz</a>
  <a href="/anidiot" class="mobile-nav-sub">AnIdiot</a>
  <a href="https://discord.gg/xngreYDBMC" target="_blank" rel="noopener" style="color:#a5aeff;font-weight:700;">Join Discord</a>
</div>"""


def footer():
    return f"""<footer>
  <a href="/" class="footer-logo">
    <img src="/assets/RC Favicon Logo.png" alt="Reality Check" />
    <span style="font-weight:700;font-size:14px;color:var(--text);">Reality Check</span>
  </a>
  <span class="footer-copy">Live Monday to Friday &middot; 11 AM ET</span>
  <div class="footer-links">
    <a href="/watch">Watch</a>
    <a href="/partners">Partner With Us</a>
    <a href="/chesus">Chesus</a>
    <a href="/kennypowerz">Kenny Powerz</a>
    <a href="/anidiot">AnIdiot</a>
    <a href="mailto:realitycheckrr@gmail.com">Contact</a>
  </div>
  <!-- FOOTER-SOCIALS -->{social_icons("footer-socials")}<!-- /FOOTER-SOCIALS -->
</footer>"""


NEWSLETTER = f"""<section class="section nl-band" id="newsletter">
    <div class="section-inner nl-inner">
      <div>
        <p class="section-label">The Checkpoint</p>
        <h2>Get the daily <span class="orange">Web3 briefing.</span></h2>
        <p class="nl-sub">Crypto, NFTs, markets, gaming and the signal that matters, in your inbox every weekday at 7 AM ET. Free.</p>
      </div>
      <form class="nl-form" data-hook="{NEWSLETTER_HOOK}">
        <input type="email" required placeholder="Enter your email address" aria-label="Email address" />
        <button type="submit" class="btn btn-orange">Subscribe Free</button>
      </form>
    </div>
  </section>"""


AUDIO = {}  # video id -> approved podcast record, filled in render()


def ep_card(ep, heading="h3"):
    vid = ep["id"]
    live = '<span class="ep-live-tag">Live</span>' if ep.get("live_stream") else ""
    if vid in AUDIO:
        live += '<span class="ep-audio-tag">Audio</span>'
    return (
        f'<a class="ep-card" href="/watch/{vid}/">'
        f'<div class="ep-thumb"><img src="{card_thumb(vid)}" alt="{esc(ep["title"])}" loading="lazy" width="320" height="180" />'
        f'<span class="ep-dur">{esc(ep.get("duration", ""))}</span><span class="ep-play" aria-hidden="true"></span></div>'
        f'<div class="ep-card-body"><{heading} class="ep-card-title">{esc(ep["title"])}</{heading}>'
        f'<div class="ep-meta">{nice_date(ep.get("published", ""))}{live}</div></div></a>'
    )


def lite_player(ep, cls="lite-yt"):
    vid = ep["id"]
    return (
        f'<div class="{cls}" data-id="{vid}" data-title="{esc(ep["title"])}">'
        f'<img src="{esc(ep["thumbnail"])}" alt="{esc(ep["title"])}" loading="eager" />'
        f'<button class="lite-play" type="button" aria-label="Play {esc(ep["title"])}"></button></div>'
    )


def chapters_list(ep):
    if not ep.get("chapters"):
        return ""
    items = "".join(
        f'<li><button type="button" class="chapter" data-t="{c["t"]}"><span class="ch-time">{esc(c["time"])}</span><span class="ch-label">{esc(c["label"])}</span></button></li>'
        for c in ep["chapters"]
    )
    return f'<ol class="chapters">{items}</ol>'


def tag_chips(ep):
    return "".join(f'<a class="tag-chip" href="/watch/?topic={urllib.parse.quote(t)}#library">{esc(t)}</a>' for t in ep.get("tags", []))


def linkify(text):
    out = esc(text)
    out = re.sub(r"(https?://[^\s<]+)", lambda m: f'<a href="{m.group(1)}" target="_blank" rel="noopener nofollow">{m.group(1)}</a>', out)
    return out.replace("\n", "<br>")


def share_buttons(ep):
    vid = ep["id"]
    return (
        f'<div class="ep-actions"><button type="button" class="btn btn-outline share-btn" data-url="{SITE}/watch/{vid}/">Share</button>'
        f'<a class="btn btn-orange" href="https://www.youtube.com/watch?v={vid}" target="_blank" rel="noopener">Watch on YouTube &#8599;</a></div>'
    )


def shorts_strip():
    links = "".join(
        f'<a href="{url}" target="_blank" rel="noopener">{ICONS[key]}{label}</a>'
        for key, label, url in (
            ("tiktok", "TikTok", "https://www.tiktok.com/@chesus_02"),
            ("instagram", "Instagram", "https://www.instagram.com/chesus02/"),
            ("youtube", "YouTube Shorts", "https://www.youtube.com/@RealityCheckWeb3/shorts"),
        )
    )
    return (
        '<div class="ep-shorts"><div class="ep-shorts-text"><strong>Catch the daily shorts</strong>'
        '<span>New Reality Check shorts every morning and evening.</span></div>'
        f'<div class="ep-shorts-links">{links}</div></div>'
    )


# ───────────────────────── episode pages ─────────────────────────
def episode_page(ep, all_eps):
    vid = ep["id"]
    url = f"{SITE}/watch/{vid}/"
    desc_full = ep.get("description_full") or ep.get("description", "")
    short_desc = summary(desc_full, 155) or f"Reality Check episode: {ep['title']}"
    page_title = ep["title"] if "reality check" in ep["title"].lower() else f"{ep['title']} | Reality Check"
    related = [o for o in all_eps if o["id"] != vid and set(o.get("tags", [])) & set(ep.get("tags", []))][:3]
    if len(related) < 3:
        related += [o for o in all_eps if o["id"] != vid and o not in related][: 3 - len(related)]
    ld = {
        "@context": "https://schema.org",
        "@type": "VideoObject",
        "name": ep["title"],
        "description": short_desc,
        "thumbnailUrl": [ep["thumbnail"]],
        "uploadDate": ep.get("published"),
        "duration": iso_duration(ep.get("duration_seconds", 0)),
        "embedUrl": f"https://www.youtube.com/embed/{vid}",
        "contentUrl": f"https://www.youtube.com/watch?v={vid}",
        "url": url,
        "publisher": {"@type": "Organization", "name": "Reality Check", "url": SITE + "/",
                      "logo": {"@type": "ImageObject", "url": SITE + "/assets/RC%20Favicon%20Logo.png"}},
    }
    if ep.get("live_stream"):
        ld["publication"] = {"@type": "BroadcastEvent", "isLiveBroadcast": True, "startDate": ep.get("published")}
    meta_line = f'{nice_date(ep.get("published", ""))} &middot; {esc(ep.get("duration", ""))}'
    if ep.get("live_stream"):
        meta_line += ' &middot; <span class="ep-live-tag">Live stream</span>'
    chapters = chapters_list(ep)
    chapters_block = f'<aside class="ep-chapters"><h2>Chapters</h2>{chapters}</aside>' if chapters else ""
    title_t = esc(ep["title"])
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc(page_title)}</title>
  <meta name="description" content="{esc(short_desc)}" />
  <link rel="canonical" href="{url}" />
  <meta property="og:type" content="video.other" />
  <meta property="og:site_name" content="Reality Check" />
  <meta property="og:url" content="{url}" />
  <meta property="og:title" content="{title_t}" />
  <meta property="og:description" content="{esc(short_desc)}" />
  <meta property="og:image" content="{esc(ep['thumbnail'])}" />
  <meta property="og:video" content="https://www.youtube.com/embed/{vid}" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:site" content="@RealityCheck_RR" />
  <meta name="twitter:title" content="{title_t}" />
  <meta name="twitter:description" content="{esc(short_desc)}" />
  <meta name="twitter:image" content="{esc(ep['thumbnail'])}" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@300;400;500;600;700&family=Space+Mono:wght@400;700&display=swap" rel="stylesheet" />
  <link rel="stylesheet" href="/css/style.css" />
  <link rel="stylesheet" href="/css/watch.css" />
  <link rel="icon" href="/assets/RC Favicon Logo.png" type="image/png" />
  <link rel="apple-touch-icon" href="/assets/RC Favicon Logo.png" />
  <script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
</head>
<body class="ep-page">
{NAV}
<main>
  <section class="section ep-top">
    <div class="section-inner">
      <a class="ep-back" href="/watch/">&#8592; All episodes</a>
      {lite_player(ep, "lite-yt ep-player")}
      <div class="ep-head">
        <div class="tag-row">{tag_chips(ep)}</div>
        <h1 class="ep-title">{title_t}</h1>
        <div class="ep-meta-line">{meta_line}</div>
        {share_buttons(ep)}{audio_block(AUDIO.get(vid))}
        {shorts_strip()}
      </div>
      <div class="ep-cols{' has-chapters' if chapters else ''}">
        <div class="ep-desc"><h2>About this episode</h2><div class="ep-desc-text">{linkify(desc_full) or 'Reality Check, the daily Web3 show.'}</div></div>
        {chapters_block}
      </div>
    </div>
  </section>
  <section class="section ep-related">
    <div class="section-inner">
      <p class="section-label">Keep watching</p>
      <h2>More episodes <span class="orange">like this.</span></h2>
      <div class="ep-grid">{''.join(ep_card(o) for o in related)}</div>
      <div class="center-row"><a class="btn btn-outline" href="/watch/#library">See all episodes</a></div>
    </div>
  </section>
  {NEWSLETTER}
</main>
{footer()}
<script src="/js/main.js"></script>
<script src="/js/watch.js"></script>
</body>
</html>
"""


# ───────────────────────── marker filling ─────────────────────────
def fill(text, name, content):
    pat = re.compile(rf"(<!-- BUILD:{name} -->)(.*?)(<!-- /BUILD:{name} -->)", re.S)
    if not pat.search(text):
        raise RuntimeError(f"marker BUILD:{name} missing")
    return pat.sub(lambda m: m.group(1) + content + m.group(3), text)


def short_card(s):
    return (
        f'<a class="short-card" href="https://www.youtube.com/shorts/{s["id"]}" target="_blank" rel="noopener">'
        f'<img src="https://i.ytimg.com/vi/{s["id"]}/hqdefault.jpg" alt="{esc(s["title"])}" loading="lazy" />'
        f'<span class="short-title">{esc(s["title"])}</span></a>'
    )


def interview_card(iv, archive_ids):
    vid = iv["id"]
    if vid in archive_ids:
        href, extra = f"/watch/{vid}/", ""
    else:
        href, extra = f"https://www.youtube.com/watch?v={vid}", ' target="_blank" rel="noopener"'
    return (
        f'<a class="ep-card" href="{href}"{extra}><div class="ep-thumb"><img src="{card_thumb(vid)}" alt="{esc(iv["title"])}" loading="lazy" width="320" height="180" />'
        f'<span class="ep-play" aria-hidden="true"></span></div><div class="ep-card-body"><h3 class="ep-card-title">{esc(iv["title"])}</h3>'
        f'<div class="ep-meta">Founder Series</div></div></a>'
    )


def render_watch(episodes, shorts, interviews, archive_ids):
    path = ROOT / "watch" / "index.html"
    text = path.read_text(encoding="utf-8")
    if "<!-- BUILD:featured -->" not in text:
        print("watch/index.html has no BUILD markers yet; skipping")
        return False
    latest = episodes[0]
    latest_desc = esc(summary(latest.get("description", "")))
    featured = (
        f'<div class="featured-grid"><div class="featured-main">{lite_player(latest, "lite-yt featured-player")}</div>'
        f'<div class="featured-info"><div class="featured-label">&#9654; Latest episode</div>'
        f'<h2 class="featured-title"><a href="/watch/{latest["id"]}/">{esc(latest["title"])}</a></h2>'
        f'<div class="ep-meta-line">{nice_date(latest.get("published", ""))} &middot; {esc(latest.get("duration", ""))}</div>'
        f'<p class="featured-desc">{latest_desc}</p>'
        f'{chapters_list(latest)}{share_buttons(latest)}{shorts_strip()}</div></div>'
        f'{audio_block(AUDIO.get(latest["id"])).replace('class="ep-audio"', 'class="ep-audio featured-audio"', 1)}'
    )
    data = [{
        "id": e["id"], "title": e["title"], "published": e.get("published", ""), "date": nice_date(e.get("published", "")),
        "secs": e.get("duration_seconds", 0), "dur": e.get("duration", ""), "desc": e.get("description", ""),
        "tags": e.get("tags", []), "live": e.get("live_stream", False), "audio": e["id"] in AUDIO,
    } for e in episodes]
    counts = {name: sum(1 for e in episodes if name in e.get("tags", [])) for name, _ in TOPICS}
    chips = '<button type="button" class="chip active" data-topic="">All</button>' + (
        f'<button type="button" class="chip chip-audio" data-topic="__audio">Audio episodes ({sum(1 for e in episodes if e["id"] in AUDIO)})</button>'
        if any(e["id"] in AUDIO for e in episodes) else "") + "".join(
        f'<button type="button" class="chip" data-topic="{esc(name)}">{esc(name)}</button>' for name, _ in TOPICS if counts[name]
    )
    text = fill(text, "featured", featured)
    text = fill(text, "chips", chips)
    text = fill(text, "library", "".join(ep_card(e) for e in episodes[:12]))
    data_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    text = fill(text, "library-data", '<script type="application/json" id="episodes-data">' + data_json + "</script>")
    text = fill(text, "interviews", "".join(interview_card(i, archive_ids) for i in interviews[:9]))
    text = fill(text, "shorts", "".join(short_card(s) for s in shorts) or '<p class="muted-note">New Shorts land here soon.</p>')
    text = fill(text, "count", str(len(episodes)))
    text = fill(text, "listen", listen_section(audio_archive()))
    return write_if_changed(path, text)


def render_home(episodes):
    path = ROOT / "index.html"
    text = path.read_text(encoding="utf-8")
    if len(episodes) < 3 or "<!-- BUILD:home-latest -->" not in text:
        return False  # keep the last good list already in the page
    text = fill(text, "home-latest", "".join(ep_card(e) for e in episodes[:3]))
    text = fill(text, "home-podcast", listen_section(audio_archive(), rows=3))
    text = fill(text, "hero-listen", hero_listen_links())
    return write_if_changed(path, text)


STATIC_PAGES = ["", "watch/", "sponsors/", "partners/", "newsletter/", "chesus/", "kennypowerz/", "anidiot/"]


def render_sitemap(archive):
    today = dt.date.today().isoformat()
    rows = [f"  <url><loc>{SITE}/{p}</loc><lastmod>{today}</lastmod></url>" for p in STATIC_PAGES]
    eps = sorted(archive.values(), key=lambda e: e.get("published", ""), reverse=True)
    for e in eps:
        lastmod = (e.get("published") or today)[:10]
        vdesc = esc(summary(e.get("description", ""), 2000) or e["title"])
        rows.append(
            f"  <url><loc>{SITE}/watch/{e['id']}/</loc><lastmod>{lastmod}</lastmod>"
            f"<video:video><video:thumbnail_loc>{esc(e['thumbnail'])}</video:thumbnail_loc>"
            f"<video:title>{esc(e['title'])}</video:title>"
            f"<video:description>{vdesc}</video:description>"
            f"<video:player_loc>https://www.youtube.com/embed/{e['id']}</video:player_loc>"
            f"<video:duration>{int(e.get('duration_seconds', 0))}</video:duration></video:video></url>"
        )
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:video="http://www.google.com/schemas/sitemap-video/1.1">\n'
           + "\n".join(rows) + "\n</urlset>\n")
    # lastmod for static pages changes daily; only write when episodes changed or file missing
    path = ROOT / "sitemap.xml"
    write_if_changed(ROOT / "robots.txt", f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n")
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    static_lastmod = re.compile(r"(<loc>[^<]*</loc>)<lastmod>[^<]*</lastmod>(</url>)")
    if old and static_lastmod.sub(r"\1\2", old) == static_lastmod.sub(r"\1\2", xml):
        return False  # only the daily date on static pages changed; skip the commit noise
    path.write_text(xml, encoding="utf-8")
    return True


# ───────────────────────── podcast (RSS) ─────────────────────────
# Show links and the feed address live in data/podcast-config.json.
# Approved audio = items in the public RSS feed whose enclosure file name (minus .mp3)
# is exactly a YouTube video id we already have a page for. Nothing else is matched.
PODCAST_CONFIG = DATA / "podcast-config.json"
PODCAST_DATA = DATA / "podcast.json"
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
NS = {
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "podcast": "https://podcastindex.org/namespace/1.0",
}
MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_CHAPTER_BYTES = 512 * 1024


def podcast_config():
    return read_json(PODCAST_CONFIG, {})


def origin_of(url):
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        return ""
    port = f":{u.port}" if u.port and u.port != 443 else ""
    return f"https://{u.hostname.lower()}{port}"


def approved(url, cfg):
    o = origin_of(url or "")
    return bool(o) and o in {origin_of(x) for x in cfg.get("approved_origins", [])}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on an approved HTTPS origin."""
    cfg = {}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not approved(newurl, self.cfg):
            raise urllib.error.HTTPError(newurl, code, "redirect to an unapproved origin", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe_get(url, cfg, limit):
    if not approved(url, cfg):
        raise ValueError(f"not an approved HTTPS origin: {url}")
    handler = _NoRedirect()
    handler.cfg = cfg
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers={"User-Agent": "rcweb3-site-builder/1.0"})
    with opener.open(req, timeout=30) as r:
        body = r.read(limit + 1)
    if len(body) > limit:
        raise ValueError("response too large")
    return body


def parse_xml_safely(raw):
    """Feeds never need a DOCTYPE; refusing one blocks external and expanding entities."""
    head = raw[:4096].lower()
    if b"<!doctype" in raw.lower() or b"<!entity" in raw.lower():
        raise ValueError("feed contains a DOCTYPE or ENTITY declaration")
    if b"<rss" not in head and b"<rss" not in raw[:65536].lower():
        raise ValueError("not an RSS document")
    import xml.etree.ElementTree as ET
    return ET.fromstring(raw)


def clean_text(s, limit=300):
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", (s or "")).strip()
    return re.sub(r"\s+", " ", s)[:limit]


def duration_secs(text):
    t = (text or "").strip()
    if re.fullmatch(r"\d+", t):
        return int(t)
    if re.fullmatch(r"\d{1,3}(:\d{1,2}){1,2}", t):
        n = 0
        for part in t.split(":"):
            n = n * 60 + int(part)
        return n
    return 0


def explicit_flag(text, default=None):
    t = (text or "").strip().lower()
    if t in ("true", "yes", "explicit"):
        return True
    if t in ("false", "no", "clean"):
        return False
    return default


def rfc822_to_iso(text):
    import email.utils
    try:
        d = email.utils.parsedate_to_datetime((text or "").strip())
    except (TypeError, ValueError):
        return ""
    if d is None:
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_chapters(url, cfg, raw_override=None):
    raw = raw_override if raw_override is not None else safe_get(url, cfg, MAX_CHAPTER_BYTES)
    doc = json.loads(raw.decode("utf-8"))
    out = []
    for c in doc.get("chapters", []) if isinstance(doc, dict) else []:
        if not isinstance(c, dict) or c.get("toc") is False:
            continue
        t = c.get("startTime")
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t < 0:
            continue
        title = clean_text(c.get("title"), 140)
        if title:
            out.append({"t": round(float(t), 2), "label": title})
    out.sort(key=lambda c: c["t"])
    return out


def parse_feed(raw, cfg, archive_ids, previous):
    root = parse_xml_safely(raw)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS has no channel")
    want_guid = (cfg.get("podcast_guid") or "").strip()
    got_guid = (channel.findtext("podcast:guid", default="", namespaces=NS) or "").strip()
    if want_guid and got_guid and got_guid != want_guid:
        raise ValueError(f"feed podcast:guid {got_guid} does not match the configured show")
    show_explicit = explicit_flag(channel.findtext("itunes:explicit", default="", namespaces=NS))
    prev_eps = previous.get("episodes", {})
    history = dict(previous.get("guid_history", {}))
    episodes, skipped = {}, []
    for item in channel.findall("item"):
        guid = clean_text(item.findtext("guid"), 200)
        enc = item.find("enclosure")
        if not guid or enc is None:
            skipped.append("item without guid or enclosure")
            continue
        url = (enc.get("url") or "").strip()
        if not approved(url, cfg):
            skipped.append(f"{guid}: enclosure not on an approved HTTPS origin")
            continue
        name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
        if not name.endswith(".mp3"):
            skipped.append(f"{guid}: enclosure is not an .mp3 file")
            continue
        vid = name[:-4]
        if not VIDEO_ID_RE.fullmatch(vid) or vid not in archive_ids:
            skipped.append(f"{guid}: no episode page for id {vid!r} (video only pages stay as they are)")
            continue
        if history.get(guid) and history[guid] != vid:
            skipped.append(f"{guid}: GUID was already mapped to {history[guid]}; refusing to remap to {vid}")
            continue
        owner = next((g for g, v in history.items() if v == vid and g != guid), None)
        if owner:
            skipped.append(f"{guid}: {vid} already has audio from GUID {owner}; not adding a second copy")
            continue
        try:
            length = int(enc.get("length") or 0)
        except ValueError:
            length = 0
        rec = {
            "guid": guid,
            "video_id": vid,
            "title": clean_text(item.findtext("title"), 200),
            "audio_url": url,
            "type": "audio/mpeg",
            "length": max(length, 0),
            "published": rfc822_to_iso(item.findtext("pubDate")),
            "duration_seconds": duration_secs(item.findtext("itunes:duration", default="", namespaces=NS)),
            "explicit": explicit_flag(item.findtext("itunes:explicit", default="", namespaces=NS), show_explicit),
            "chapters_url": "",
            "chapters": [],
        }
        ch = item.find("podcast:chapters", NS)
        ch_url = (ch.get("url") or "").strip() if ch is not None else ""
        if ch_url and approved(ch_url, cfg):
            rec["chapters_url"] = ch_url
            try:
                rec["chapters"] = fetch_chapters(ch_url, cfg)
            except Exception as exc:
                old = prev_eps.get(guid, {})
                if old.get("chapters_url") == ch_url:
                    rec["chapters"] = old.get("chapters", [])
                print(f"::warning::chapters for {guid} not refreshed: {exc}")
        history[guid] = vid
        episodes[guid] = rec
    if not episodes and prev_eps:
        raise ValueError("feed parsed but no approved episodes matched; keeping the last verified list")
    return episodes, history, skipped


def refresh_podcast(archive_ids):
    """Pull the RSS feed; on any failure keep the last verified listings."""
    cfg = podcast_config()
    if not cfg.get("feed_url"):
        return
    previous = read_json(PODCAST_DATA, {"episodes": {}, "guid_history": {}})
    fixture = os.environ.get("PODCAST_FEED_FILE")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        raw = pathlib.Path(fixture).read_bytes() if fixture else safe_get(cfg["feed_url"], cfg, MAX_FEED_BYTES)
        episodes, history, skipped = parse_feed(raw, cfg, archive_ids, previous)
    except Exception as exc:
        print(f"::warning::podcast feed refresh failed, keeping last verified listings: {exc}")
        return
    for s in skipped:
        print(f"podcast: skipped {s}")
    doc = {
        "source": "fixture" if fixture else cfg["feed_url"],
        "episodes": dict(sorted(episodes.items())),
        "guid_history": dict(sorted(history.items())),
    }
    old_cmp = {k: v for k, v in previous.items() if k not in ("updated", "verified_at")}
    if old_cmp != doc:
        doc["verified_at"] = now
        write_json(PODCAST_DATA, doc)
    print(f"podcast: {len(episodes)} approved episode(s) with audio")


def podcast_by_video():
    doc = read_json(PODCAST_DATA, {"episodes": {}})
    return {e["video_id"]: e for e in doc.get("episodes", {}).values()}


LINK_HOSTS = {"spotify": "open.spotify.com", "apple": "podcasts.apple.com"}
LISTEN_ICONS = {
    "spotify": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 1.5a10.5 10.5 0 1 0 0 21 10.5 10.5 0 0 0 0-21zm4.8 15.1a.65.65 0 0 1-.9.2c-2.5-1.5-5.6-1.9-9.3-1a.65.65 0 1 1-.3-1.3c4-.9 7.5-.5 10.3 1.2.3.2.4.6.2.9zm1.3-2.9a.8.8 0 0 1-1.1.3c-2.8-1.8-7.2-2.3-10.6-1.2a.8.8 0 1 1-.5-1.6c3.9-1.2 8.7-.6 11.9 1.4.4.2.5.7.3 1.1zm.1-3c-3.4-2-8.9-2.2-12.1-1.2a1 1 0 1 1-.6-1.9c3.7-1.1 9.8-.9 13.7 1.4a1 1 0 0 1-1 1.7z"/></svg>',
    "apple": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2a7 7 0 0 0-2.6 13.5l.2-1.4A5.6 5.6 0 1 1 14.4 14l.2 1.4A7 7 0 0 0 12 2zm0 3.2a3.8 3.8 0 0 0-1.9 7.1l.2-1.5a2.4 2.4 0 1 1 3.4 0l.2 1.5A3.8 3.8 0 0 0 12 5.2zm0 4.6a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 0 0 0-3.2zm0 4c-1 0-1.7.6-1.6 1.6l.5 5.2c.1.6.5 1.1 1.1 1.1s1-.5 1.1-1.1l.5-5.2c.1-1-.6-1.6-1.6-1.6z"/></svg>',
    "rss": '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M5 3a16 16 0 0 1 16 16h-3A13 13 0 0 0 5 6zm0 6a10 10 0 0 1 10 10h-3a7 7 0 0 0-7-7zm2 7a2 2 0 1 1 0 4 2 2 0 0 1 0-4z"/></svg>',
}


def link_url(key, guid=None):
    """Episode link when configured and valid, else the show link. Empty if the platform is switched off."""
    cfg = podcast_config()
    link = (cfg.get("links") or {}).get(key) or {}
    if not link.get("enabled"):
        return ""
    if guid and key in LINK_HOSTS:
        ep = ((cfg.get("episode_links") or {}).get(guid) or {}).get(key, "")
        u = urllib.parse.urlsplit(ep) if ep else None
        if u and u.scheme == "https" and u.hostname == LINK_HOSTS[key]:
            return ep
    url = link.get("url", "")
    return url if url.startswith("https://") else ""


def show_links_html(cls="listen-links", guid=None, prefix=""):
    cfg = podcast_config()
    links = []
    for key in ("apple", "spotify", "rss"):
        url = link_url(key, guid)
        if not url:
            continue
        label = (cfg.get("links") or {}).get(key, {}).get("label", key)
        text = f"{prefix}{label}" if key != "rss" else ("RSS feed" if prefix else label)
        links.append(f'<a class="listen-link listen-{key}" href="{esc(url)}" target="_blank" rel="noopener">{LISTEN_ICONS[key]}{esc(text)}</a>')
    if link_url("rss"):
        links.append(f'<button type="button" class="listen-link listen-copy share-btn" data-url="{esc(link_url("rss"))}" data-toast="RSS link copied">Copy RSS link</button>')
    return f'<div class="{cls}">{"".join(links)}</div>' if links else ""


def player_cover():
    src = podcast_config().get("cover_small") or podcast_config().get("cover")
    if not src:
        return '<span class="ep-audio-icon" aria-hidden="true"></span>'
    return f'<img class="ep-audio-cover" src="{esc(src)}" alt="" width="64" height="64" loading="lazy" decoding="async" />'


def audio_eps(all_eps):
    """Archive episodes that have approved audio, newest first."""
    return [e for e in all_eps if e["id"] in AUDIO]


def audio_row(ep):
    pod = AUDIO[ep["id"]]
    meta = []
    if pod.get("duration_seconds"):
        meta.append(esc(dur_text(pod["duration_seconds"])))
    if pod.get("published"):
        meta.append(nice_date(pod["published"]))
    if pod.get("explicit") is True:
        meta.append('<span class="audio-flag">Explicit</span>')
    return (
        f'<article class="audio-row"><a class="audio-row-thumb" href="/watch/{ep["id"]}/"><img src="{card_thumb(ep["id"])}" alt="" loading="lazy" width="320" height="180" />'
        f'<span class="ep-play" aria-hidden="true"></span></a>'
        f'<div class="audio-row-body"><h3><a href="/watch/{ep["id"]}/">{esc(ep["title"])}</a></h3>'
        f'<div class="ep-audio-meta">{" &middot; ".join(meta)}</div></div>'
        f'<audio class="ep-audio-player" controls preload="none" src="{esc(pod["audio_url"])}" aria-label="Listen: {esc(ep["title"])}"></audio>'
        f'<div class="audio-row-links"><a href="/watch/{ep["id"]}/">Watch the video</a>'
        + "".join(f'<a href="{esc(link_url(k, pod["guid"]))}" target="_blank" rel="noopener">{lbl}</a>'
                  for k, lbl in (("apple", "Apple Podcasts"), ("spotify", "Spotify")) if link_url(k, pod["guid"]))
        + '</div></article>'
    )


def listen_section(all_eps, heading_tag="h2", rows=6, portrait=False):
    cfg = podcast_config()
    links = show_links_html()
    if not links:
        return ""
    cover = cfg.get("cover", "")
    eps = audio_eps(all_eps)
    count = (f'<span class="listen-count">{len(eps)} episode{"s" if len(eps) != 1 else ""} ready to play right here, no account needed</span>'
             if eps else "")
    rows_html = "".join(audio_row(e) for e in eps[:rows])
    more = (f'<div class="center-row"><a class="btn btn-outline" href="/watch/?topic=__audio#library">All {len(eps)} audio episodes</a></div>'
            if len(eps) > rows else "")
    alt = "Reality Check with Chesus podcast cover"
    tall = cfg.get("portrait", "") if portrait else ""
    if tall and cover:
        art = (f'<div class="listen-art is-portrait">'
               f'<img class="listen-cover listen-portrait" src="{esc(tall)}" alt="{alt}" width="840" height="1120" loading="lazy" decoding="async" />'
               f'<img class="listen-cover listen-square" src="{esc(cover)}" alt="{alt}" width="960" height="960" loading="lazy" decoding="async" /></div>')
    elif cover:
        art = f'<div class="listen-art"><img class="listen-cover" src="{esc(cover)}" alt="{alt}" width="960" height="960" loading="lazy" decoding="async" /></div>'
    else:
        art = ""
    return (
        f'<div class="listen-band{" has-portrait" if tall else ""}">'
        + art
        + '<div class="listen-band-text"><p class="section-label">Podcast</p>'
        f'<{heading_tag}>Listen to <span class="orange">Reality Check.</span></{heading_tag}>'
        f'<p>{esc(cfg.get("bio", ""))}</p>{count}{links}</div></div>'
        + (f'<div class="audio-rows">{rows_html}</div>{more}' if rows_html else "")
    )


def audio_block(pod, heading="Listen to this episode"):
    if not pod:
        return ""
    meta = []
    if pod.get("duration_seconds"):
        meta.append(esc(dur_text(pod["duration_seconds"])))
    if pod.get("published"):
        meta.append(f'Released {nice_date(pod["published"])}')
    if pod.get("explicit") is True:
        meta.append('<span class="audio-flag" title="Explicit">Explicit</span>')
    elif pod.get("explicit") is False:
        meta.append('<span class="audio-flag clean">Clean</span>')
    chapters = ""
    if pod.get("chapters"):
        items = "".join(
            f'<li><button type="button" class="audio-chapter" data-at="{c["t"]:g}" aria-label="Jump to {esc(dur_clock(c["t"]))}, {esc(c["label"])}">'
            f'<span class="ch-time">{esc(dur_clock(c["t"]))}</span><span class="ch-label">{esc(c["label"])}</span></button></li>'
            for c in pod["chapters"]
        )
        chapters = f'<details class="audio-chapters" open><summary>Chapters</summary><ol>{items}</ol></details>'
    return (
        f'<div class="ep-audio" id="listen" data-guid="{esc(pod["guid"])}">'
        f'<div class="ep-audio-head">{player_cover()}<div><strong>{esc(heading)}</strong>'
        f'<div class="ep-audio-meta">{" &middot; ".join(meta)}</div></div></div>'
        f'<audio class="ep-audio-player" controls preload="none" src="{esc(pod["audio_url"])}" aria-label="Audio: {esc(pod.get("title") or "Reality Check episode")}">'
        f'<a href="{esc(pod["audio_url"])}">Download the audio</a></audio>'
        f'{chapters}{show_links_html("listen-links small", guid=pod["guid"], prefix="Listen on ")}</div>'
    )


ARCHIVE_SORTED = []  # all archive episodes newest first, filled in render()


def audio_archive():
    return ARCHIVE_SORTED


def hero_listen_links():
    out = ""
    for key, label in (("apple", "Apple Podcasts"), ("spotify", "Spotify")):
        url = link_url(key)
        if url:
            out += f'<a href="{esc(url)}" target="_blank" rel="noopener">{LISTEN_ICONS[key]}{label}</a>'
    return out


def dur_clock(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ─────────────── ended partnerships: promo lines kept off the site ───────────────
# Recurring sponsor boilerplate from YouTube descriptions. Episode titles, chapters and
# episode specific sentences stay as they were recorded.
ENDED_PARTNERS = ("The CardWall", "CardWall")
PROMO_LINE_RE = re.compile(r"^\s*(plus our daily cardwall segment\b.*|shop graded cards on the cardwall\b.*|every show includes .*card ?wall.*)$", re.I)
PROMO_CLAUSE_RE = re.compile(r",?\s*with a daily card ?wall segment[^.]*", re.I)


def strip_ended_partners(text):
    if not text:
        return text
    out = []
    for line in text.splitlines():
        if PROMO_LINE_RE.match(line):
            continue
        m = re.match(r"^(\s*today'?s partners?:\s*)(.*)$", line, re.I)
        if m:
            names = [n.strip() for n in re.split(r",|&|\band\b", m.group(2)) if n.strip()]
            names = [n for n in names if n not in ENDED_PARTNERS]
            if not names:
                continue
            line = m.group(1) + ", ".join(names)
        line = PROMO_CLAUSE_RE.sub("", line)
        line = re.sub(r"\s*#thecardwall\b", "", line, flags=re.I)
        out.append(line)
    cleaned = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def clean_episode(e):
    for k in ("description", "description_full"):
        if e.get(k):
            e[k] = strip_ended_partners(e[k])
    return e


# Episodes kept off the site entirely (by video id, or any title containing a blocked word)
HIDDEN_IDS = {
    "YVkwbhbbD9o",  # Imperial (partnership ended)
    # The CardWall claw machine streams (partnership ended Dec 2026)
    "3aOhLIUoRvY", "VF2Ai8o_DhE", "XPfwiyzQCKk", "ipg0D19JHqw", "7GshAf-CoL8", "xjGR0QigS5E", "h4-Brua-UxE",
}
HIDDEN_WORDS = ("imperial",)


def is_hidden(e):
    return e.get("id") in HIDDEN_IDS or any(w in (e.get("title") or "").lower() for w in HIDDEN_WORDS)


def purge_hidden():
    """Drop hidden episodes from the saved data and delete their pages."""
    arc_doc = read_json(DATA / "episode-archive.json", {"episodes": {}})
    gone = [i for i, e in arc_doc["episodes"].items() if is_hidden(e)]
    if gone:
        for i in gone:
            del arc_doc["episodes"][i]
        write_json(DATA / "episode-archive.json", arc_doc)
    for name in ("episodes.json", "latest-videos.json"):
        doc = read_json(DATA / name, None)
        if isinstance(doc, dict) and isinstance(doc.get("episodes"), list):
            keep = [e for e in doc["episodes"] if not is_hidden(e)]
            if len(keep) != len(doc["episodes"]):
                doc["episodes"] = keep
                write_json(DATA / name, doc)
    for i in set(gone) | HIDDEN_IDS:
        page = ROOT / "watch" / i / "index.html"
        if page.exists():
            page.unlink()
            try:
                page.parent.rmdir()
            except OSError:
                pass


def render():
    purge_hidden()
    archive = read_json(DATA / "episode-archive.json", {"episodes": {}})["episodes"]
    for e in archive.values():
        clean_episode(e)
    refresh_podcast(set(archive))
    AUDIO.clear()
    AUDIO.update({v: e for v, e in podcast_by_video().items() if v in archive})
    episodes = [clean_episode(e) for e in read_json(DATA / "episodes.json", {"episodes": []})["episodes"]]
    shorts = read_json(DATA / "shorts.json", {"shorts": []})["shorts"]
    interviews = read_json(DATA / "interviews.json", {"interviews": []})["interviews"]
    if not episodes:
        print("No episode data yet; nothing to render")
        return
    all_eps = sorted(archive.values(), key=lambda e: e.get("published", ""), reverse=True)
    ARCHIVE_SORTED[:] = all_eps
    pages = 0
    for ep in all_eps:
        if write_if_changed(ROOT / "watch" / ep["id"] / "index.html", episode_page(ep, all_eps)):
            pages += 1
    render_watch(episodes, shorts, interviews, set(archive))
    render_home(episodes)
    render_sitemap(archive)
    print(f"Rendered {len(all_eps)} episode pages ({pages} changed), watch page, home page, sitemap")


def main():
    if os.environ.get("YOUTUBE_API_KEY") and "--no-fetch" not in sys.argv:
        try:
            fetch()
        except Exception as exc:  # keep last good data, still render
            print(f"::warning::YouTube fetch failed, keeping last good data: {exc}")
    render()


if __name__ == "__main__":
    main()
