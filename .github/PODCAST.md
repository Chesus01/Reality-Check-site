# Reality Check podcast on rcweb3.xyz

Branch: `podcast-preview-2` (not merged; production, DNS, the feed and both directories are unchanged).

## What the site does

- Home: "Watch, listen and follow on" row in the hero now includes Apple Podcasts and Spotify, and a
  "Listen to Reality Check" section (cover art, approved bio, Apple, Spotify, RSS, copy RSS link,
  newest audio episodes with an on-page player).
- Watch: same Listen section with the audio episodes next to their YouTube recordings, an
  "Audio episodes" filter in the library, and an "Audio" tag on cards. YouTube player, search,
  topics, sort and Load more are unchanged.
- `/watch/{youtubeId}/` pages with approved audio: Watch on YouTube, an on-page native player
  (`controls`, `preload="none"`, no autoplay), Listen on Apple Podcasts, Listen on Spotify (episode
  links when configured, show links otherwise), RSS, duration, original release date, Explicit flag,
  the episode description, and chapters when the feed publishes them. Pages without audio are unchanged.
- Approved bio on home and Watch (meta, Open Graph, X card, hero copy, Organization JSON-LD).

## How new episodes appear automatically

1. Podcast Studio publishes an item to the public RSS (`feed_url` in `data/podcast-config.json`).
2. The existing workflow `.github/workflows/fetch-videos.yml` runs `build_site.py` on its schedule
   (every 3 hours weekdays, every 6 hours weekends, or by hand from Actions).
3. The builder fetches the feed server side from an approved HTTPS origin only (redirects to other
   origins refused, 5 MB cap), rejects any DOCTYPE or ENTITY, checks the channel `podcast:guid`.
4. For each item: enclosure file name without `.mp3` must exactly equal (case sensitive) a YouTube id
   that already has a `/watch/` page. No title matching, no new pages.
5. The item GUID is pinned to that video id for good in `data/podcast.json` (`guid_history`). A GUID is
   never remapped and a video never gets a second audio copy, even if the enclosure URL changes host.
6. Only items currently in the feed get a player. An item removed from the feed loses its player at the
   next refresh.
7. Chapters: read only from the item's `podcast:chapters` JSON on an approved origin (`startTime` in
   seconds, shown as H:MM:SS, click or keyboard to seek). Refreshed every run, so chapter edits flow in.
   Nothing is generated from YouTube timestamps.
8. Any failure (404, outage, bad XML, wrong show GUID, zero matches) logs a warning and keeps the last
   verified listings. Watch keeps working.
9. Kept from the feed: GUID, title (plain text), enclosure URL, length, pubDate, duration, explicit,
   chapters. The owner email and the raw XML never reach the site.

Per-episode Apple and Spotify links: `episode_links` in `data/podcast-config.json`, keyed by item GUID.
Codex can add them as they are verified; until then the page uses the show links.

## Tests

`python3 .github/podcast-fixtures/test_podcast.py` (35 checks on a throwaway copy). Fixture
`live-feed-2026-12-16.xml` is the live chesus02 feed from Dec 16 with the owner email replaced.

## Hosting today

- rcweb3.xyz: static GitHub Pages site from `main` of Chesus01/Reality-Check-site.
- DNS: Namecheap BasicDNS (`dns1/dns2.registrar-servers.com`); A records 185.199.108-111.153,
  `www` CNAME chesus01.github.io. `podcast.rcweb3.xyz` is unused.
- Podcast: ChatGPT Site `reality-check-with-chesus.chesus02.chatgpt.site` (behind Cloudflare, not ours).
  Verified Dec 16: feed 200 `application/rss+xml`; both MP3s HEAD 200, `audio/mpeg`, correct lengths,
  `Range: bytes=0-1` returns 206, full SHA-256 matches the handoff; cover 200 `image/jpeg` (1600x1600).

