# Traffic, Project 4 — public release (Android)

The design is `2026-11-27-traffic-design.md` ("Public release: in scope … a fourth project"). This is
that project. Decided by Andrew on 2026-11-30: the first public version is a signed APK on the fork's
GitHub Releases page; it includes crowd reports, switched off until the user turns them on; the named
operator is decided later, and the release waits for it. Everything else below is my call unless marked.

## Intent

Someone in Minnesota can install Greenlight Maps beside Organic Maps, turn on the traffic layer and
see live traffic and incidents, and can read in plain words who runs the service and what their phone
sends. The service keeps working when the Mac it was developed on is off.

## Goals

1. A signed APK, app ID `app.greenlightmaps`, name "Greenlight Maps", downloadable from
   `github.com/adebnar/greenlight-maps/releases`.
2. Traffic and incidents work on a fresh install with no setup. The crowd switch is off by default and
   works when on.
3. The app and the repository say who operates the servers, what is sent, and that this is a fork of
   Organic Maps and not affiliated with it.
4. No part of the running service depends on the Mac.
5. The report server has a name of our own, so it can move without an app update.

## Non-goals

Google Play, F-Droid, iOS, desktop packages. Regions outside Minnesota. An update check inside the app
(GitHub users update by hand; the README says so). New artwork beyond a launcher icon that cannot be
mistaken for Organic Maps'. Cameras.

## Anti-goals

- The build passes for Organic Maps: their name, logo, support address, donation or review prompts.
- A release build that a link or a stored setting can point at another server (checked on
  2026-11-30 with the release-like `profileable` build: both links stored nothing).
- A switch that does nothing: "Share anonymous speeds" showing in a build that has no report server.
- Publishing before the gate at the end is met.

## Constraints

- `traffic` stays what could be offered upstream: no branding in it.
- The signing key and its passwords never enter the repository, the wiki or a log.
- Nothing is published (release, tag on the fork's default view, email to MnDOT) without Andrew's word
  at that moment.
- Free tier and near-zero cost, as so far; a domain is the one new expense.

## Approaches

- **A. A branch `greenlight` on top of `traffic`** holding only the branding and release commits,
  rebased when `traffic` moves. Few files, plain to review, `traffic` stays clean. **Chosen.**
- **B. A Gradle flavor `greenlight`** with resource overlays, in `traffic` itself. No second branch,
  but the app ID, the About screen and the support address are not all flavor-shaped, and it puts our
  brand into what is offered upstream.
- **C. Release under the Organic Maps name as an unofficial build.** No work, but it clashes with their
  app ID, misleads users and uses their marks. Rejected.

## Design

### 1. The app (`greenlight` branch)

- Built from the `fdroid` flavor: no Google libraries, no Firebase. Release build type.
- `appId = 'app.greenlightmaps'`; name "Greenlight Maps"; a launcher icon of our own (a simple vector,
  replaceable); support address = the operator's contact.
- About screen: "Greenlight Maps is a fork of Organic Maps with live traffic. Not affiliated with
  Organic Maps." with links to the fork, the licence and the privacy text. Donation, "rate the app"
  and Organic Maps community links are removed or point to the fork.
- `private.h`: the data URL is in (2026-11-30); the report URL is set to the report server's own name
  once it exists. Until then the crowd code is compiled in but the switch is hidden when no report
  server is set (this also fixes the anti-goal for any build without one).
- The texts added by the traffic work are translated into the languages the neighbouring strings
  have, by machine, marked as such in the commit; English is the fallback.
- Crowd reports' open items from the earlier reviews: an indicator on Android Auto while sharing, and
  an icon of its own for it.

### 2. Servers

- **Traffic and incident files** stay at `https://storage.googleapis.com/greenlight-maps-traffic/`
  for this release. A bucket has no HTTPS on a name of our own without a paid load balancer or a third
  party in front; with hand-installed APKs a later move costs one app update. Stated in the privacy
  text: Google's storage sees the downloads.
- **Report server**: `reports.<domain>` on the existing VM, certificate by Caddy as now; the
  `sslip.io` name is retired. Needs a domain (Andrew buys it).
- **Hardening left from the audit**, done here: base image and Caddy key pinned; budget alert; a
  weekly unattended reboot at 09:00 UTC; the default service account loses Editor after a test that
  the publisher and the VM still work without it.

### 3. Off the Mac

The daily re-matching (new map version → new match files and road index) moves to a scheduled GitHub
Actions workflow in the fork: it builds `traffic_tool` (cached), runs `rematch`, and writes to the
buckets through workload identity federation, so no key is stored anywhere. The Mac job is removed
when the workflow has run green on two map checks. Match files of map versions older than the two
newest are deleted by the same job.

### 4. Release mechanics

- A keystore made once on the Mac, outside the repository; its passwords in the macOS Keychain. Andrew
  holds both; a backup is his to make. Losing the key means users must reinstall.
- `tools/unix/greenlight_release.sh`: refuses to run with a placeholder operator, an empty server URL
  or a dirty tree; builds the signed `fdroid` release APK (arm64 and universal); prints the SHA-256.
  Uploading with `gh release create` is a separate step that asks first.
- Fork `README`: what it is, how to install and update, what it sends, how to report a problem.
- `docs/PRIVACY.md`, linked from the app: the operator, the two servers, what each request carries,
  what the report server keeps (nothing on disk, no request log), how to switch everything off.

### 5. Keeping up

Once a month: merge upstream `master` into `traffic`, rebase `greenlight`, run the tests, release.
Map versions need no release: the re-matching follows them.

## The gate before the first release

1. The operator is named, in the app, `PRIVACY.md` and the README.
2. MnDOT has answered that a public service may redistribute the detector and incident data, or
   Andrew decides to release without an answer.
3. Three phones or addresses raise and clear a jam on the live report server; one real drive with the
   switch on shows sane reports and battery use.
4. The signed APK, installed fresh on the Pixel, shows traffic with no setup and ignores a server link.
5. The first real full closure seen live matches MnDOT's feed, or the closure path is switched off for
   the release.

## Open, Andrew's

- **Domain**: which name, bought where.
- **Organic Maps' servers**: the app downloads maps from Organic Maps' CDN and uses its meta server,
  paid for by their donors. For a small release I would ask them first and say so in the README; the
  alternative is hosting the maps ourselves (World plus Minnesota is under 1 GB, but the app offers
  every country).
- **OpenStreetMap login**: the OAuth keys in `private.h` are Organic Maps'. A fork should register its
  own application (ten minutes with Andrew's OSM account) or ship with map editing off.
- **The operator.**

## Left to the builder

Which files carry the Organic Maps name and links; the icon; the exact Gradle signing setup; the
workflow's cache and schedule; the wording of the texts (Andrew reads `PRIVACY.md` before release).
