import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import librarian


def _item(quality, quality_score=0.9):
    return {
        "quality": quality,
        "quality_score": quality_score,
        "size": 1_000_000,
        "duration": 60,
        "title": "",
    }


def _group(quality, items, score=1.0):
    return {
        "quality": quality,
        "items": items,
        "score": score,
        "item_count": len(items),
    }


class _State:
    def __init__(self):
        self.status = None

    def set_status(self, key, status, fmt=None, kbps=None):
        self.status = status


class _Soulbeet:
    def __init__(self, groups):
        self.groups = groups
        self.searched_tracks = []
        self.queued_items = []

    def search_album(self, artist, query):
        return [{"id": "release-id"}]

    def album(self, album_id):
        return {"tracks": [{"title": f"Track {i}"} for i in range(3)]}

    def start_search(self, album, tracks):
        self.searched_tracks = tracks
        return "search-id"

    def poll(self, search_id):
        return {"groups": self.groups}

    def queue(self, items):
        self.queued_items = items


class AlbumCompletenessTests(unittest.TestCase):
    def test_incomplete_flac_is_skipped_for_a_complete_lossy_source(self):
        groups = [
            _group("flac", [_item("flac") for _ in range(2)]),
            _group("mp3", [_item("mp3") for _ in range(3)], score=0.5),
        ]

        status, items, _ = librarian.pick_by_quality_ladder(
            groups, expected_track_count=3)

        self.assertEqual(status, "queued_lossy")
        self.assertEqual(len(items), 3)

    def test_only_incomplete_sources_are_not_queued(self):
        groups = [_group("flac", [_item("flac") for _ in range(2)])]

        status, items, info = librarian.pick_by_quality_ladder(
            groups, expected_track_count=3)

        self.assertEqual((status, items, info), ("incomplete", [], None))

    def test_track_candidates_keep_existing_unbounded_selection(self):
        groups = [_group("flac", [_item("flac")])]

        status, items, _ = librarian.pick_by_quality_ladder(groups)

        self.assertEqual(status, "queued_flac")
        self.assertEqual(len(items), 1)

    def test_candidate_uses_metadata_tracklist_and_does_not_queue_partial_album(self):
        state = _State()
        sb = _Soulbeet([_group("flac", [_item("flac") for _ in range(2)])])
        row = ("candidate-key", "Artist", "Album", "album")

        with mock.patch.object(librarian, "navidrome_album_exists", return_value=False):
            status = librarian.process_candidate(
                state, sb, {"SOULBEET_USER": "user", "SOULBEET_PASS": "pass"}, row)

        self.assertEqual(status, "incomplete")
        self.assertEqual(state.status, "incomplete")
        self.assertEqual(len(sb.searched_tracks), 3)
        self.assertEqual(sb.queued_items, [])


