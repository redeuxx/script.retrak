# -*- coding: utf-8 -*-
"""Runs the client, sync, scrobbler, and service against a fake ReTrak server"""

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import mock
import pytest

for name in ("xbmc", "xbmcaddon", "xbmcgui", "xbmcvfs"):
    sys.modules.setdefault(name, mock.Mock())
sys.modules["xbmcvfs"].translatePath.return_value = tempfile.mkdtemp()
for module, base in (
    ("xbmc", "Monitor"),
    ("xbmc", "Player"),
    ("xbmcgui", "WindowXMLDialog"),
):
    setattr(sys.modules[module], base, type(base, (), {}))
# plain attributes, monkeypatch can not restore the generated ones of a mock
for name in ("executeJSONRPC", "getCondVisibility", "getInfoLabel", "PlayList"):
    setattr(sys.modules["xbmc"], name, None)

from resources.lib import globals as addon_globals  # noqa: E402
from resources.lib import (  # noqa: E402
    kodiUtilities,
    rating,
    retrakapi,
    scrobbler,
    script,
    service,
    sync,
)

KEY = "dnt_test"


class FakeServer:
    """Answers from a dict of (method, path), and keeps the requests"""

    def __init__(self):
        self.routes = {}
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def handle_request(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                path = self.path.split("?")[0]
                fake.requests.append((self.command, self.path, body, self.headers))
                answer = fake.routes.get((self.command, path), (404, {}))
                if isinstance(answer, list) and answer and isinstance(answer[0], tuple):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if not isinstance(answer, tuple):
                    answer = (200, answer)
                status, data = answer[:2]
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                for key, value in (answer[2] if len(answer) > 2 else {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_DELETE = handle_request

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, args=(0.01,))
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.thread.join()
        self.httpd.server_close()

    def sent(self, method, path):
        path = "/api" + path
        return [
            r[2] for r in self.requests if r[0] == method and r[1].split("?")[0] == path
        ]


@pytest.fixture
def server():
    fake = FakeServer()
    yield fake
    fake.close()


@pytest.fixture
def settings(monkeypatch, server):
    values = {
        "retrak_url": server.url,
        "retrak_api_key": KEY,
        "scrobble_fallback": "true",
        "scrobble_movie": "true",
        "scrobble_episode": "true",
    }
    addon = mock.Mock()
    addon.getSetting.side_effect = lambda key: values.get(key, "")
    addon.setSetting.side_effect = values.__setitem__
    addon.getLocalizedString.side_effect = {
        32089: "%i of %i", 32108: "%i of %i", 32097: "%i of %i",
        32063: "%i", 32085: "%i", 32064: "%i", 32087: "%i", 32065: "%i", 32090: "%i",
        32076: "%i", 32092: "%i", 32067: "%i", 32105: "%i", 32111: "%i", 32112: "%i",
        32070: "%i", 32072: "%i", 32109: "%i", 32115: "%i %s",
        32130: "%i of %i", 32131: "%i", 32174: "%i of %i", 32175: "%i", 32182: "%i",
        32177: "%i of %i", 32178: "%i",
    }.get  # fmt: skip
    monkeypatch.setattr(kodiUtilities, "__addon__", addon)
    return values


@pytest.fixture
def kodi(monkeypatch):
    """Answers JSON-RPC requests from a dict of methods, and keeps the requests"""
    calls = []
    results = {"Settings.GetSettingValue": {"value": None}}

    def execute(raw):
        def answer(request):
            calls.append((request["method"], request.get("params")))
            result = results.get(request["method"], "OK")
            return {"id": 0, "result": result(request) if callable(result) else result}

        request = json.loads(raw)
        if isinstance(request, list):
            return json.dumps([answer(r) for r in request])
        return json.dumps(answer(request))

    monkeypatch.setattr(kodiUtilities.xbmc, "executeJSONRPC", execute)
    results["calls"] = calls
    return results


@pytest.fixture
def notified(monkeypatch):
    messages = []

    def notification(header, message, *args):
        messages.append((header, message))

    monkeypatch.setattr(kodiUtilities, "notification", notification)
    monkeypatch.setattr(retrakapi, "notification", notification)
    return messages


@pytest.fixture
def waits(monkeypatch):
    delays = []

    class Monitor:
        def waitForAbort(self, delay):
            delays.append(delay)
            return False

    monkeypatch.setattr(retrakapi.xbmc, "Monitor", Monitor)
    return delays


@pytest.fixture
def api(settings, kodi, notified, waits, monkeypatch):
    client = retrakapi.ReTrakAPI()
    monkeypatch.setattr(addon_globals, "retrakapi", client)
    return client


# CLIENT


@pytest.mark.parametrize(
    "url, expected",
    [
        ("", "https://retrak.tv/api"),
        ("https://example.org/", "https://example.org/api"),
        ("https://example.org/api/", "https://example.org/api"),
        ("example.org", "https://example.org/api"),
        ("http://192.0.2.1:8000", "http://192.0.2.1:8000/api"),
    ],
)
def test_base_url(url, expected):
    assert retrakapi.buildBaseUrl(url) == expected


@pytest.mark.parametrize(
    "url", ["ftp://example.org", "file:///etc", "https://", "https://a/?b"]
)
def test_base_url_invalid(url):
    with pytest.raises(ValueError):
        retrakapi.buildBaseUrl(url)


def test_sends_key(api, server):
    server.routes["GET", "/api/x"] = {"a": 1}
    assert api.request("GET", "/x") == {"a": 1}
    assert server.requests[0][3]["Authorization"] == "Bearer " + KEY


def test_never_follows_redirects(api, server):
    target = FakeServer()
    try:
        server.routes["GET", "/api/x"] = (302, {}, {"Location": target.url + "/api/x"})
        with pytest.raises(retrakapi.ReTrakError):
            api.request("GET", "/x")
        assert target.requests == []
    finally:
        target.close()


def test_retries_reads_but_not_plays(api, server, waits):
    server.routes["GET", "/api/x"] = [(502, {}), (200, [1])]
    server.routes["POST", "/api/history"] = (502, {})
    assert api.request("GET", "/x") == [1]
    assert waits == [retrakapi.RETRY_DELAY]
    with pytest.raises(retrakapi.ReTrakError):
        api.request("POST", "/history", {})
    assert len(server.sent("POST", "/history")) == 1


def test_waits_for_rate_limit(api, server, waits):
    server.routes["GET", "/api/x"] = [(429, {}, {"Retry-After": "7"}), (200, [])]
    assert api.request("GET", "/x") == []
    assert waits == [7]


def test_no_request_without_key(settings, kodi, notified, server):
    settings["retrak_api_key"] = ""
    client = retrakapi.ReTrakAPI()
    assert len(notified) == 1
    # reminded once a day only
    client = retrakapi.ReTrakAPI()
    assert len(notified) == 1
    with pytest.raises(retrakapi.ReTrakError):
        client.request("GET", "/x")
    assert server.requests == []


def test_proxy_credentials_are_encoded(settings, kodi):
    settings.update(
        proxy_override="true",
        proxy_uri="http://proxy",
        proxy_port="8080",
        proxy_user="a@b",
        proxy_passwd="c:/d",
    )
    assert kodiUtilities.checkAndConfigureProxy() == "http://a%40b:c%3A%2Fd@proxy:8080"


def test_clean_ids():
    ids = {"tmdb": "12", "tvdb": "x", "imdb": "tt1", "other": 5}
    assert retrakapi.cleanIds(ids) == {"tmdb": 12, "imdb": "tt1"}
    assert retrakapi.cleanIds({"tmdb": "", "imdb": "nm1", "tvdb": 0}) == {}


def test_collection_never_sends_shows_without_episodes(api, server):
    server.routes["POST", "/api/sync/collection/remove"] = {}
    api.removeFromCollection(
        {
            "shows": [
                {
                    "title": "A",
                    "ids": {"tmdb": 1},
                    "seasons": [{"number": 1, "episodes": []}],
                }
            ]
        }
    )
    assert server.sent("POST", "/sync/collection/remove") == [
        {"movies": [], "shows": []}
    ]


def test_partial_answer_is_an_error(api, server):
    for answer in ({}, (200, b"<html>"), (200, b"")):
        server.routes["GET", "/api/sync/collection/movies"] = answer
        with pytest.raises(retrakapi.ReTrakError):
            api.getMovies()


# SYNC


def kodi_movie(movieid, tmdb, playcount=0, lastplayed=""):
    return {
        "movieid": movieid,
        "label": "M%d" % tmdb,
        "title": "M%d" % tmdb,
        "year": 2000,
        "uniqueid": {"tmdb": str(tmdb)},
        "playcount": playcount,
        "lastplayed": lastplayed,
        "dateadded": "2020-01-01 10:00:00",
        "file": "/m/%d.mkv" % tmdb,
        "runtime": 6000,
        "userrating": 0,
    }


def server_movie(tmdb, **state):
    media = {"title": "M%d" % tmdb, "year": 2000, "ids": {"tmdb": tmdb}}
    return dict(state, movie=media)


def run_sync(api, library):
    sync.Sync(show_progress=True, run_silent=True, library=library, api=api).sync()


def test_sync_movies(api, server, settings, kodi):
    for key in (
        "add_movies_to_retrak",
        "clean_retrak_movies",
        "retrak_movie_playcount",
        "kodi_movie_playcount",
    ):
        settings[key] = "true"
    kodi["VideoLibrary.GetMovies"] = {
        "movies": [
            kodi_movie(1, 11),
            kodi_movie(2, 12, 1, "2020-02-02 10:00:00"),
            kodi_movie(3, 13),
        ]
    }
    server.routes.update(
        {
            ("GET", "/api/sync/collection/movies"): [
                server_movie(13, collected_at="2020-01-01T00:00:00Z"),
                server_movie(99, collected_at="2020-01-01T00:00:00Z"),
            ],
            ("GET", "/api/sync/watched/movies"): [
                server_movie(13, plays=2, last_watched_at="2020-01-01T00:00:00Z")
            ],
            ("GET", "/api/movies/tmdb/12"): {"id": 120, "title": "M12", "tmdb_id": 12},
            ("POST", "/api/sync/collection"): {},
            ("POST", "/api/sync/collection/remove"): {},
            ("POST", "/api/history"): (201, {}),
        }
    )
    run_sync(api, "movies")

    (added,) = server.sent("POST", "/sync/collection")
    assert [m["ids"] for m in added["movies"]] == [{"tmdb": 11}, {"tmdb": 12}]
    (removed,) = server.sent("POST", "/sync/collection/remove")
    assert [m["ids"] for m in removed["movies"]] == [{"tmdb": 99}]
    (play,) = server.sent("POST", "/history")
    assert (play["item_type"], play["item_id"]) == ("movie", 120)
    assert play["watched_at"].startswith("2020-02-0")
    updates = [p for m, p in kodi["calls"] if m == "VideoLibrary.SetMovieDetails"]
    assert [(u["movieid"], u["playcount"]) for u in updates] == [(3, 2)]


def test_failed_read_changes_nothing(api, server, settings, kodi):
    settings["add_movies_to_retrak"] = settings["clean_retrak_movies"] = "true"
    kodi["VideoLibrary.GetMovies"] = {"movies": [kodi_movie(1, 11)]}
    server.routes["GET", "/api/sync/collection/movies"] = [
        server_movie(99, collected_at="x")
    ]
    server.routes["GET", "/api/sync/watched/movies"] = (500, {})
    run_sync(api, "movies")
    assert [r for r in server.requests if r[0] != "GET"] == []


def test_sync_episodes(api, server, settings, kodi):
    for key in (
        "add_episodes_to_retrak",
        "clean_retrak_episodes",
        "retrak_episode_playcount",
        "kodi_episode_playcount",
    ):
        settings[key] = "true"
    kodi["VideoLibrary.GetTVShows"] = {
        "tvshows": [
            {"tvshowid": 5, "label": "S", "title": "S", "year": 2001,
             "uniqueid": {"tmdb": "7"}, "userrating": 0}
        ]
    }  # fmt: skip

    def episode(number, playcount):
        return {
            "episodeid": 50 + number, "label": "E", "season": 1, "episode": number,
            "playcount": playcount, "uniqueid": {"tmdb": str(700 + number)}, "file": "/s/%d" % number,
            "lastplayed": "", "dateadded": "2020-01-01 10:00:00", "runtime": 60, "userrating": 0,
        }  # fmt: skip

    kodi["VideoLibrary.GetEpisodes"] = {"episodes": [episode(1, 0), episode(2, 1)]}
    show = {"title": "S", "year": 2001, "ids": {"tmdb": 7}}

    def seasons(*episodes):
        return [{"number": 1, "episodes": list(episodes)}]

    date = "2020-01-01T00:00:00Z"
    server.routes.update(
        {
            ("GET", "/api/sync/collection/shows"): [
                {"show": show, "seasons": seasons(
                    {"number": 1, "collected_at": date}, {"number": 9, "collected_at": date})}
            ],
            ("GET", "/api/sync/watched/shows"): [
                {"show": show, "seasons": seasons({"number": 1, "plays": 3, "last_watched_at": date})}
            ],
            ("GET", "/api/shows/tmdb/7"): {"id": 70, "title": "S", "tmdb_id": 7},
            ("GET", "/api/shows/70/seasons/1/episodes"): [
                {"id": 701, "number": 1, "title": "a", "watched": True},
                {"id": 702, "number": 2, "title": "b", "watched": False},
            ],
            ("POST", "/api/sync/collection"): {},
            ("POST", "/api/sync/collection/remove"): {},
            ("POST", "/api/history"): (201, {}),
        }
    )  # fmt: skip
    run_sync(api, "episodes")

    def numbers(body):
        return [e["number"] for s in body["shows"][0]["seasons"] for e in s["episodes"]]

    (added,) = server.sent("POST", "/sync/collection")
    assert numbers(added) == [2]
    assert added["shows"][0]["seasons"][0]["episodes"][0]["ids"] == {"tmdb": 702}
    (removed,) = server.sent("POST", "/sync/collection/remove")
    assert numbers(removed) == [9]
    assert server.sent("POST", "/history") == [{"item_type": "episode", "item_id": 702}]
    updates = [p for m, p in kodi["calls"] if m == "VideoLibrary.SetEpisodeDetails"]
    assert [(u["episodeid"], u["playcount"]) for u in updates] == [(51, 3)]


@pytest.fixture
def ordered(api, server, settings, kodi):
    """A show with the TMDB episode ids 801 and 802 in season 1, and 803 in
    season 2. Returns a function to run a sync with (number, id, playcount) of
    the episodes in Kodi, all in season 1, and the ids of the collected ones."""
    slots = {801: (1, 1), 802: (1, 2), 803: (2, 1)}
    settings.update(retrak_episode_playcount="true", kodi_episode_playcount="true")
    kodi["VideoLibrary.GetTVShows"] = lambda request: {
        "tvshows": [
            {"tvshowid": 5, "label": "S", "title": "S", "year": 2001,
             "uniqueid": {"tmdb": "7"}, "userrating": 0}
        ]
    }  # fmt: skip
    show = {"title": "S", "year": 2001, "ids": {"tmdb": 7}}
    date = "2020-01-01T00:00:00Z"
    server.routes.update(
        {
            ("GET", "/api/shows/tmdb/7"): {"id": 70, "title": "S", "tmdb_id": 7},
            ("GET", "/api/shows/70/seasons"): [{"number": 1}, {"number": 2}],
            ("POST", "/api/sync/collection"): {},
            ("POST", "/api/sync/collection/remove"): {},
            ("POST", "/api/history"): (201, {}),
        }
    )

    def listed(tmdbs, **state):
        seasons = {}
        for tmdb in tmdbs:
            season, number = slots[tmdb]
            episode = dict(state, number=number, ids={"tmdb": tmdb})
            seasons.setdefault(season, []).append(episode)
        seasons = [{"number": n, "episodes": e} for n, e in seasons.items()]
        return [{"show": show, "seasons": seasons}] if seasons else []

    def run(episodes, *collected, watched=()):
        server.requests.clear()
        kodi["calls"].clear()
        api._seasons.clear()
        kodi["VideoLibrary.GetEpisodes"] = lambda request: {
            "episodes": [
                {"episodeid": 50 + number, "label": "E", "season": 1, "episode": number,
                 "playcount": plays, "uniqueid": {"tmdb": str(tmdb)}, "file": "/s/1",
                 "lastplayed": "", "dateadded": "2020-01-01 10:00:00", "runtime": 60,
                 "userrating": 0}
                for number, tmdb, plays in episodes
            ]
        }  # fmt: skip
        lists = [(200, listed(ids, collected_at=date)) for ids in collected]
        server.routes["GET", "/api/sync/collection/shows"] = lists
        server.routes["GET", "/api/sync/watched/shows"] = listed(
            watched, plays=1, last_watched_at=date
        )
        for season in (1, 2):
            server.routes["GET", "/api/shows/70/seasons/%d/episodes" % season] = [
                {"id": tmdb, "number": n, "tmdb_id": tmdb, "watched": tmdb in watched}
                for tmdb, (s, n) in slots.items()
                if s == season
            ]
        run_sync(api, "episodes")
        updates = [p for m, p in kodi["calls"] if m == "VideoLibrary.SetEpisodeDetails"]
        return {
            "added": server.sent("POST", "/sync/collection"),
            "removed": server.sent("POST", "/sync/collection/remove"),
            "plays": [body["item_id"] for body in server.sent("POST", "/history")],
            "kodi": [update["episodeid"] for update in updates],
        }

    return run


SWAPPED = [(1, 802, 1), (2, 801, 0)]


def test_another_order_is_not_removed_and_added_again(ordered, settings):
    settings.update(add_episodes_to_retrak="true", clean_retrak_episodes="true")
    # the list is complete after the upload
    result = ordered(SWAPPED, [801], [801, 802])
    (added,) = result["added"]
    (episode,) = added["shows"][0]["seasons"][0]["episodes"]
    assert episode["ids"] == {"tmdb": 802}
    assert (result["removed"], result["plays"]) == ([], [802])

    result = ordered(SWAPPED, [801, 802], watched=[802])
    assert result == {"added": [], "removed": [], "plays": [], "kodi": []}


def test_another_order_without_collection(ordered):
    """ReTrak lists nothing yet, only its catalog tells the order"""
    assert ordered(SWAPPED, [])["plays"] == [802]
    result = ordered(SWAPPED, [], watched=[802])
    assert (result["plays"], result["kodi"]) == ([], [])


def test_absolute_order(ordered):
    assert ordered([(3, 803, 1)], [])["plays"] == [803]


def test_same_number_of_another_episode(ordered, settings):
    settings.update(add_episodes_to_retrak="true", clean_retrak_episodes="true")
    result = ordered([(1, 802, 0)], [801], [801, 802], watched=[801])
    (added,) = result["added"]
    (episode,) = added["shows"][0]["seasons"][0]["episodes"]
    assert (episode["number"], episode["ids"]) == (2, {"tmdb": 802})
    # an id may belong to several episodes, so only the number is sent
    (removed,) = result["removed"]
    assert removed["shows"][0]["seasons"] == [
        {"number": 1, "episodes": [{"number": 1, "collected_at": mock.ANY}]}
    ]
    assert result["kodi"] == []


def test_unavailable_catalog_skips_only_the_show(ordered, server, settings, waits):
    settings.update(add_episodes_to_retrak="true", clean_retrak_episodes="true")
    result = ordered([(1, 802, 1), (2, 801, 0)], [801], watched=[801])
    assert result["added"]
    server.routes["GET", "/api/shows/70/seasons"] = (503, {})
    result = ordered([(1, 802, 1)], [801], watched=[801])
    assert result == {"added": [], "removed": [], "plays": [], "kodi": []}


def test_unavailable_catalog_does_not_stop_the_other_plays(api, server, waits):
    def show(tmdb, episode):
        seasons = [{"number": 1, "episodes": [{"number": 1, "ids": {"tmdb": episode}}]}]
        return {"title": "S", "ids": {"tmdb": tmdb}, "seasons": seasons}

    for tmdb in (7, 8):
        server.routes["GET", "/api/shows/tmdb/%d" % tmdb] = {"id": tmdb * 10}
        server.routes["GET", "/api/shows/%d/seasons/1/episodes" % (tmdb * 10)] = [
            {"id": tmdb * 100, "number": 1, "tmdb_id": tmdb * 100, "watched": False}
        ]
    server.routes["GET", "/api/shows/70/seasons"] = (503, {})
    server.routes["POST", "/api/history"] = (201, {})
    assert api.addShowsToHistory([show(7, 999), show(8, 800)]) == 1
    assert [body["item_id"] for body in server.sent("POST", "/history")] == [800]


def test_rating_and_resume_point_of_another_order(ordered, server, settings, kodi):
    settings.update(retrak_sync_ratings="true", retrak_episode_playback="true")
    settings["retrak_episode_playcount"] = "false"
    show = {"title": "S", "year": 2001, "ids": {"tmdb": 7}}
    server.routes["GET", "/api/shows/70"] = {"id": 70, "title": "S", "tmdb_id": 7}
    server.routes["GET", "/api/sync/playback/episodes"] = [
        {"show": show, "progress": 50,
         "episode": {"season": 1, "number": 2, "ids": {"tmdb": 802}}}
    ]  # fmt: skip
    server.routes["GET", "/api/ratings"] = [
        {"rating": 9, "item": {"tmdb_id": 802, "title": "b", "show_id": 70,
                               "season_number": 1, "number": 2}}
    ]  # fmt: skip
    ordered(SWAPPED, [])
    updates = [p for m, p in kodi["calls"] if m == "VideoLibrary.SetEpisodeDetails"]
    assert [u["episodeid"] for u in updates] == [51, 51]
    assert updates[0]["resume"]["position"] == 30
    assert updates[1]["userrating"] == 9


def test_outdated_id_keeps_its_number(ordered, settings):
    settings.update(add_episodes_to_retrak="true", clean_retrak_episodes="true")
    result = ordered([(1, 999, 1)], [801])
    assert result == {"added": [], "removed": [], "plays": [801], "kodi": []}


def test_disabled_sync_does_not_close_a_missing_dialog(api, monkeypatch):
    progress = mock.Mock()
    monkeypatch.setattr(sync, "progress", progress)
    sync.Sync(show_progress=True, api=api).sync()
    assert not progress.close.called


def test_one_play_for_several_versions_of_a_movie(api, server):
    server.routes["GET", "/api/movies/tmdb/12"] = {
        "id": 120,
        "title": "M",
        "tmdb_id": 12,
    }
    server.routes["POST", "/api/history"] = (201, {})
    assert api.addMoviesToHistory([{"ids": {"tmdb": "12"}}, {"ids": {"tmdb": 12}}]) == 1
    assert len(server.sent("POST", "/history")) == 1


def test_rejected_play_does_not_stop_the_others(api, server):
    for number in (1, 2):
        server.routes["GET", "/api/movies/tmdb/%d" % number] = {
            "id": number,
            "title": "M",
        }
    server.routes["POST", "/api/history"] = [(422, {}), (201, {})]
    assert api.addMoviesToHistory([{"ids": {"tmdb": 1}}, {"ids": {"tmdb": 2}}]) == 1


def test_other_ids_are_found_in_the_library(api, server):
    show = {"title": "Original title", "ids": {"tmdb": 7, "tvdb": "77", "imdb": "tt7"}}
    server.routes.update(
        {
            ("GET", "/api/sync/collection/shows"): [{"show": show, "seasons": []}],
            ("GET", "/api/sync/watched/shows"): [],
            ("GET", "/api/shows/tmdb/7"): {"id": 70, "title": "Original title"},
        }
    )
    for ids in ({"tvdb": "77"}, {"imdb": "tt7"}):
        assert (
            api.getSummary("show", {"title": "Translated", "ids": ids})["item_id"] == 70
        )
    assert len(server.sent("GET", "/sync/collection/shows")) == 1


def test_playback_that_just_started_is_ignored(api, server):
    server.routes["GET", "/api/sync/playback/movies"] = [
        dict(server_movie(1), progress=0.0),
        dict(server_movie(2), progress=5.0),
    ]
    assert [m["title"] for m in api.getMoviePlaybackProgress()] == ["M2"]


# SCROBBLER


@pytest.fixture
def player(monkeypatch):
    state = mock.Mock(time=600.0, total=1000.0)

    class Player:
        def isPlayingVideo(self):
            return True

        def getTime(self):
            return state.time

        def getTotalTime(self):
            return state.total

        def getPlayingFile(self):
            return "/m/1.mkv"

    monkeypatch.setattr(scrobbler.xbmc, "Player", Player)
    monkeypatch.setattr(scrobbler.xbmc, "PlayList", mock.Mock())
    monkeypatch.setattr(scrobbler.xbmc, "getCondVisibility", lambda name: False)
    return state


@pytest.fixture
def rated(monkeypatch):
    calls = []
    monkeypatch.setattr(scrobbler, "ratingCheck", lambda *args: calls.append(args))
    return calls


def test_scrobble_movie(api, server, settings, kodi, player, rated):
    settings["rate_movie"] = "true"
    kodi["VideoLibrary.GetMovieDetails"] = {"moviedetails": kodi_movie(1, 11)}
    server.routes.update(
        {
            ("POST", "/api/scrobble/start"): (
                201,
                {"item_type": "movie", "item_id": 110},
            ),
            ("POST", "/api/scrobble/stop"): (
                201,
                {"item_type": "movie", "item_id": 110},
            ),
            ("GET", "/api/movies/110"): {"id": 110, "title": "M11", "year": 2000},
            ("GET", "/api/ratings/movie/110"): {"rating": 8},
        }
    )
    s = scrobbler.Scrobbler(api)
    s.playbackStarted({"type": "movie", "id": 1})
    assert server.sent("POST", "/scrobble/start") == [
        {"movie": {"ids": {"tmdb": 11}}, "progress": 60.0}
    ]
    player.time = 1100.0
    s.transitionCheck()
    s.playbackEnded()
    assert server.sent("POST", "/scrobble/stop")[0]["progress"] == 100.0
    ((media_type, (item,), _, _),) = rated
    assert media_type == "movie"
    assert (item["item_id"], item["user_rating"], item["movieid"]) == (110, 8, 1)
    assert not s.isPlaying


def test_multi_part_episode(api, server, settings, kodi, player, rated):
    def details(request):
        number = request["params"]["episodeid"]
        return {
            "episodedetails": {
                "episodeid": number, "label": "E", "showtitle": "S", "season": 1,
                "episode": number, "tvshowid": 5, "uniqueid": {}, "file": "/s", "playcount": 0,
            }
        }  # fmt: skip

    kodi["VideoLibrary.GetEpisodeDetails"] = details
    kodi["VideoLibrary.GetTVShowDetails"] = {
        "tvshowdetails": {"label": "S", "year": 2001, "uniqueid": {"tmdb": "7"}}
    }
    for status in ("start", "stop"):
        server.routes["POST", "/api/scrobble/" + status] = (201, {"item_id": 1})
    player.time = 250.0
    s = scrobbler.Scrobbler(api)
    data = {
        "type": "episode",
        "id": 1,
        "multi_episode_data": [1, 2],
        "multi_episode_count": 2,
    }
    s.playbackStarted(data)
    for player.time in (450.0, 750.0):
        s.transitionCheck()
    # going back does not complete the first part
    for player.time in (100.0, 600.0):
        s.transitionCheck(isSeek=True)
    s.playbackEnded()
    sent = [
        (status, body["episode"]["number"], body["progress"])
        for status in ("start", "stop")
        for body in server.sent("POST", "/scrobble/" + status)
    ]
    assert sent == [
        ("start", 1, 50.0),
        ("start", 2, 50.0),
        ("start", 1, 20.0),
        ("start", 2, 20.0),
        ("stop", 1, 90.0),
        ("stop", 2, 50.0),
        ("stop", 1, 20.0),
        ("stop", 2, 20.0),
    ]


@pytest.fixture
def live(monkeypatch, player, kodi):
    """Live TV, the labels are those of the current programme"""
    labels = {}
    monkeypatch.setattr(scrobbler.xbmc, "getCondVisibility", lambda name: True)
    monkeypatch.setattr(
        scrobbler.xbmc, "getInfoLabel", lambda name: labels.get(name, "")
    )
    monkeypatch.setattr(
        kodiUtilities,
        "getInfoLabelDetails",
        lambda result: ("episode", dict(labels["video"], action="started")),
    )
    kodi["Player.GetActivePlayers"] = [{"playerid": 1}]

    def tune(title, elapsed):
        labels["PVR.EpgEventElapsedTime(hh:mm:ss)"] = elapsed
        labels["PVR.EpgEventDuration(hh:mm:ss)"] = "00:50:00"
        labels["video"] = {
            "type": "episode", "showtitle": "S", "title": title, "season": 1,
            "episode": 1, "video_ids": {"tmdb": 7},
        }  # fmt: skip
        return dict(labels["video"])

    return tune


@pytest.mark.parametrize("late", [False, True])
def test_live_programme_ends(api, server, live, monkeypatch, late):
    calls = []
    monkeypatch.setattr(
        api,
        "scrobble",
        lambda kind, media, percent, status, show: (
            calls.append((status, media["title"], percent)) or {}
        ),
    )
    s = scrobbler.Scrobbler(api)
    s.playbackStarted(live("One", "00:25:00"))
    s.transitionCheck()
    live("One", "00:49:00")
    s.transitionCheck()
    if late:
        live("One", "00:00:29")
        s.transitionCheck()
    live("Two", "00:00:30")
    s.transitionCheck()
    assert calls == [
        ("start", "One", 50.0),
        ("stop", "One", 98.0),
        ("start", "Two", 1.0),
    ]


@pytest.mark.parametrize("ticks", [0, 2])
def test_wrong_live_episode_is_not_recorded(api, server, live, monkeypatch, ticks):
    calls = []

    def scrobble(kind, media, percent, status, show):
        calls.append((status, percent))
        return {"episode": {"title": "Something else entirely"}}

    monkeypatch.setattr(api, "scrobble", scrobble)
    s = scrobbler.Scrobbler(api)
    s.playbackStarted(live("Pilot", "00:45:00"))
    for _ in range(ticks):
        s.transitionCheck()
    s.playbackEnded()
    assert calls == [("start", 90.0), ("stop", 0.0)]


def test_scrobble_by_title(api, server, player):
    server.routes["GET", "/api/search"] = {
        "results": [
            {"media_type": "movie", "tmdb_id": 1, "title": "Other", "year": 2000},
            {"media_type": "movie", "tmdb_id": 2, "title": "Name", "year": 1990},
            {"media_type": "movie", "tmdb_id": 3, "title": "name", "year": 2000},
        ]
    }
    server.routes["POST", "/api/scrobble/start"] = (201, {"item_id": 30})
    assert api.scrobble(
        "movie", {"title": "Name", "year": 2000, "ids": {}}, -5, "start"
    )
    assert server.sent("POST", "/scrobble/start") == [
        {"movie": {"ids": {"tmdb": 3}}, "progress": 0.0}
    ]


def test_scrobbler_recovers_from_errors(api, player, monkeypatch, rated):
    s = scrobbler.Scrobbler(api)
    s.playbackStarted({"type": "movie", "title": "A", "year": 2000})
    monkeypatch.setattr(api, "scrobble", mock.Mock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        s.playbackEnded()
    assert not s.isPlaying


# RATING


@pytest.mark.parametrize(
    "current, kwargs, expected",
    [
        (0, {"rating": 7}, [("POST", 7)]),
        (7, {"rating": 7}, []),
        (0, {"unrate": True}, []),
        (5, {"unrate": True}, [("DELETE", None)]),
    ],
)
def test_rate(api, server, settings, kodi, current, kwargs, expected):
    settings["rate_rerate"] = "true"
    server.routes["POST", "/api/ratings"] = (201, {})
    server.routes["DELETE", "/api/ratings/movie/4"] = (204, b"")
    item = {"item_id": 4, "user_rating": current, "title": "A", "year": 1, "movieid": 9}
    rating.rateMedia("movie", [{"title": "not loaded"}, item], **kwargs)
    sent = [(r[0], (r[2] or {}).get("rating")) for r in server.requests]
    assert sent == expected
    updates = [p for m, p in kodi["calls"] if m == "VideoLibrary.SetMovieDetails"]
    assert updates == [{"movieid": 9, "userrating": kwargs.get("rating", 0)}] * len(
        expected
    )


# SERVICE


def test_mark_show_watched(api, server, notified):
    server.routes.update(
        {
            ("GET", "/api/shows/tmdb/7"): {"id": 70, "title": "S", "tmdb_id": 7},
            ("GET", "/api/shows/70/seasons/1/episodes"): [
                {"id": 701, "number": 1, "watched": True},
                {"id": 702, "number": 2, "watched": False},
            ],
            ("POST", "/api/history"): (201, {}),
        }
    )
    data = {
        "media_type": "show",
        "ids": {"tmdb": "7"},
        "title": "S",
        "seasons": {"1": [1, 2]},
    }
    service.ReTrakService().doMarkWatched(data)
    assert server.sent("POST", "/history") == [{"item_type": "episode", "item_id": 702}]
    assert notified[-1][1] == "1 S"


def test_season_to_watchlist(api, server):
    server.routes.update(
        {
            ("GET", "/api/shows/tmdb/7"): {"id": 70, "title": "S", "tmdb_id": 7},
            ("GET", "/api/shows/70/seasons"): [{"id": 71, "number": 1}],
            ("POST", "/api/watchlist"): (201, {}),
        }
    )
    data = {"media_type": "season", "ids": {"tmdb": "7"}, "title": "S", "season": 1}
    service.ReTrakService().doAddToWatchlist(data)
    assert server.sent("POST", "/watchlist") == [{"item_type": "season", "item_id": 71}]


def test_one_sync_at_a_time(api, notified):
    s = service.ReTrakService()
    s.syncThread = mock.Mock()
    s.syncThread.is_alive.return_value = True
    running = s.syncThread
    s.doSync()
    assert notified == []
    s.doSync(manual=True)
    assert len(notified) == 1
    assert s.syncThread is running


def test_new_settings_reach_the_scrobbler(api, settings, kodi):
    s = service.ReTrakService()
    s.scrobbler = scrobbler.Scrobbler(api)
    settings["retrak_api_key"] = "dnt_other"
    s._dispatch({"action": "settingsChanged"})
    assert s.scrobbler.retrakapi is addon_globals.retrakapi
    assert s.scrobbler.retrakapi._api_key == "dnt_other"


# SCRIPT


@pytest.mark.parametrize("argv", [["x"], ["x", "library=movies"]])
def test_script_defaults_to_sync(api, monkeypatch, argv):
    queue = mock.Mock()
    monkeypatch.setattr(script.sqlitequeue, "SqliteQueue", lambda: queue)
    monkeypatch.setattr(sys, "argv", argv)
    script.run()
    assert queue.append.call_args[0][0]["action"] == "manualSync"


def test_script_marks_season_watched(api, kodi, monkeypatch):
    queue = mock.Mock()
    monkeypatch.setattr(script.sqlitequeue, "SqliteQueue", lambda: queue)
    monkeypatch.setattr(sys, "argv", ["x", "action=togglewatched"])
    labels = {"ListItem.DBTYPE": "season", "ListItem.DBID": "3"}
    monkeypatch.setattr(kodiUtilities.xbmc, "getInfoLabel", labels.get)
    kodi["VideoLibrary.GetSeasonDetails"] = {
        "seasondetails": {"tvshowid": 5, "season": 2}
    }
    kodi["VideoLibrary.GetTVShowDetails"] = {
        "tvshowdetails": {"title": "S", "year": 2001, "uniqueid": {"tmdb": "7"}}
    }
    kodi["VideoLibrary.GetEpisodes"] = {
        "episodes": [
            {"season": 2, "episode": 1, "playcount": 1},
            {"season": 2, "episode": 2, "playcount": 0},
        ]
    }
    script.run()
    sent = queue.append.call_args[0][0]
    assert (sent["action"], sent["season"], sent["episodes"]) == ("markWatched", 2, [2])
    assert sent["ids"] == {"tmdb": "7"}
