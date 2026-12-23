# -*- coding: utf-8 -*-
"""Client for the ReTrak HTTP API"""

import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException
from json import dumps, loads
from typing import Any, Callable, Dict, List, Optional, Tuple

import xbmc
import xbmcaddon

from resources.lib.kodiUtilities import (
    checkAndConfigureProxy,
    getSetting,
    getSettingAsBool,
    getSettingAsInt,
    getString,
    notification,
    setSetting,
)
from resources.lib.utilities import MediaIndex, isOtherEpisode, useNumbersOf

__addon__ = xbmcaddon.Addon("script.retrak")
__addonversion__ = __addon__.getAddonInfo("version")

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://retrak.tv"
MAX_TRIES = 3
RETRY_DELAY = 5
RATE_LIMIT_DELAY = 30
MAX_RETRY_AFTER = 60
PAGE_SIZE = 1000
REMINDER_INTERVAL = 24 * 60 * 60

# These record a play every time they are processed, so a request that may have
# reached the server is never sent again.
NOT_REPEATABLE = ("/history", "/scrobble/stop")

# The server does not know an item, or refuses its data. This only concerns the
# item, the others can still be sent.
ITEM_ERRORS = (404, 422)

LIBRARY_MAX_AGE = 5 * 60


class ReTrakError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats the Authorization header on redirects, even to another
    host or from https to http, so a redirect is reported as an error instead."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def buildBaseUrl(url: str) -> str:
    """Validate the configured server address and return its API root"""
    url = url.strip() or DEFAULT_URL
    if "://" not in url:
        url = "https://" + url
    url = url.rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not an http(s) address")
    if parts.query or parts.fragment:
        raise ValueError("unexpected query or fragment")
    return url if url.endswith("/api") else url + "/api"


def cleanIds(ids: Optional[Dict]) -> Dict:
    """Keep only well-formed ids that the server can look up"""
    result = {}
    for key in ("tmdb", "tvdb"):
        value = str((ids or {}).get(key) or "")
        if value.isascii() and value.isdigit() and int(value) > 0:
            result[key] = int(value)
    imdb = str((ids or {}).get("imdb") or "")
    if imdb.startswith("tt"):
        result["imdb"] = imdb
    return result


def _retryAfter(headers: Any) -> Optional[int]:
    value = str((headers or {}).get("Retry-After") or "")
    return int(value) if value.isascii() and value.isdigit() else None