GitHub Pages is not suitable for audio: 1 GB published site cap, 100 GB a month soft bandwidth,
100 MB git file limit, and every episode would grow the repo forever.

## Recommended permanent architecture

Cloudflare R2 bucket served at `https://podcast.rcweb3.xyz`, in a NEW Cloudflare account owned by
Reality Check Media LLC (separate from CreatorOne's account, billing, tokens and Workers).

    podcast.rcweb3.xyz/feed.xml            static RSS written by Podcast Studio
    podcast.rcweb3.xyz/media/{id}.mp3      audio, file name = YouTube id (keeps the site mapping)
    podcast.rcweb3.xyz/cover.jpg
    podcast.rcweb3.xyz/chapters/{id}.json  podcast:chapters JSON

- Delivery: Cloudflare cache in front of R2 (custom domain). Cache rule: media and cover long lived,
  `feed.xml` and chapters 5 minutes. Disable the public r2.dev URL.
- Uploads: Studio uses an R2 API token scoped to Object Read and Write on this one bucket only,
  stored where Studio runs. Order: upload MP3 and chapters, verify HEAD length and SHA-256, then
  write `feed.xml` last. Local editor and unpublished archive never leave the machine.
- Analytics: Apple and Spotify keep their own stats on the existing listings through a feed move.
  For download stats that survive any host change, prefix enclosure URLs with a free open
  analytics redirect such as OP3 (op3.dev) at cutover.
- Maintenance: no servers. One bucket, one token, one cache rule.
- DNS: R2 custom domains need rcweb3.xyz added as a zone in that Cloudflare account. The free route is
  moving nameservers from Namecheap to Cloudflare (registration stays at Namecheap). Copy every record
  first: GitHub Pages A and `www`, Brevo sending records (DKIM, SPF, DMARC) for The Checkpoint, MX or
  email forwarding. A partial CNAME setup avoids moving nameservers but is a paid plan feature.
- Alternative without moving DNS: Bunny.net Storage plus pull zone on a CNAME; paid per GB delivered.

### Estimated monthly cost (R2, prices checked Dec 16 2026)

Standard storage $0.0185 per GB month for new accounts from Jan 1 2027, first 10 GB free.
Egress free. Class A $4.50 and Class B $0.36 per million, with 1M and 10M free each month.
An episode is about 90 MB (1.5 hours at 128 kbps).

| Library | Storage | Storage cost |
|---|---|---|
| 2 episodes (today) | 0.2 GB | $0 |
| 250 episodes | 22.5 GB | about $0.23 |
| 1,000 episodes | 90 GB | about $1.48 |
| 2,500 episodes | 225 GB | about $3.98 |

| Downloads a month | Data delivered | R2 delivery cost |
|---|---|---|
| 1,000 | 90 GB | $0 |
| 10,000 | 900 GB | $0 |
| 100,000 | 9 TB | $0 (cache absorbs most reads; Class B stays inside the 10M free) |
| 1,000,000 | 90 TB | $0 to about $4 (only if more than 10M reads a month miss the cache) |

Total stays at roughly the storage line plus the optional Cloudflare plan (free plan is enough).

### Shared dependencies to check before changing anything

- Cloudflare Web Analytics token `e476f05ed2dd454f8c96043ebb957c77` in `js/main.js`: which Cloudflare
  account owns it. If CreatorOne's, recreate it in the Reality Check account.
- Newsletter form posts to a Make.com webhook: confirm the Make account is Reality Check's.
- Podcast Studio and the 301: answered by Codex on Dec 16 2026, see below.

## Codex answers (Dec 16 2026)

- Codex verified the production feed, cover, both MP3s with byte range seeking, both matching Watch
  pages and Apple's two public audio records. Production uses the chesus02 address.
- The `podcast-preview` branch (another chat's early test, built on chesus01) is obsolete.
  Leave it untouched and never merge it. The live work came from `podcast-preview-2`.
- 301 at cutover: the current Sites project has a programmable request handler, so Codex can add an
  HTTP 301 for GET and HEAD on `/feed.xml` at an approved cutover while existing audio, cover and chapter
  URLs stay available. It is not active or production tested yet. Keep serving the current XML until the
  new feed and media pass verification, then verify the 301 on the public source URL at cutover.
  The old chesus01 name no longer serves the site and cannot be relied on for redirects.
- Podcast Studio runs on Chesus's Windows PC at `http://127.0.0.1:8765`. The public feed and media are
  served by a dedicated ChatGPT Sites project with its own media storage, published through a
  protected upload process; public uploads are disabled. Studio does not use Creator One's Cloudflare
  credentials. The website reads the feed anonymously.
- Any future Reality Check R2 publishing credentials must be separate and limited to the Reality Check
  bucket. Never request secrets in chat or commit them to the site.
- Keep the existing feed, show GUID, episode GUIDs, YouTube ID matching and per episode links. For new
  episodes, show links stay as the fallback until exact Apple and Spotify episode URLs are verified and
  supplied with the GUID.
- Authorization: none of the following is approved yet: production changes, account creation, DNS
  changes, hosting migration, feed resubmission or other deployment.

## Coordinated migration plan (Chesus, Codex, Claude)

Nothing below happens until Chesus approves.

1. Prepare (no listener impact): create the Reality Check Cloudflare account, move DNS to it with every
   record copied, create the bucket and `podcast.rcweb3.xyz`. Keep the ChatGPT Site running.
2. Copy: media, cover, chapters to the bucket. Keep a rollback copy of the current feed.xml and media.
3. Verify every file on the new origin: anonymous GET and HEAD 200, exact Content-Length,
   `audio/mpeg`, `Range: bytes=0-1` returns 206, cover and chapters load, full SHA-256 equals:
   - 6Z-ZmmsmE3M.mp3  94,228,992 bytes  5d05054a7cedcf3ad3e04e1ac9cdf073d502c8e88adec433245fc4ab79a09452
   - wxCVc4orEyY.mp3  89,992,320 bytes  c493e764fc3eb80434c9304a4db39cbe434c106685935d508abd666331e5c2cf
4. Build the new feed in Studio: same `podcast:guid f0a15a8d-fb6d-50e9-a3f2-beadbe44d1c7`, every item
   GUID, pubDate and explicit rating unchanged, enclosures and `atom:link` self on the new origin,
   `<itunes:new-feed-url>https://podcast.rcweb3.xyz/feed.xml</itunes:new-feed-url>`. Validate it.
5. Test playback from the new feed in a podcast app and on rcweb3.xyz (preview build pointed at it).
6. Cut over (Codex adds the 301 in the Sites request handler, then verifies it on the public chesus02
   URL for GET and HEAD): old `/feed.xml` returns 301 to the new feed and the old feed also carries
   `itunes:new-feed-url`. Old media URLs keep working (301 or left in place). Keep both for at least four
   weeks, ideally for good.
7. Site: in `data/podcast-config.json` set `feed_url` and the RSS link to the new feed and add
   `https://podcast.rcweb3.xyz` to `approved_origins`, keeping the chesus02 origin until the 301 period
   ends. GUIDs are pinned, so pages keep their audio.
8. Directories: Spotify, update the RSS link on the existing show in Settings. Apple, the existing listing
   (id6848152798) follows the 301 and new-feed-url; never submit a second show.
9. Confirm Apple and Spotify both ingest a new episode from the new feed, then retire the ChatGPT Site.

Rollback: until both directories have ingested the new feed, remove the 301, restore the kept feed.xml
on the ChatGPT Site, and revert `data/podcast-config.json` (one commit). After Apple has followed
new-feed-url, do not point it back; fix forward on the new host using the rollback copy of the media.

Apple: https://podcasters.apple.com/support/837-change-the-rss-feed-url
Spotify: https://support.spotify.com/us/creators/article/updating-an-rss-feed-link-or-hosting-provider/
