# Changelog

## Unreleased

### Discovery

- Fall back to MusicBrainz albums and EPs when ListenBrainz's popularity
  endpoint requires authentication, prioritizing albums and excluding live
  releases and compilations. Optionally set `LISTENBRAINZ_TOKEN` to restore
  popularity-ranked albums.
- Replaced Last.fm discovery with ListenBrainz for popular albums and similar
  artists, and MusicBrainz for artist tags and tag-based exploration. A Last.fm
  API key is no longer required.
- Fall back to MusicBrainz albums and EPs when ListenBrainz has no popular
  releases for an artist. Failed discovery lookups are retried after one hour.
- On the first run after upgrading, clear cached Last.fm tags and requeue
  previously expanded artists. Existing candidates and their statuses are kept.
- Updated setup instructions and Unraid template descriptions. The upstream
  Docker image does not necessarily include this fork's changes.

### Album completeness

- Added an optional pre-queue check that compares a source's eligible files
  against the MusicBrainz track count and skips incomplete sources. This check
  cannot detect files that fail during transfer after queuing.