class DiscoveryTests(unittest.TestCase):
    def test_listenbrainz_results_use_release_group_names_and_similar_artist_names(self):
        mb = mock.Mock()
        discovery = librarian.Discovery(mb, "music-librarian-test")
        responses = [
            [
                {"release_group": {"name": "First"}, "total_listen_count": 20},
                {"release_group": {"name": "Second"}, "total_listen_count": 10},
            ],
            {
                "seed": [{"similar_artist_name": "Seed"}],
                "other": [{"similar_artist_name": "Other"}],
                "empty": [],
            },
        ]
        with mock.patch.object(discovery, "_listenbrainz", side_effect=responses):
            self.assertEqual(discovery.top_albums("seed", 2), ["First", "Second"])
            self.assertEqual(discovery.similar("seed", 10), ["Other"])

    def test_musicbrainz_tags_are_sorted_by_votes_and_invalid_responses_fail(self):
        mb = mock.Mock()
        mb._get.return_value = {"id": "artist-id", "tags": [
            {"name": "rock", "count": 2}, {"name": "childrens", "count": 10},
        ]}
        discovery = librarian.Discovery(mb, "music-librarian-test")
        self.assertEqual(discovery.artist_tags("artist-id"), ["childrens", "rock"])
        mb._get.return_value = None
        with self.assertRaises(librarian.DiscoveryError):
            discovery.artist_tags("artist-id")

    def test_missing_listenbrainz_popularity_uses_musicbrainz_albums(self):
        mb = mock.Mock()
        mb.release_groups.return_value = [
            {"title": "EP", "primary-type": "EP"},
            {"title": "Live", "primary-type": "Album", "secondary-types": ["Live"]},
            {"title": "Album", "primary-type": "Album", "secondary-types": []},
            {"title": "Single", "primary-type": "Single"},
        ]
        discovery = librarian.Discovery(mb, "music-librarian-test")
        with mock.patch.object(discovery, "_listenbrainz", return_value=[]):
            self.assertEqual(discovery.top_albums("artist-id"), ["Album", "EP"])

    def test_unauthorized_popularity_uses_musicbrainz_and_sends_optional_token(self):
        for token in (None, "example-token"):
            with self.subTest(token=token):
                mb = mock.Mock()
                mb.release_groups.return_value = [{"title": "Album", "primary-type": "Album"}]
                response = librarian.requests.Response()
                response.status_code = 401
                discovery = librarian.Discovery(mb, "music-librarian-test", token)
                with mock.patch.object(librarian.requests, "get", return_value=response) as get, \
                        mock.patch.object(librarian, "log") as log:
                    self.assertEqual(discovery.top_albums("artist-id"), ["Album"])

                headers = get.call_args.kwargs["headers"]
                if token:
                    self.assertEqual(headers["Authorization"], "Token example-token")
                else:
                    self.assertNotIn("Authorization", headers)
                self.assertIn("using MusicBrainz", str(log.call_args_list))
                self.assertNotIn("example-token", str(log.call_args_list))

    def test_other_listenbrainz_errors_remain_retryable(self):
        response = librarian.requests.Response()
        response.status_code = 500
        discovery = librarian.Discovery(mock.Mock(), "music-librarian-test")
        with mock.patch.object(librarian.requests, "get", return_value=response):
            with self.assertRaises(librarian.DiscoveryError):
                discovery.top_albums("artist-id")
        discovery.mb.release_groups.assert_not_called()

    def test_listenbrainz_invalid_payload_is_reported_as_failure(self):
        response = mock.Mock(status_code=200)
        response.json.return_value = {"unexpected": "object"}
        discovery = librarian.Discovery(mock.Mock(), "music-librarian-test")
        with mock.patch.object(librarian.requests, "get", return_value=response):
            with self.assertRaises(librarian.DiscoveryError):
                discovery.top_albums("artist-id")

    def test_successful_expansion_adds_albums_and_allowed_artists(self):
        state = mock.Mock()
        state.get_tags.return_value = ["rock"]
        state.add_candidate.return_value = True
        discovery = mock.Mock()
        discovery.resolve_artist.return_value = "artist-id"
        discovery.top_albums.return_value = ["Album"]
        discovery.similar.return_value = ["Similar", "Excluded"]
        discovery.tag_top_artists.return_value = ["Discovery"]

        result = librarian.expand_one_artist(
            state, discovery, "Artist", 10, {"EXPLORE_RATIO": 0.3}, {"excluded"})

        self.assertEqual(result, 1)
        state.add_candidate.assert_called_once_with("Artist", "Album", "album")
        self.assertEqual(state.upsert_artist.call_args_list, [
            mock.call("Similar", weight=5), mock.call("Discovery", weight=2),
        ])
        state.mark_expanded.assert_called_once_with("Artist")
        state.defer_artist.assert_not_called()

    def test_failed_discovery_defers_artist_without_marking_expanded(self):
        state = mock.Mock()
        state.get_tags.return_value = None
        discovery = mock.Mock()
        discovery.resolve_artist.return_value = "artist-id"
        discovery.artist_tags.side_effect = librarian.DiscoveryError("offline")

        result = librarian.expand_one_artist(
            state, discovery, "Artist", 3, {"EXPLORE_RATIO": 0.3}, set())

        self.assertEqual(result, 0)
        state.defer_artist.assert_called_once_with("Artist")
        state.mark_expanded.assert_not_called()
        state.add_candidate.assert_not_called()

    def test_replacement_does_not_require_lastfm_key(self):
        secrets = {"SOULBEET_USER": "user", "SOULBEET_PASS": "pass"}
        with mock.patch.object(librarian, "_parse_env_file", return_value=secrets):
            self.assertEqual(librarian.load_secrets(), secrets)

    def test_existing_database_is_reexpanded_once_without_losing_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(librarian, "DATA_DIR", Path(tmp)), \
                    mock.patch.object(librarian, "STATE_DB", Path(tmp) / "state.db"):
                old = sqlite3.connect(Path(tmp) / "state.db")
                old.execute("CREATE TABLE artists_seen (name TEXT PRIMARY KEY, display TEXT, "
                            "weight REAL DEFAULT 0, expanded_at INTEGER DEFAULT 0)")
                old.commit()
                old.close()
                state = librarian.State()
                try:
                    state.upsert_artist("Artist", 3)
                    state.mark_expanded("Artist")
                    state.put_tags("Artist", ["old tag"])
                    state.add_candidate("Artist", "Album", "album")
                    key = "artist|album|album"
                    state.set_status(key, "queued_flac")

                    state.prepare_discovery()
                    self.assertEqual(state.unexpanded_artists(), [("Artist", 3)])
                    self.assertIsNone(state.get_tags("Artist"))
                    self.assertEqual(state.status_counts(), {"queued_flac": 1})

                    state.mark_expanded("Artist")
                    state.prepare_discovery()
                    self.assertEqual(state.unexpanded_artists(), [])
                finally:
                    state.conn.close()

    def test_deferred_artist_is_available_again_after_retry_delay(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(librarian, "DATA_DIR", Path(tmp)), \
                    mock.patch.object(librarian, "STATE_DB", Path(tmp) / "state.db"):
                state = librarian.State()
                try:
                    state.upsert_artist("Artist", 3)
                    with mock.patch.object(librarian.time, "time", return_value=1000):
                        state.defer_artist("Artist")
                        self.assertEqual(state.unexpanded_artists(), [])
                    with mock.patch.object(librarian.time, "time", return_value=4600):
                        self.assertEqual(state.unexpanded_artists(), [("Artist", 3)])
                finally:
                    state.conn.close()


if __name__ == "__main__":
    unittest.main()