class ReTrakAPI:
    def __init__(self, force: bool = False) -> None:
        logger.debug("Initializing ReTrak API.")
        self._items: Dict[Tuple, Dict] = {}
        self._seasons: Dict[Tuple[int, int], Dict[int, Dict]] = {}
        self._searches: Dict[Tuple, Dict] = {}
        self._libraries: Dict[str, Tuple[float, MediaIndex]] = {}

        self.base_url = ""
        try:
            self.base_url = buildBaseUrl(getSetting("retrak_url"))
        except ValueError as ex:
            logger.error("The configured ReTrak URL is invalid: %s" % ex)
            notification("ReTrak", getString(32192))
        if self.base_url.startswith("http://"):
            logger.warning("ReTrak URL uses http, the API key is sent unencrypted.")

        handlers: List[Any] = [_NoRedirect()]
        proxy_url = checkAndConfigureProxy()
        if proxy_url:
            handlers.append(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
        self._opener = urllib.request.build_opener(*handlers)

        self._api_key = getSetting("retrak_api_key")
        if not self._api_key:
            self._remind(force)

    def _remind(self, force: bool) -> None:
        logger.debug("ReTrak API key not configured.")
        now = int(time.time())
        if force or getSettingAsInt("last_reminder") < now - REMINDER_INTERVAL:
            setSetting("last_reminder", now)
            notification("ReTrak", getString(32193), 6000)

    # HTTP

    def request(
        self,
        method: str,
        path: str,
        body: Optional[Dict] = None,
        params: Optional[Dict] = None,
        timeout: int = 30,
    ) -> Any:
        """Send a request and return the parsed response, or raise ReTrakError"""
        if not self.base_url or not self._api_key:
            raise ReTrakError("The ReTrak URL or API key is not configured")

        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url,
            data=dumps(body).encode("utf-8") if body is not None else None,
            headers={
                "Authorization": "Bearer " + self._api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Kodi script.retrak/%s" % __addonversion__,
            },
            method=method,
        )
        repeatable = path not in NOT_REPEATABLE

        for attempt in range(1, MAX_TRIES + 1):
            delay = RETRY_DELAY
            try:
                with self._opener.open(request, timeout=timeout) as response:
                    raw = response.read()
                return loads(raw.decode("utf-8")) if raw else None
            except urllib.error.HTTPError as ex:
                status = ex.code
                if status == 429:
                    delay = _retryAfter(ex.headers) or RATE_LIMIT_DELAY
                ex.close()
                error = ReTrakError(
                    "%s %s returned HTTP %d" % (method, path, status), status
                )
                retry = status in (429, 503) or (repeatable and status >= 500)
            except urllib.error.URLError as ex:
                # raised while connecting or sending, before a response is read
                error = ReTrakError("%s %s failed: %s" % (method, path, ex.reason))
                retry = repeatable or isinstance(ex.reason, ConnectionRefusedError)
            except (OSError, HTTPException) as ex:
                error = ReTrakError("%s %s failed: %r" % (method, path, ex))
                retry = repeatable
            except ValueError as ex:
                raise ReTrakError(
                    "%s %s returned invalid JSON" % (method, path)
                ) from ex

            if not retry or attempt == MAX_TRIES or delay > MAX_RETRY_AFTER:
                raise error
            logger.debug("%s, trying again in %d seconds" % (error, delay))
            if xbmc.Monitor().waitForAbort(delay):
                raise error

    def _getList(self, path: str, params: Optional[Dict] = None) -> List[Dict]:
        # An unexpected answer must never pass for an empty library, a sync
        # would act on it.
        data = self.request("GET", path, params=params, timeout=90)
        if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
            raise ReTrakError("GET %s returned unexpected data" % path)
        return data

    def _getPages(self, path: str, item_type: str) -> List[Dict]:
        result: List[Dict] = []
        while True:
            page = self._getList(
                path,
                {"item_type": item_type, "limit": PAGE_SIZE, "offset": len(result)},
            )
            result.extend(page)
            if len(page) < PAGE_SIZE:
                return result

    # CATALOG

    def searchIds(
        self, title: str, media_type: str, year: Any = None, exact: bool = True
    ) -> Dict:
        """Find the ids of a movie or show by its title, {} when there is no match"""
        if not title:
            return {}
        key = (media_type, title, str(year or ""), exact)
        if key not in self._searches:
            data = self.request(
                "GET",
                "/search",
                params={"q": title[:200], "source": "tmdb", "media_type": media_type},
            )
            results = [
                r
                for r in (data or {}).get("results", [])
                if r.get("tmdb_id")
                and r.get("media_type") == media_type
                and (not exact or r["title"].casefold() == title.casefold())
            ]
            if str(year or "").isdigit():
                close = [
                    r
                    for r in results
                    if r.get("year") and abs(r["year"] - int(year)) <= 1
                ]
                # the year known for an episode can be that of the episode
                # itself, so it only decides between shows
                results = close if media_type == "movie" else close or results
            if not results:
                return {}
            self._searches[key] = {"tmdb": results[0]["tmdb_id"]}
        return dict(self._searches[key])

    def _searchMedia(
        self, media_type: str, media: Dict, secondary: bool = False
    ) -> Dict:
        title = media.get("title") or ""
        ids = {}
        if getSettingAsBool("scrobble_fallback"):
            ids = self.searchIds(title, media_type, media.get("year"))
        if not ids and secondary and getSettingAsBool("scrobble_secondary_title"):
            # the title may be an alternative one, the best match has to do then
            ids = self.searchIds(title, media_type, exact=False)
        return ids

    def _findInLibrary(self, media_type: str, ids: Dict) -> Optional[int]:
        """The TMDB id of a collected or watched item, by its other ids. The
        server has no lookup for these."""
        if not ids:
            return None
        loaded, index = self._libraries.get(media_type, (0, None))
        if not index or time.time() - loaded > LIBRARY_MAX_AGE:
            items = [
                self._media(entry[media_type])
                for state in ("collection", "watched")
                for entry in self._getList("/sync/%s/%ss" % (state, media_type))
            ]
            index = MediaIndex([i for i in items if i["ids"].get("tmdb")])
            self._libraries[media_type] = (time.time(), index)
        found = index.find({"ids": ids}, False)
        return int(found["ids"]["tmdb"]) if found else None

    @staticmethod
    def _summary(data: Dict) -> Dict:
        return {
            "item_id": data["id"],
            "title": data.get("title"),
            "year": data.get("year"),
            "runtime": data.get("runtime"),
            "ids": cleanIds(
                {key: data.get(key + "_id") for key in ("tmdb", "imdb", "tvdb")}
            ),
        }

    def _getById(self, media_type: str, item_id: int) -> Dict:
        key = (media_type, "id", item_id)
        if key not in self._items:
            data = self.request("GET", "/%ss/%d" % (media_type, item_id))
            summary = self._summary(data)
            if media_type == "episode":
                summary["season"] = data["season_number"]
                summary["number"] = data["number"]
            self._items[key] = summary
        return dict(self._items[key])

    def _lookup(self, media_type: str, media: Dict) -> Dict:
        """Find a movie or show in the catalog, or raise ReTrakError (404)"""
        ids = cleanIds(media.get("ids"))
        tmdb = (
            ids.get("tmdb")
            or self._findInLibrary(media_type, ids)
            or self._searchMedia(media_type, media).get("tmdb")
        )
        if not tmdb:
            raise ReTrakError(
                "No TMDB id for %s '%s'" % (media_type, media.get("title")), 404
            )
        key = (media_type, "tmdb", tmdb)
        if key not in self._items:
            self._items[key] = self._summary(
                self.request("GET", "/%ss/tmdb/%d" % (media_type, tmdb))
            )
        return dict(self._items[key])

    def _getSeason(self, show_id: int, season: int) -> Dict[int, Dict]:
        """Episodes of a season by number, with the user's watched flag"""
        key = (show_id, season)
        if key not in self._seasons:
            episodes = {}
            try:
                for data in self._getList(
                    "/shows/%d/seasons/%d/episodes" % (show_id, season)
                ):
                    episode = self._summary(data)
                    episode["season"] = season
                    episode["number"] = data["number"]
                    episode["watched"] = bool(data.get("watched"))
                    episodes[data["number"]] = episode
            except ReTrakError as ex:
                if ex.status != 404:
                    raise
            self._seasons[key] = episodes
        return self._seasons[key]

    def getSummary(
        self,
        media_type: str,
        media: Dict,
        season: Optional[int] = None,
        number: Optional[int] = None,
    ) -> Optional[Dict]:
        """Catalog details of an item. For seasons and episodes, media is the show."""
        try:
            if media_type in ("movie", "show"):
                return self._lookup(media_type, media)
            show = self._lookup("show", media)
            if media_type == "episode":
                # the season may have new episodes by now
                self._seasons.pop((show["item_id"], int(season)), None)
                episode = self._getSeason(show["item_id"], int(season)).get(int(number))
                return dict(episode) if episode else None
            for data in self._getList("/shows/%d/seasons" % show["item_id"]):
                if data["number"] == int(season):
                    return {
                        "item_id": data["id"],
                        "title": show["title"],
                        "season": data["number"],
                    }
        except ReTrakError as ex:
            logger.warning("Could not find the %s on ReTrak: %s" % (media_type, ex))
        return None

    def findEpisodeByTitle(
        self, show_title: str, episode_title: str
    ) -> Optional[Tuple[Dict, int, int]]:
        """Return the show ids, season and episode number of a named episode"""
        ids = self.searchIds(show_title, "show", exact=False)
        if not ids:
            return None
        show = self._lookup("show", {"ids": ids})
        for season in self._getList("/shows/%d/seasons" % show["item_id"]):
            for episode in self._getSeason(show["item_id"], season["number"]).values():
                if (episode["title"] or "").casefold() == episode_title.casefold():
                    return show["ids"], episode["season"], episode["number"]
        return None

    def getRuntimeSeconds(
        self,
        media_type: str,
        media: Dict,
        season: Optional[int] = None,
        number: Optional[int] = None,
    ) -> int:
        summary = self.getSummary(media_type, media, season, number)
        if not summary:
            return 0
        if "runtime" not in summary:
            summary = self._getById(media_type, summary["item_id"])
        return (summary.get("runtime") or 0) * 60

    # SCROBBLE

    def scrobble(
        self,
        media_type: str,
        media: Dict,
        percent: float,
        status: str,
        show: Optional[Dict] = None,
    ) -> Optional[Dict]:
        """Report playback of a movie or episode. Returns None on failure."""
        subject = media if media_type == "movie" else show or {}
        subject_type = "movie" if media_type == "movie" else "show"

        def send(ids: Dict) -> Dict:
            # the server rejects a progress outside of 0-100
            body: Dict[str, Any] = {"progress": min(100.0, max(0.0, percent))}
            body[subject_type] = {"ids": ids}
            if media_type == "episode":
                body["episode"] = {
                    "season": media["season"],
                    "number": media["number"],
                    "ids": cleanIds(media.get("ids")),
                }
            return self.request("POST", "/scrobble/" + status, body)

        try:
            response = None
            ids = cleanIds(subject.get("ids"))
            if ids:
                try:
                    response = send(ids)
                except ReTrakError as ex:
                    # only a tmdb id is looked up outside of the server's catalog
                    if ex.status != 404 or "tmdb" in ids:
                        raise
            if response is None:
                ids = self._searchMedia(
                    subject_type, subject, secondary=subject_type == "show"
                )
                if not ids:
                    raise ReTrakError("%s not found" % subject_type, 404)
                response = send(ids)
        except ReTrakError as ex:
            logger.warning("Scrobble %s failed: %s" % (status, ex))
            return None

        if status == "stop" and response.get("recorded"):
            self._seasons.clear()
        try:
            response[media_type] = self._getById(media_type, response["item_id"])
        except ReTrakError as ex:
            logger.debug("Could not load the scrobbled item: %s" % ex)
        return response

    # HISTORY

    def isWatched(self, item_id: int) -> bool:
        status = self.request("GET", "/status/movie/%d" % item_id)
        return bool(status.get("plays"))

    def _loadCollectedIds(self) -> None:
        """Learn the catalog ids of all collected movies with a few requests,
        the server limits the single lookups per minute"""
        for entry in self._getPages("/collection", "movie"):
            item = entry.get("item") or {}
            if item.get("tmdb_id"):
                self._items.setdefault(
                    ("movie", "tmdb", item["tmdb_id"]),
                    {
                        "item_id": item["item_id"],
                        "title": item["title"],
                        "year": item.get("year"),
                        "ids": {"tmdb": item["tmdb_id"]},
                    },
                )

    def addMoviesToHistory(
        self, movies: List[Dict], canceled: Callable[[], bool] = lambda: False
    ) -> int:
        """Add a play for each movie not watched yet, returns how many were added"""
        if len(movies) > 20:
            self._loadCollectedIds()
        # the library can have several versions of a movie
        added = set()
        for movie in movies:
            if canceled():
                break
            try:
                item_id = self._lookup("movie", movie)["item_id"]
                if item_id in added:
                    continue
                # A sync compares by id. Without one the movie was found by its
                # title, and would get another play on every sync.
                if "tmdb" not in cleanIds(movie.get("ids")) and self.isWatched(item_id):
                    continue
                self._addPlay("movie", item_id, movie.get("watched_at"))
                added.add(item_id)
            except ReTrakError as ex:
                if ex.status not in ITEM_ERRORS:
                    raise
                logger.warning(
                    "'%s' not added to history: %s" % (movie.get("title"), ex)
                )
        return len(added)

    def addShowsToHistory(
        self, shows: List[Dict], canceled: Callable[[], bool] = lambda: False
    ) -> int:
        """Add a play for each episode not watched yet, returns how many were added"""
        added = 0
        self._seasons.clear()
        for show, episode, item in self._eachEpisode(shows):
            if canceled():
                break
            if item["watched"]:
                continue
            try:
                self._addPlay("episode", item["item_id"], episode.get("watched_at"))
            except ReTrakError as ex:
                if ex.status not in ITEM_ERRORS:
                    raise
                logger.warning(
                    "'%s' %sx%s not added to history: %s"
                    % (show.get("title"), item["season"], item["number"], ex)
                )
                continue
            item["watched"] = True
            added += 1
        return added

    def _addPlay(self, item_type: str, item_id: int, watched_at: Optional[str]) -> None:
        body = {"item_type": item_type, "item_id": item_id}
        if watched_at:
            body["watched_at"] = watched_at
        self.request("POST", "/history", body)

    def getAllSeasons(self, show: Dict) -> List[Dict]:
        """All seasons of a show in the catalog, [] when it is not found"""
        try:
            show_id = self._lookup("show", show)["item_id"]
            seasons = self._getList("/shows/%d/seasons" % show_id)
        except ReTrakError as ex:
            if ex.status != 404:
                raise
            return []
        return [
            {
                "number": season["number"],
                "episodes": list(self._getSeason(show_id, season["number"]).values()),
            }
            for season in seasons
        ]

    def _inAnotherOrder(self, show_id: int, show: Dict) -> bool:
        for season in show["seasons"]:
            items = self._getSeason(show_id, int(season["number"]))
            for episode in season["episodes"]:
                item = items.get(int(episode["number"]))
                if item:
                    if isOtherEpisode(episode, item):
                        return True
                elif "tmdb" in cleanIds(episode.get("ids")):
                    return True
        return False

    def _eachEpisode(self, shows: List[Dict]) -> Any:
        """Yield show, episode and catalog item for all episodes that are found"""
        for show in shows:
            try:
                show_id = self._lookup("show", show)["item_id"]
            except ReTrakError as ex:
                if ex.status != 404:
                    raise
                logger.debug("Show skipped: %s" % ex)
                continue
            if self._inAnotherOrder(show_id, show):
                try:
                    seasons = self.getAllSeasons(show)
                except ReTrakError as ex:
                    # by its number an episode could be taken for another one
                    logger.warning("'%s' skipped: %s" % (show.get("title"), ex))
                    continue
                show = dict(show)
                catalog = dict(show, seasons=seasons)
                useNumbersOf({"shows": [show]}, {"shows": [catalog]}, True)
            for season in show["seasons"]:
                items = self._getSeason(show_id, int(season["number"]))
                for episode in season["episodes"]:
                    item = items.get(int(episode["number"]))
                    if item:
                        yield show, episode, item

    # WATCHLIST

    def addToWatchlist(self, item_type: str, item_id: int) -> bool:
        return self._write(
            "POST", "/watchlist", {"item_type": item_type, "item_id": item_id}
        )

    def _write(self, method: str, path: str, body: Optional[Dict] = None) -> bool:
        try:
            self.request(method, path, body)
            return True
        except ReTrakError as ex:
            logger.warning(str(ex))
            return False

    # RATINGS

    def getRating(self, item_type: str, item_id: int) -> int:
        """The user's rating of an item, 0 when it is not rated"""
        try:
            return self.request("GET", "/ratings/%s/%d" % (item_type, item_id))[
                "rating"
            ]
        except ReTrakError as ex:
            if ex.status == 404:
                return 0
            raise

    def addRating(self, item_type: str, item_id: int, rating: int) -> bool:
        return self._write(
            "POST",
            "/ratings",
            {"item_type": item_type, "item_id": item_id, "rating": rating},
        )

    def removeRating(self, item_type: str, item_id: int) -> bool:
        return self._write("DELETE", "/ratings/%s/%d" % (item_type, item_id))

    def addRatings(
        self,
        media_type: str,
        items: List[Dict],
        canceled: Callable[[], bool] = lambda: False,
    ) -> None:
        """Rate movies, shows, or the episodes in shows"""
        if media_type == "movie" and len(items) > 20:
            self._loadCollectedIds()
        for rated, item_id in self._eachRated(media_type, items):
            if canceled():
                return
            self.request(
                "POST",
                "/ratings",
                {
                    "item_type": media_type,
                    "item_id": item_id,
                    "rating": rated["rating"],
                },
            )

    def _eachRated(self, media_type: str, items: List[Dict]) -> Any:
        if media_type == "episode":
            for _, episode, item in self._eachEpisode(items):
                yield episode, item["item_id"]
            return
        for media in items:
            try:
                yield media, self._lookup(media_type, media)["item_id"]
            except ReTrakError as ex:
                if ex.status != 404:
                    raise
                logger.debug("Not rated: %s" % ex)

    # LIBRARY

    @staticmethod
    def _media(data: Dict) -> Dict:
        return {
            "title": data.get("title"),
            "year": data.get("year"),
            "ids": dict(data.get("ids") or {}),
        }

    @staticmethod
    def _state(data: Dict) -> Dict:
        plays = data.get("plays") or 0
        return {
            "plays": plays,
            "watched": 1 if plays > 0 else 0,
            "collected": 1 if data.get("collected_at") else 0,
            "last_watched_at": data.get("last_watched_at"),
            "collected_at": data.get("collected_at"),
        }

    def getMovies(self) -> List[Dict]:
        """All collected or watched movies"""
        movies: Dict[Any, Dict] = {}
        for path in ("/sync/collection/movies", "/sync/watched/movies"):
            for entry in self._getList(path):
                movie = self._media(entry["movie"])
                ids = movie["ids"]
                key = (
                    ids.get("tmdb")
                    or ids.get("imdb")
                    or (movie["title"], movie["year"])
                )
                state = self._state(entry)
                if key in movies:
                    # each list only knows about its own half of the state
                    movies[key].update({k: v for k, v in state.items() if v})
                else:
                    movie.update(state)
                    movies[key] = movie
        return list(movies.values())

    def addMovieRatings(self, movies: List[Dict]) -> List[Dict]:
        """Add the user's ratings to movies, including rated movies not in it"""
        by_id = {m["ids"].get("tmdb"): m for m in movies if m["ids"].get("tmdb")}
        result = list(movies)
        for rated in self._getRated("movie"):
            movie = by_id.get(rated["ids"]["tmdb"])
            if movie:
                movie["rating"] = rated["rating"]
            else:
                rated.update(self._state({}))
                result.append(rated)
        return result

    def _getRated(self, media_type: str) -> List[Dict]:
        result = []
        for entry in self._getPages("/ratings", media_type):
            item = entry.get("item") or {}
            if item.get("tmdb_id"):
                result.append(
                    {
                        "title": item["title"],
                        "year": item.get("year"),
                        "ids": {"tmdb": item["tmdb_id"]},
                        "rating": entry["rating"],
                    }
                )
        return result

    def _getShows(self, path: str) -> Dict:
        shows = []
        for entry in self._getList(path):
            show = self._media(entry["show"])
            show["seasons"] = [
                {
                    "number": season["number"],
                    "episodes": [
                        dict(
                            self._state(episode),
                            number=episode["number"],
                            ids=dict(episode.get("ids") or {}),
                        )
                        for episode in season.get("episodes") or []
                    ],
                }
                for season in entry.get("seasons") or []
            ]
            shows.append(show)
        return {"shows": shows}

    def getShowsCollected(self) -> Dict:
        return self._getShows("/sync/collection/shows")

    def getShowsWatched(self) -> Dict:
        return self._getShows("/sync/watched/shows")

    def getShowsRated(self) -> Dict:
        return {"shows": self._getRated("show")}

    @staticmethod
    def _groupEpisodes(entries: Any) -> Dict:
        """Nest (show key, show, season, episode) entries into shows"""
        shows: Dict[Any, Dict] = {}
        for key, media, season_number, episode in entries:
            show = shows.setdefault(key, dict(media, seasons=[]))
            for season in show["seasons"]:
                if season["number"] == season_number:
                    break
            else:
                season = {"number": season_number, "episodes": []}
                show["seasons"].append(season)
            season["episodes"].append(episode)
        return {"shows": list(shows.values())}

    def getEpisodesRated(self) -> Dict:
        def entries() -> Any:
            for entry in self._getPages("/ratings", "episode"):
                item = entry.get("item") or {}
                if not item.get("show_id"):
                    continue
                show = self._getById("show", item["show_id"])
                yield (
                    item["show_id"],
                    self._media(show),
                    item["season_number"],
                    {
                        "number": item["number"],
                        "ids": cleanIds({"tmdb": item.get("tmdb_id")}),
                        "rating": entry["rating"],
                    },
                )

        return self._groupEpisodes(entries())

    def getMoviePlaybackProgress(self) -> List[Dict]:
        return [
            dict(self._media(entry["movie"]), progress=entry["progress"])
            for entry in self._getList("/sync/playback/movies")
            # Kodi would forget its own resume point
            if entry["progress"] > 0
        ]

    def getEpisodePlaybackProgress(self) -> Dict:
        def entries() -> Any:
            for entry in self._getList("/sync/playback/episodes"):
                if entry["progress"] <= 0:
                    continue
                show, episode = self._media(entry["show"]), entry["episode"]
                yield (
                    dumps(show["ids"], sort_keys=True),
                    show,
                    episode["season"],
                    {
                        "number": episode["number"],
                        "ids": dict(episode.get("ids") or {}),
                        "progress": entry["progress"],
                    },
                )

        return self._groupEpisodes(entries())

    # COLLECTION

    @staticmethod
    def _collectionItem(media: Dict) -> Dict:
        # the server needs the ids of episodes to load seasons it does not know yet
        keys = ("title", "year", "number", "collected_at")
        item = {key: media[key] for key in keys if media.get(key) is not None}
        item["ids"] = cleanIds(media.get("ids"))
        return item

    def _collectionBody(self, media: Dict, episodeIds: bool = True) -> Dict:
        shows = []
        for show in media.get("shows", []):
            item = self._collectionItem(show)
            item["seasons"] = [
                {
                    "number": season["number"],
                    "episodes": [self._collectionItem(e) for e in season["episodes"]],
                }
                for season in show["seasons"]
            ]
            # without episodes the server would apply the request to the show itself
            if any(season["episodes"] for season in item["seasons"]):
                shows.append(item)
            if not episodeIds:
                for season in item["seasons"]:
                    for episode in season["episodes"]:
                        del episode["ids"]
        return {
            "movies": [self._collectionItem(m) for m in media.get("movies", [])],
            "shows": shows,
        }

    def addToCollection(self, media: Dict) -> None:
        response = self.request(
            "POST", "/sync/collection", self._collectionBody(media), timeout=120
        )
        logger.debug("Collection response: %s" % response)

    def removeFromCollection(self, media: Dict) -> None:
        # The numbers are those of the server, while an id can belong to more than
        # one episode there.
        body = self._collectionBody(media, episodeIds=False)
        self.request("POST", "/sync/collection/remove", body, timeout=120)
