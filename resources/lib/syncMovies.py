# -*- coding: utf-8 -*-

import copy
import logging
from typing import Any, Dict, List

from resources.lib import kodiUtilities, utilities
from resources.lib.kodiUtilities import getSettingAsBool, getString

logger = logging.getLogger(__name__)


class SyncMovies:
    sync: Any

    def __init__(self, sync: Any) -> None:
        self.sync = sync
        title = "%s %s" % (getString(32045), getString(32046))
        if sync.show_notification:
            kodiUtilities.notification(title, getString(32061))  # Sync started
        sync.openProgress(title)

        kodiMovies = self.__kodiLoadMovies()
        if not kodiMovies:
            logger.debug("[Movies Sync] Kodi movie list is empty, aborting movie Sync.")
            return
        retrakMovies = self.__retrakLoadMovies()

        self.__addMoviesToReTrakCollection(kodiMovies, retrakMovies, 37, 47)
        self.__deleteMoviesFromReTrakCollection(retrakMovies, kodiMovies, 48, 58)
        self.__addMoviesToReTrakWatched(kodiMovies, retrakMovies, 59, 69)
        self.__addMoviesToKodiWatched(retrakMovies, kodiMovies, 70, 80)
        self.__addMovieProgressToKodi(kodiMovies, 81, 91)
        self.__syncMovieRatings(retrakMovies, kodiMovies, 92, 99)

        if self.sync.IsCanceled():
            return
        self.sync.UpdateProgress(100, line1=getString(32066))
        if sync.show_notification:
            kodiUtilities.notification(title, getString(32062))  # Sync complete

        logger.debug(
            "[Movies Sync] Complete. Movies on ReTrak (%d), movies in Kodi (%d)."
            % (len(retrakMovies), len(kodiMovies))
        )

    def __isEnabled(self, setting: str) -> bool:
        return getSettingAsBool(setting) and not self.sync.IsCanceled()

    @staticmethod
    def __compare(source: List[Dict], target: List[Dict], **kwargs: bool) -> List[Dict]:
        # compareMovies changes the movies it returns
        return utilities.compareMovies(
            copy.deepcopy(source),
            target,
            getSettingAsBool("scrobble_fallback"),
            **kwargs,
        )

    def __kodiLoadMovies(self) -> List[Dict]:
        self.sync.UpdateProgress(1, line2=getString(32079))

        logger.debug("[Movies Sync] Getting movie data from Kodi")
        data = kodiUtilities.kodiJsonRequest(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "VideoLibrary.GetMovies",
                "params": {
                    "properties": [
                        "title",
                        "imdbnumber",
                        "uniqueid",
                        "year",
                        "playcount",
                        "lastplayed",
                        "file",
                        "dateadded",
                        "runtime",
                        "userrating",
                    ]
                },
            }
        )
        if not data or not data.get("movies"):
            return []

        movies = kodiUtilities.kodiRpcToReTrakMediaObjects(data)
        self.sync.UpdateProgress(10, line2=getString(32080))
        return movies

    def __retrakLoadMovies(self) -> List[Dict]:
        self.sync.UpdateProgress(10, line1=getString(32079), line2=getString(32081))
        logger.debug("[Movies Sync] Getting movies from ReTrak")
        movies = self.sync.retrakapi.getMovies()
        if getSettingAsBool("retrak_sync_ratings"):
            movies = self.sync.retrakapi.addMovieRatings(movies)
        self.sync.UpdateProgress(24, line2=getString(32083))
        return movies

    def __addMoviesToReTrakCollection(
        self, kodiMovies: List[Dict], retrakMovies: List[Dict], start: int, end: int
    ) -> None:
        if not self.__isEnabled("add_movies_to_retrak"):
            return
        movies = self.__compare(kodiMovies, retrakMovies)
        if not movies:
            self.sync.UpdateProgress(end, line2=getString(32084))
            return

        self.__log("added to the ReTrak collection", movies)
        self.sync.UpdateProgress(start, line2=getString(32063) % len(movies))
        if self.sync.upload(
            self.sync.retrakapi.addToCollection, "movies", movies, start, end
        ):
            self.sync.UpdateProgress(end, line2=getString(32085) % len(movies))

    def __deleteMoviesFromReTrakCollection(
        self, retrakMovies: List[Dict], kodiMovies: List[Dict], start: int, end: int
    ) -> None:
        if not self.__isEnabled("clean_retrak_movies"):
            return
        movies = self.__compare(retrakMovies, kodiMovies)
        if not movies:
            self.sync.UpdateProgress(end, line2=getString(32091))
            return

        self.__log("removed from the ReTrak collection", movies)
        self.sync.UpdateProgress(start, line2=getString(32076) % len(movies))
        if self.sync.upload(
            self.sync.retrakapi.removeFromCollection, "movies", movies, start, end
        ):
            self.sync.UpdateProgress(end, line2=getString(32092) % len(movies))

    def __addMoviesToReTrakWatched(
        self, kodiMovies: List[Dict], retrakMovies: List[Dict], start: int, end: int
    ) -> None:
        if not self.__isEnabled("retrak_movie_playcount"):
            return
        movies = self.__compare(kodiMovies, retrakMovies, watched=True)
        if not movies:
            self.sync.UpdateProgress(end, line2=getString(32086))
            return

        self.__log("marked as watched on ReTrak", movies)
        self.sync.UpdateProgress(start, line2=getString(32064) % len(movies))
        added = self.sync.retrakapi.addMoviesToHistory(movies, self.sync.IsCanceled)
        self.sync.UpdateProgress(end, line2=getString(32087) % added)

    def __addMoviesToKodiWatched(
        self, retrakMovies: List[Dict], kodiMovies: List[Dict], start: int, end: int
    ) -> None:
        if not self.__isEnabled("kodi_movie_playcount"):
            return
        movies = self.__compare(retrakMovies, kodiMovies, watched=True, restrict=True)
        if not movies:
            self.sync.UpdateProgress(end, line2=getString(32088))
            return

        self.__log("marked as watched in Kodi", movies)
        self.sync.UpdateProgress(start, line2=getString(32065) % len(movies))
        updates = [
            {
                "movieid": movie["movieid"],
                "playcount": movie["plays"],
                "lastplayed": utilities.convertUtcToDateTime(movie["last_watched_at"])
                or "",
            }
            for movie in movies
        ]
        if self.sync.updateKodi(
            "VideoLibrary.SetMovieDetails", updates, start, end, 32089
        ):
            self.sync.UpdateProgress(end, line2=getString(32090) % len(movies))

    def __addMovieProgressToKodi(
        self, kodiMovies: List[Dict], start: int, end: int
    ) -> None:
        if not self.__isEnabled("retrak_movie_playback"):
            return
        self.sync.UpdateProgress(start, line2=getString(32122))
        movies = self.__compare(
            self.sync.retrakapi.getMoviePlaybackProgress(),
            kodiMovies,
            restrict=True,
            playback=True,
        )
        updates = []
        for movie in movies:
            # the library item may not have a runtime
            runtime = movie["runtime"] or self.sync.retrakapi.getRuntimeSeconds(
                "movie", movie
            )
            if runtime:
                resume = self.sync.resumePoint(runtime, movie["progress"])
                updates.append({"movieid": movie["movieid"], "resume": resume})
        if not updates:
            self.sync.UpdateProgress(end, line2=getString(32125))
            return

        if self.sync.updateKodi(
            "VideoLibrary.SetMovieDetails", updates, start, end, 32127
        ):
            self.sync.UpdateProgress(end, line2=getString(32128) % len(updates))

    def __syncMovieRatings(
        self, retrakMovies: List[Dict], kodiMovies: List[Dict], start: int, end: int
    ) -> None:
        if not self.__isEnabled("retrak_sync_ratings"):
            return
        movies = self.__compare(kodiMovies, retrakMovies, rating=True)
        if movies:
            self.__log("rated on ReTrak", movies)
            self.sync.UpdateProgress(start, line2=getString(32180) % len(movies))
            self.sync.retrakapi.addRatings("movie", movies, self.sync.IsCanceled)
        else:
            self.sync.UpdateProgress(start, line2=getString(32179))

        movies = self.__compare(retrakMovies, kodiMovies, restrict=True, rating=True)
        if not movies:
            self.sync.UpdateProgress(end, line2=getString(32169))
            return

        self.__log("rated in Kodi", movies)
        updates = [
            {"movieid": movie["movieid"], "userrating": movie["rating"]}
            for movie in movies
        ]
        if self.sync.updateKodi(
            "VideoLibrary.SetMovieDetails", updates, start, end, 32171
        ):
            self.sync.UpdateProgress(end, line2=getString(32172) % len(movies))

    @staticmethod
    def __log(action: str, movies: List[Dict]) -> None:
        logger.debug(
            "[Movies Sync] %d movie(s) will be %s: %s"
            % (len(movies), action, ", ".join(str(m["title"]) for m in movies))
        )
