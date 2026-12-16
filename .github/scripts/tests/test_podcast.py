#!/usr/bin/env python3
"""Tests for the podcast import. Run: python3 .github/scripts/tests/test_podcast.py
No network: every fetch is served from in-memory fixtures."""
import copy
import json
import pathlib
import sys
import tempfile
import unittest
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import podcast  # noqa: E402

FEED_URL = "https://reality-check-with-chesus.chesus01.chatgpt.site/feed.xml"
ORIGIN = "https://reality-check-with-chesus.chesus01.chatgpt.site"
FEED = (HERE / "fixtures" / "sample-feed.xml").read_bytes()
G1 = "urn:uuid:36a699fd-394a-50fd-8609-346a3203a2d4"
G2 = "urn:uuid:4fc574da-6b97-517c-a69d-5280e2aed09d"
ARCHIVE = {"6Z-ZmmsmE3M", "wxCVc4orEyY", "7mr5FJ33MYU"}

CFG = {
    "feed_url": FEED_URL,
    "allowed_origins": [ORIGIN],
    "show_links": {
        "spotify": {"enabled": True, "url": "https://open.spotify.com/show/6uKEvhJqYL16MQjRus6Ssp"},
        "apple": {"enabled": False, "url": ""},
        "rss": {"enabled": True},
    },
}


def fetcher(pages):
    def f(url, cfg, limit):
        if not podcast.allowed(url, cfg):
            raise podcast.FeedError("origin not approved")
        if url not in pages:
            raise podcast.FeedError("HTTP 404")
        body = pages[url]
        if isinstance(body, Exception):
            raise body
        if len(body) > limit:
            raise podcast.FeedError("response too large")
        return body
    return f


