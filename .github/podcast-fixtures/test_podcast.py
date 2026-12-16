"""Podcast import tests. Run from the repo root:  python3 .github/podcast-fixtures/test_podcast.py
Works on a throwaway copy of the repo, so nothing in the working tree changes."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parents[2]
FIX = REPO / ".github" / "podcast-fixtures"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def copy_repo():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="rc-podcast-"))
    shutil.copytree(REPO, tmp / "site", ignore=shutil.ignore_patterns(".git", "__pycache__"))
    return tmp / "site"


def build(site, feed=None, extra_env=None):
    env = dict(os.environ)
    env.pop("YOUTUBE_API_KEY", None)
    env.pop("PODCAST_FEED_FILE", None)
    if feed:
        env["PODCAST_FEED_FILE"] = str(feed)
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, str(site / ".github/scripts/build_site.py")], cwd=site, env=env,
                       capture_output=True, text=True, timeout=300)
    return r.stdout + r.stderr


def snapshot(site):
    out = {}
    for p in ["data/podcast.json", "index.html", "watch/index.html", "watch/6Z-ZmmsmE3M/index.html",
              "watch/wxCVc4orEyY/index.html", "watch/7mr5FJ33MYU/index.html"]:
        f = site / p
        out[p] = f.read_text(encoding="utf-8") if f.exists() else None
    return out


def load_module(site):
    sys.path.insert(0, str(site / ".github/scripts"))
    import importlib
    import build_site
    importlib.reload(build_site)
    return build_site


pilot = FIX / "live-feed-2026-12-16.xml"
site = copy_repo()

# 1. Pilot import maps both episodes by enclosure file name and GUID
log = build(site, pilot)
doc = json.loads((site / "data/podcast.json").read_text())
by_vid = {e["video_id"]: g for g, e in doc["episodes"].items()}
check("pilot feed imports both episodes", by_vid == {
    "6Z-ZmmsmE3M": "urn:uuid:36a699fd-394a-50fd-8609-346a3203a2d4",
    "wxCVc4orEyY": "urn:uuid:4fc574da-6b97-517c-a69d-5280e2aed09d"}, str(by_vid))
p1 = (site / "watch/6Z-ZmmsmE3M/index.html").read_text()
check("player is native, no autoplay, preload none",
      '<audio class="ep-audio-player" controls preload="none"' in p1 and "autoplay" not in p1.split('<audio', 1)[1].split('>', 1)[0])
check("duration, original date and explicit flag shown", "1h 38m" in p1 and "Released Nov 3, 2026" in p1 and ">Explicit<" in p1)
check("Watch on YouTube kept", "Watch on YouTube" in p1)
check("episode Spotify and Apple links used on the page",
      "https://open.spotify.com/episode/2IHtFoNB8GYL7M4Tn5crOr" in p1 and "id6848152798?i=1000807845923" in p1)
check("episode description still on the page", "About this episode" in p1)
check("no chesus01 left in built pages", all("chesus01" not in (site / f).read_text() for f in
      ["index.html", "watch/index.html", "watch/6Z-ZmmsmE3M/index.html", "watch/wxCVc4orEyY/index.html", "data/podcast.json"]))
check("owner verification email never published",
      all("owner-verification@example.invalid" not in (site / f).read_text() for f in
          ["data/podcast.json", "index.html", "watch/index.html", "watch/6Z-ZmmsmE3M/index.html"]))
check("no feed XML sent to the browser", "<rss" not in p1 and "<enclosure" not in p1)
vo = (site / "watch/7mr5FJ33MYU/index.html").read_text()
check("video only page has no player", "<audio" not in vo and "Watch on YouTube" in vo)
check("no invented chapters (feed has none)", "audio-chapter" not in p1)

# 2. Repeat import changes nothing
before = snapshot(site)
build(site, pilot)
check("repeat import is a no-op", snapshot(site) == before)

# 3. Failed refresh keeps the last verified listings
broken = site.parent / "broken.xml"
broken.write_text("<!DOCTYPE html><html><body>404 Not found</body></html>")
log = build(site, broken)
check("404 page feed is rejected, listings kept", snapshot(site) == before and "keeping last verified" in log)
log = build(site)  # real network fetch; in a sandbox or during an outage this fails
check("live fetch failure keeps listings", snapshot(site) == before, log.strip().splitlines()[0][:120] if log.strip() else "")
empty = site.parent / "empty.xml"
empty.write_text('<?xml version="1.0"?><rss version="2.0"><channel><title>x</title></channel></rss>')
build(site, empty)
check("feed with zero approved items does not wipe listings", snapshot(site) == before)

# 3b. A new release appears with no page edits, and an item pulled from the feed loses its player
newfeed = site.parent / "new-release.xml"
newfeed.write_text(pilot.read_text().replace("  </channel>",
    '    <item><title>Kash live</title><guid isPermaLink="false">urn:uuid:test-new-release</guid>'
    '<pubDate>Tue, 15 Dec 2026 16:00:00 +0000</pubDate>'
    '<enclosure url="https://reality-check-with-chesus.chesus02.chatgpt.site/media/7mr5FJ33MYU.mp3" length="1" type="audio/mpeg"/>'
    '<itunes:duration>01:53:10</itunes:duration></item>\n  </channel>'))
build(site, newfeed)
np_ = (site / "watch/7mr5FJ33MYU/index.html").read_text()
check("new release shows on its existing page automatically", "<audio" in np_ and "1h 53m" in np_)
check("HH:MM:SS durations read", "1h 53m" in np_)
check("no new page created for the release", not (site / "watch/urn").exists())
build(site, pilot)
check("item removed from the feed loses its player", "<audio" not in (site / "watch/7mr5FJ33MYU/index.html").read_text())
old = site.parent / "old-host.xml"
old.write_text(pilot.read_text().replace("chesus02", "chesus01"))
before2 = snapshot(site)
build(site, old)
check("old chesus01 host is not an approved origin", snapshot(site) == before2)

# 4. Hostile and edge case feeds, straight against the parser
bs = load_module(site)
cfg = bs.podcast_config()
archive = set(json.loads((site / "data/episode-archive.json").read_text())["episodes"])
prev = json.loads((site / "data/podcast.json").read_text())
O = "https://reality-check-with-chesus.chesus02.chatgpt.site"


def feed(items, extra=""):
    return ('<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
            'xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel><title>t</title>'
            '<podcast:guid>f0a15a8d-fb6d-50e9-a3f2-beadbe44d1c7</podcast:guid>' + extra + items +
            '</channel></rss>').encode()


def item(guid, url, title="T", extra=""):
    return f'<item><title>{title}</title><guid>{guid}</guid><enclosure url="{url}" length="1" type="audio/mpeg"/>{extra}</item>'


xxe = b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel>&x;</channel></rss>'
try:
    bs.parse_feed(xxe, cfg, archive, prev)
    check("external entity feed refused", False)
except ValueError as e:
    check("external entity feed refused", "DOCTYPE" in str(e))

eps, hist, skipped = bs.parse_feed(feed(
    item("g-ok", f"{O}/media/P14ZronBNpg.mp3", title="&lt;script&gt;alert(1)&lt;/script&gt;") +
    item("g-case", f"{O}/media/p14ZronBNpg.mp3") +
    item("g-title", f"{O}/media/kash-live.mp3", title="Reality Check: Can a Post Become a Market? Live with Kash") +
    item("g-origin", "https://evil.example/media/BGHBmraabzc.mp3") +
    item("g-http", "http://reality-check-with-chesus.chesus02.chatgpt.site/media/BGHBmraabzc.mp3") +
    item("urn:uuid:36a699fd-394a-50fd-8609-346a3203a2d4", f"{O}/media/BGHBmraabzc.mp3") +
    item("g-dupe", f"{O}/media/6Z-ZmmsmE3M.mp3")), cfg, archive, prev)
check("exact id match accepted", "g-ok" in eps and eps["g-ok"]["video_id"] == "P14ZronBNpg")
check("a released GUID stays pinned even after leaving the feed", "urn:uuid:test-new-release" in hist)
check("case sensitive: wrong case refused", "g-case" not in eps)
check("never matched on a similar title", "g-title" not in eps)
check("unapproved origin refused", "g-origin" not in eps)
check("plain http refused", "g-http" not in eps)
check("existing GUID never remapped", "urn:uuid:36a699fd-394a-50fd-8609-346a3203a2d4" not in eps)
check("no second copy of an episode", "g-dupe" not in eps)
html = bs.audio_block(eps["g-ok"])
check("titles rendered as safe text", "<script>" not in html and "&lt;script&gt;" in html)

try:
    bs.parse_feed(feed(item("g", f"{O}/media/7mr5FJ33MYU.mp3")).replace(b"f0a15a8d-fb6d-50e9-a3f2-beadbe44d1c7", b"other-show"), cfg, archive, prev)
    check("wrong show podcast:guid refused", False)
except ValueError:
    check("wrong show podcast:guid refused", True)

# 5. Chapters: only from a published podcast:chapters URL on an approved origin
chap = json.dumps({"version": "1.2.0", "chapters": [
    {"startTime": 754, "title": "Markets"}, {"startTime": 0, "title": "Intro"},
    {"startTime": 1810.5, "title": "Guest <b>interview</b>"}, {"startTime": "x", "title": "bad"}]}).encode()
real_get = bs.safe_get
bs.safe_get = lambda url, c, limit: chap if url.endswith(".json") else real_get(url, c, limit)
eps, _, _ = bs.parse_feed(feed(item("g-ch", f"{O}/media/7mr5FJ33MYU.mp3",
                                    extra=f'<podcast:chapters url="{O}/chapters/7mr5FJ33MYU.json" type="application/json+chapters"/>')),
                          cfg, archive, {"episodes": {}, "guid_history": {}})
bs.safe_get = real_get
ch = eps["g-ch"]["chapters"]
check("chapters parsed, sorted, bad rows dropped", [c["t"] for c in ch] == [0, 754, 1810.5], str(ch))
html = bs.audio_block(eps["g-ch"])
check("chapter buttons carry startTime seconds and labels", 'data-at="754' in html and "Jump to 12:34, Markets" in html and "&lt;b&gt;" in html)
(site.parent / "chapters-block.html").write_text(html)

# 6. Spotify and Apple toggles (one configurable file)
cfgp = site / "data/podcast-config.json"
c = json.loads(cfgp.read_text())
c["links"]["spotify"]["enabled"] = False
c["links"]["apple"]["enabled"] = False
cfgp.write_text(json.dumps(c, indent=2))
build(site, pilot)
w = (site / "watch/index.html").read_text()
check("Spotify and Apple hidden when toggled off, RSS stays",
      "listen-spotify" not in w and "listen-apple" not in w and "listen-rss" in w)
c["links"]["spotify"]["enabled"] = True
c["links"]["apple"]["enabled"] = True
cfgp.write_text(json.dumps(c, indent=2))
build(site, pilot)
w = (site / "watch/index.html").read_text()
check("toggled back on", "listen-spotify" in w and "listen-apple" in w)

print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed. Scratch copy: {site.parent}")
sys.exit(0 if all(ok for _, ok, _ in results) else 1)
