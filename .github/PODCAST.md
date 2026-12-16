# Reality Check podcast on rcweb3.xyz

Branch: `podcast-preview` (not merged; the live site, DNS, feed and directories are unchanged).

## How new releases reach the site (no manual page edits)

1. Podcast Studio publishes an episode to the public RSS feed (`feed_url` in `data/podcast-config.json`).
2. The existing workflow `.github/workflows/fetch-videos.yml` runs the site builder on its normal schedule
   (every 3 hours on weekdays, every 6 hours on weekends, or by hand from the Actions tab).
3. `build_site.py` downloads the feed from an approved HTTPS origin only, refuses any DOCTYPE or ENTITY,
   and for each `<item>` takes the enclosure file name without `.mp3` as the YouTube video id.
   Exact, case sensitive match against an episode page that already exists. No title matching.
4. Matches are saved by item GUID in `data/podcast.json` (`guid_history` pins each GUID to its video id
   for good, so a GUID is never remapped and an episode never gets a second audio copy).
5. The matching `/watch/{id}/` page gets a native player (`controls`, `preload="none"`, no autoplay),
   duration, original release date and the explicit flag. Chapters appear only if the item has a
   `podcast:chapters` URL on an approved origin. Cards on Watch and home get an "Audio" tag.
6. If the feed fails (404, outage, bad XML, wrong `podcast:guid`, zero matches), the build logs a warning
   and keeps the last verified listings. Watch keeps working either way.

Only these fields are kept from the feed: GUID, title (as plain text), enclosure URL, length, pubDate,
duration, explicit, chapters. The owner email and the raw XML are never written to the site.

## One place for show links

`data/podcast-config.json`: feed URL, approved origins, show `podcast:guid`, show bio, and the
Spotify, Apple Podcasts and RSS links, each with `enabled: true/false`.

## Tests

`python3 .github/podcast-fixtures/test_podcast.py` runs 26 checks on a throwaway copy:
pilot import, repeat import, failed refresh, hostile feeds (XXE, other origins, http, wrong case,
similar titles, GUID remap, duplicate copy), safe text, chapters, Spotify/Apple toggles.
`pilot-feed.xml` is a TEST FIXTURE built from the Dec 16 handoff because the live feed returned 404 that day.

## Before merging

- The live feed must answer again. On Dec 16 2026 every URL on
  `reality-check-with-chesus.chesus01.chatgpt.site` returned `404 No site here`.
- Delete `data/podcast.json` (it was built from the fixture) so the first scheduled run rebuilds it
  from the real feed. With the feed down, the pages simply stay video only.

## Hosting plan: podcast.rcweb3.xyz

### What runs today
- rcweb3.xyz: static site on GitHub Pages from `main` of Chesus01/Reality-Check-site
  (A records 185.199.108-111.153, `www` CNAME to chesus01.github.io).
- DNS: Namecheap BasicDNS (`dns1/dns2.registrar-servers.com`). `podcast.rcweb3.xyz` is unused.
- Temporary feed and media: a ChatGPT Site behind Cloudflare, not owned by Reality Check.

### Why not GitHub Pages for audio
Pages sites are capped at 1 GB published, a 100 GB per month soft bandwidth limit, and git rejects files
over 100 MB (the pilots are already 90 MB and 94 MB). Every episode would also grow the repo forever.

### Recommendation: Cloudflare R2 bucket on podcast.rcweb3.xyz, in a new Reality Check account
- New Cloudflare account owned by Reality Check Media LLC. Not CreatorOne's account, billing or tokens.
- One bucket (for example `rc-podcast`) with public access only through the custom domain
  `podcast.rcweb3.xyz`. Layout: `/feed.xml`, `/media/{videoId}.mp3`, `/cover.jpg`, `/chapters/{videoId}.json`.
- Cost: Standard storage $0.0185 per GB month for new accounts from Jan 1 2027, first 10 GB per month free,
  egress free. About 90 MB per episode, 5 a week is about 2 GB a month, so roughly 24 GB after a year,
  about $0.26 a month for storage. Requests: 1M Class A and 10M Class B free per month.
- Custom domains need rcweb3.xyz added as a zone in that same Cloudflare account. The free route is to move
  nameservers from Namecheap to Cloudflare (registration stays at Namecheap). Copy every record first:
  the GitHub Pages A and `www` records, Brevo sending domain records (DKIM, SPF, DMARC TXT) for The Checkpoint,
  any MX or email forwarding. A partial CNAME setup avoids moving nameservers but is a paid plan feature.
- Alternative if you would rather not move DNS: Bunny.net Storage plus a pull zone on a CNAME
  (`podcast.rcweb3.xyz CNAME rc-podcast.b-cdn.net`), paid per GB of bandwidth.

### Uploads from Podcast Studio
- An R2 API token scoped to Object Read and Write on that single bucket, stored only where Studio runs.
- Studio uploads the MP3 (Content-Type `audio/mpeg`), chapters JSON and cover, checks HEAD length and
  SHA-256, then writes `feed.xml` last. The local editor and unpublished archive never leave the machine.
- No other bucket or account access; rotate the token if the machine changes.

### Shared dependencies to flag (check before changing anything)
- Cloudflare Web Analytics token `e476f05ed2dd454f8c96043ebb957c77` in `js/main.js`: confirm which Cloudflare
  account owns it. If it lives in CreatorOne's account, recreate it in the Reality Check account.
- Newsletter form posts to a Make.com webhook; confirm that Make account is Reality Check's.
- Where Podcast Studio runs, and whose credentials it uses today.

### Cutover checklist (with Chesus and Codex)
1. Create account, bucket and custom domain. Copy pilot media, cover and chapters. Keep a rollback copy.
2. Verify on the new origin: anonymous GET and HEAD, exact Content-Length, `audio/mpeg`,
   `Range: bytes=0-1` returns 206, cover and chapters load, full file SHA-256 matches the handoff hashes:
   - 6Z-ZmmsmE3M.mp3  94,228,992 bytes  5d05054a7cedcf3ad3e04e1ac9cdf073d502c8e88adec433245fc4ab79a09452
   - wxCVc4orEyY.mp3  89,992,320 bytes  c493e764fc3eb80434c9304a4db39cbe434c106685935d508abd666331e5c2cf
3. Studio: switch release origin and the feed self link. Keep `podcast:guid f0a15a8d-fb6d-50e9-a3f2-beadbe44d1c7`,
   every item GUID, pubDate and explicit rating unchanged. Add `<itunes:new-feed-url>https://podcast.rcweb3.xyz/feed.xml`.
4. Old RSS URL: permanent 301 to the new feed for at least four weeks, longer if possible. Old media URLs keep working.
5. Site: in `data/podcast-config.json` set `feed_url` and the RSS link to the new feed and add
   `https://podcast.rcweb3.xyz` to `approved_origins` (keep the old origin until the 301 period ends).
   GUIDs stay pinned, so episode pages keep their audio while the enclosure URLs change.
6. Spotify: update the RSS link on the existing show in Settings. Apple: the show is already live
   (id6848152798), so migrate it with the new-feed-url and 301 rather than submitting again. Never add a second show.
7. Confirm both apps ingest an update from the new feed before retiring the ChatGPT Site.

Apple: https://podcasters.apple.com/support/837-change-the-rss-feed-url
Spotify: https://support.spotify.com/us/creators/article/updating-an-rss-feed-link-or-hosting-provider/