class PodcastImport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = pathlib.Path(self.tmp.name) / "podcast.json"

    def tearDown(self):
        self.tmp.cleanup()

    def run_refresh(self, feed=FEED, cfg=CFG, extra=None, archive=ARCHIVE):
        pages = {FEED_URL: feed}
        pages.update(extra or {})
        return podcast.refresh(archive, cfg=cfg, cache_path=self.cache, fetch=fetcher(pages))

    def test_import_matches_both_pilots_by_filename(self):
        c = self.run_refresh()
        self.assertEqual(set(c["episodes"]), {"6Z-ZmmsmE3M", "wxCVc4orEyY"})
        self.assertEqual(c["guid_map"], {G1: "6Z-ZmmsmE3M", G2: "wxCVc4orEyY"})
        e = c["episodes"]["6Z-ZmmsmE3M"]
        self.assertEqual(e["length"], 94228992)
        self.assertEqual(e["duration_seconds"], 5888)
        self.assertEqual(e["published"], "2026-11-03T16:00:37Z")
        self.assertIs(e["explicit"], True)
        self.assertEqual(c["episodes"]["wxCVc4orEyY"]["duration_seconds"], 5624)
        self.assertEqual(c["podcast_guid"], "f0a15a8d-fb6d-50e9-a3f2-beadbe44d1c7")
        self.assertIsNone(c["last_error"])

    def test_owner_email_is_never_stored(self):
        self.run_refresh()
        self.assertNotIn("example.invalid", self.cache.read_text())

    def test_repeat_import_is_identical(self):
        self.run_refresh()
        first = json.loads(self.cache.read_text())
        self.run_refresh()
        second = json.loads(self.cache.read_text())
        strip = lambda c: {k: v for k, v in c.items() if k not in ("updated", "last_attempt")}
        self.assertEqual(strip(first), strip(second))
        self.assertEqual(len(second["episodes"]), 2)

    def test_failed_update_keeps_last_verified_list(self):
        self.run_refresh()
        c = podcast.refresh(ARCHIVE, cfg=CFG, cache_path=self.cache, fetch=fetcher({FEED_URL: podcast.FeedError("HTTP 404")}))
        self.assertEqual(set(c["episodes"]), {"6Z-ZmmsmE3M", "wxCVc4orEyY"})
        self.assertIn("404", c["last_error"])
        on_disk = json.loads(self.cache.read_text())
        self.assertEqual(set(on_disk["episodes"]), {"6Z-ZmmsmE3M", "wxCVc4orEyY"})

    def test_broken_or_empty_feed_keeps_last_list(self):
        self.run_refresh()
        for bad in (b"<html>Not found</html>", b"<rss><channel></channel></rss>", b"not xml at all"):
            c = self.run_refresh(feed=bad)
            self.assertEqual(len(c["episodes"]), 2, bad)
            self.assertTrue(c["last_error"])

    def test_dtd_and_entities_are_refused(self):
        evil = FEED.replace(b'<rss version', b'<!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]>\n<rss version', 1)
        c = self.run_refresh(feed=evil)
        self.assertEqual(c["episodes"], {})
        self.assertIn("DTD", c["last_error"])

    def test_filename_match_is_case_sensitive(self):
        feed = FEED.replace(b"6Z-ZmmsmE3M.mp3", b"6z-ZmmsmE3M.mp3")
        c = self.run_refresh(feed=feed)
        self.assertEqual(set(c["episodes"]), {"wxCVc4orEyY"})

    def test_no_watch_page_means_no_audio_and_no_new_page(self):
        c = self.run_refresh(archive={"wxCVc4orEyY"})
        self.assertEqual(set(c["episodes"]), {"wxCVc4orEyY"})

    def test_unapproved_enclosure_origin_skipped(self):
        feed = FEED.replace(b"https://reality-check-with-chesus.chesus01.chatgpt.site/media/wxCVc4orEyY.mp3", b"https://evil.example/media/wxCVc4orEyY.mp3")
        c = self.run_refresh(feed=feed)
        self.assertEqual(set(c["episodes"]), {"6Z-ZmmsmE3M"})
        feed = FEED.replace(b"https://reality-check-with-chesus.chesus01.chatgpt.site/media/wxCVc4orEyY.mp3", b"http://reality-check-with-chesus.chesus01.chatgpt.site/media/wxCVc4orEyY.mp3")
        c = self.run_refresh(feed=feed)
        self.assertNotIn("wxCVc4orEyY", c["episodes"])

    def test_guid_never_moves_and_video_never_duplicates(self):
        self.run_refresh()
        # Same GUID now points at another video: refused, keeps the old mapping.
        moved = FEED.replace(b"media/6Z-ZmmsmE3M.mp3", b"media/7mr5FJ33MYU.mp3")
        c = self.run_refresh(feed=moved)
        self.assertEqual(c["guid_map"][G1], "6Z-ZmmsmE3M")
        self.assertNotIn("7mr5FJ33MYU", c["episodes"])
        # A second GUID for an existing video: skipped, no duplicate.
        dup = FEED.replace(G2.encode(), b"urn:uuid:00000000-0000-0000-0000-000000000000").replace(b"media/wxCVc4orEyY.mp3", b"media/6Z-ZmmsmE3M.mp3")
        c = self.run_refresh(feed=dup)
        self.assertEqual(list(c["episodes"]).count("6Z-ZmmsmE3M"), 1)
        self.assertEqual(c["episodes"]["6Z-ZmmsmE3M"]["guid"], G1)

    def test_episode_removed_from_feed_is_unlisted_but_mapping_kept(self):
        self.run_refresh()
        one = FEED.split(b"<item>")[0] + b"<item>" + FEED.split(b"<item>")[2]
        c = self.run_refresh(feed=one)
        self.assertEqual(set(c["episodes"]), {"wxCVc4orEyY"})
        self.assertEqual(c["guid_map"][G1], "6Z-ZmmsmE3M")

    def test_chapters_only_from_published_file(self):
        url = ORIGIN + "/chapters/wxCVc4orEyY.json"
        feed = FEED.replace(b'<itunes:duration>5624</itunes:duration>', b'<itunes:duration>5624</itunes:duration><podcast:chapters url="' + url.encode() + b'" type="application/json+chapters"/>')
        good = json.dumps({"version": "1.2.0", "chapters": [
            {"startTime": 0, "title": "Intro"}, {"startTime": 245.5, "title": "BOOKS <b>launch</b>"}, {"startTime": 99999, "title": "past the end"}]}).encode()
        c = self.run_refresh(feed=feed, extra={url: good})
        self.assertEqual(c["episodes"]["wxCVc4orEyY"]["chapters"], [{"t": 0, "title": "Intro"}, {"t": 245, "title": "BOOKS <b>launch</b>"}])
        self.assertEqual(c["episodes"]["6Z-ZmmsmE3M"]["chapters"], [])
        # Unreachable chapters file later: keeps the last verified chapters for the same file.
        c = self.run_refresh(feed=feed, extra={url: podcast.FeedError("HTTP 500")})
        self.assertEqual(len(c["episodes"]["wxCVc4orEyY"]["chapters"]), 2)
        # Chapters on an unapproved origin are ignored.
        feed2 = feed.replace(url.encode(), b"https://evil.example/c.json")
        c = self.run_refresh(feed=feed2)
        self.assertEqual(c["episodes"]["wxCVc4orEyY"]["chapters"], [])

    def test_oversized_feed_refused(self):
        self.run_refresh()
        c = self.run_refresh(feed=b" " * (podcast.MAX_FEED_BYTES + 10))
        self.assertIn("too large", c["last_error"])
        self.assertEqual(len(c["episodes"]), 2)


class ShowLinks(unittest.TestCase):
    def test_spotify_and_rss_on_apple_hidden(self):
        keys = [k for k, _, _ in podcast.show_links(CFG)]
        self.assertEqual(keys, ["spotify", "rss"])

    def test_apple_needs_a_real_listing_url(self):
        cfg = copy.deepcopy(CFG)
        cfg["show_links"]["apple"] = {"enabled": True, "url": "https://podcasts.apple.com/us/search?term=reality+check"}
        self.assertNotIn("apple", [k for k, _, _ in podcast.show_links(cfg)])
        cfg["show_links"]["apple"]["url"] = "https://podcastsconnect.apple.com/my-podcasts"
        self.assertNotIn("apple", [k for k, _, _ in podcast.show_links(cfg)])
        cfg["show_links"]["apple"]["url"] = "https://podcasts.apple.com/us/podcast/reality-check-with-chesus/id1234567890"
        self.assertIn("apple", [k for k, _, _ in podcast.show_links(cfg)])

    def test_rss_hidden_while_feed_failing(self):
        self.assertNotIn("rss", [k for k, _, _ in podcast.show_links(CFG, feed_working=False)])
        self.assertFalse(podcast.feed_ok({"updated": None, "last_error": None}))
        self.assertFalse(podcast.feed_ok({"updated": "2026-12-16T00:00:00Z", "last_error": "HTTP 404"}))
        self.assertTrue(podcast.feed_ok({"updated": "2026-12-16T00:00:00Z", "last_error": None}))

    def test_spotify_toggle_off(self):
        cfg = copy.deepcopy(CFG)
        cfg["show_links"]["spotify"]["enabled"] = False
        self.assertNotIn("spotify", [k for k, _, _ in podcast.show_links(cfg)])

    def test_redirect_to_other_host_blocked(self):
        h = podcast._AllowlistRedirect(CFG)
        req = urllib.request.Request(FEED_URL)
        with self.assertRaises(podcast.FeedError):
            h.redirect_request(req, None, 301, "Moved", {}, "https://evil.example/feed.xml")
        ok = h.redirect_request(req, None, 301, "Moved", {}, ORIGIN + "/feed2.xml")
        self.assertEqual(ok.full_url, ORIGIN + "/feed2.xml")


if __name__ == "__main__":
    unittest.main(verbosity=2)
