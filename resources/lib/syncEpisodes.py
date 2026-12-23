# -*- coding: utf-8 -*-

import copy
import logging
from typing import Any, Dict, Iterator, List, Optional, Tuple

from resources.lib import kodiUtilities, utilities
from resources.lib.kodiUtilities import getSettingAsBool, getString
from resources.lib.retrakapi import ReTrakError

logger = logging.getLogger(__name__)


class SyncEpisodes:
    sync: Any

    def __init__(self, sync: Any) -> None:
        self.sync = sync
        self.unclear: List[Dict] = []
        title = "%s %s" % (getString(32045), getString(32050))
        if sync.show_notification:
            kodiUtilities.notification(title, getString(32061))  # Sync started
        sync.openProgress(title)

        kodiCollected = self.__kodiLoadShows()
        if not kodiCollected:
            logger.debug("[Episodes Sync] Kodi show list is empty, aborting sync.")
            return

        self.sync.UpdateProgress(10, line1=getString(32099), line2=getString(32100))
        logger.debug("[Episodes Sync] Getting shows from ReTrak")
        retrakCollected = sync.retrakapi.getShowsCollected()
        self.sync.UpdateProgress(18, line2=getString(32101))
        retrakWatched = sync.retrakapi.getShowsWatched()
        self.sync.UpdateProgress(25, line2=getString(32103))

        for retrakShows in (retrakWatched, retrakCollected):
            self.__useReTrakNumbers(kodiCollected, retrakShows)
        if self.__addEpisodesToReTrakCollection(kodiCollected, retrakCollected, 37, 47):
            # only now ReTrak tells how it numbers the new episodes
            retrakCollected = sync.retrakapi.getShowsCollected()
            self.__useReTrakNumbers(kodiCollected, retrakCollected)
        kodiWatched = self.__onlyWatched(kodiCollected)

        self.__deleteEpisodesFromReTrakCollection(
            retrakCollected, kodiCollected, 48, 58
        )
        self.__addEpisodesToReTrakWatched(kodiWatched, retrakWatched, 59, 69)
        self.__addEpisodesToKodiWatched(
            retrakWatched, kodiWatched, kodiCollected, 70, 80
        )
        self.__addEpisodeProgressToKodi(kodiCollected, 81, 91)
        self.__syncShowsRatings(kodiCollected, 92, 95)
        self.__syncEpisodeRatings(kodiCollected, 96, 99)

        if self.sync.IsCanceled():
            return
        self.sync.UpdateProgress(100, line2=getString(32075))
        if sync.show_notification:
            kodiUtilities.notification(title, getString(32062))  # Sync complete

        logger.debug(
            "[Episodes Sync] Complete. Episodes on ReTrak (%d), episodes in Kodi (%d)."
            % (
                utilities.countEpisodes(retrakCollected),
                utilities.countEpisodes(kodiCollected),
            )
        )

    def __isEnabled(self, setting: str) -> bool:
        return getSettingAsBool(setting) and not self.sync.IsCanceled()

    def __compare(self, source: Dict, target: Dict, **kwargs: Any) -> List[Dict]:
        fallback = getSettingAsBool("scrobble_fallback")
        unclear = utilities.MediaIndex(self.unclear)
        shows = [s for s in source["shows"] if not unclear.find(s, fallback)]
        # compareEpisodes changes the shows it returns
        return utilities.compareEpisodes(
            {"shows": copy.deepcopy(shows)}, target, fallback, **kwargs
        )["shows"]

    def __useReTrakNumbers(self, kodiShows: Dict, retrakShows: Dict) -> None:
        fallback = getSettingAsBool("scrobble_fallback")
        for show in utilities.useNumbersOf(kodiShows, retrakShows, fallback):
            if self.sync.IsCanceled():
                return
            # the list does not have the episode, but the catalog may
            try:
                seasons = self.sync.retrakapi.getAllSeasons(show)
            except ReTrakError as ex:
                # by its number it could be taken for another episode
                logger.warning("[Episodes Sync] '%s' skipped: %s" % (show["title"], ex))
                self.unclear.append(show)
                continue
            catalog = dict(show, seasons=seasons)
            utilities.useNumbersOf({"shows": [show]}, {"shows": [catalog]}, True)

    @staticmethod
    def __onlyWatched(shows: Dict) -> Dict:
        return {
            "shows": [
                dict(
                    show,
                    seasons=[
                        {
                            "number": season["number"],
                            "episodes": [e for e in season["episodes"] if e["watched"]],
                        }
                        for season in show["seasons"]
                    ],
                )
                for show in shows["shows"]
            ]
        }

    def __kodiLoadShows(self) -> Optional[Dict]:
        self.sync.UpdateProgress(1, line1=getString(32094), line2=getString(32095))

        logger.debug("[Episodes Sync] Getting show data from Kodi")
        data = kodiUtilities.kodiJsonRequest(
            {
                "jsonrpc": "2.0",
                "method": "VideoLibrary.GetTVShows",
                "params": {"properties": ["title", "uniqueid", "year", "userrating"]},
                "id": 0,
            }
        )
        if not data or not data.get("tvshows"):
            return None

        tvshows = kodiUtilities.kodiRpcToReTrakMediaObjects(data)
        self.sync.UpdateProgress(2, line2=getString(32096))
        collected: Dict = {"shows": []}
        for i, tvshow in enumerate(tvshows, 1):
            if self.sync.IsCanceled():
                return None
            self.sync.UpdateProgress(
                int(i / len(tvshows) * 8) + 2,
                line2=getString(32097) % (i, len(tvshows)),
            )

            if "ids" not in tvshow:
                logger.debug("[Episodes Sync] '%s' has no uniqueid" % tvshow["title"])
                continue

            data = kodiUtilities.kodiJsonRequest(
                {
                    "jsonrpc": "2.0",
                    "method": "VideoLibrary.GetEpisodes",
                    "params": {
                        "tvshowid": tvshow["tvshowid"],
                        "properties": [
                            "season",
                            "episode",
                            "playcount",
                            "uniqueid",
                            "lastplayed",
                            "file",
                            "dateadded",
                            "runtime",
                            "userrating",
                        ],
                    },
                    "id": 0,
                }
            )
            if not data:
                # going on without them would remove the episodes from ReTrak
                raise RuntimeError(
                    "Kodi did not return the episodes of '%s'" % tvshow["title"]
                )
            if "episodes" not in data:
                logger.debug("[Episodes Sync] '%s' has no episodes" % tvshow["title"])
                continue

            show = {
                key: tvshow[key]
                for key in ("title", "ids", "year", "rating", "tvshowid")
            }
            seasons = kodiUtilities.kodiRpcToReTrakMediaObjects(data)
            collected["shows"].append(dict(show, seasons=seasons))

        self.sync.UpdateProgress(10, line2=getString(32098))
        return collected

    def __addEpisodesToReTrakCollection(
        self, kodiShows: Dict, retrakShows: Dict, start: int, end: int
    ) -> bool:
        """Returns whether anything was sent"""
        if not self.__isEnabled("add_episodes_to_retrak"):
            return False
        shows = self.__compare(kodiShows, retrakShows)
        if not shows:
            self.sync.UpdateProgress(
                end, line1=getString(32068), line2=getString(32104)
            )
            return False

        self.__log("added to the ReTrak collection", shows)
        self.sync.UpdateProgress(
            start, line1=getString(32068), line2=getString(32067) % len(shows)
        )
        if self.sync.upload(
            self.sync.retrakapi.addToCollection, "shows", shows, start, end
        ):
            self.sync.UpdateProgress(
                end, line2=getString(32105) % utilities.countEpisodes(shows)
            )
        return True

    def __deleteEpisodesFromReTrakCollection(
        self, retrakShows: Dict, kodiShows: Dict, start: int, end: int
    ) -> None:
        if not self.__isEnabled("clean_retrak_episodes"):
            return
        shows = self.__compare(retrakShows, kodiShows)
        if not shows:
            self.sync.UpdateProgress(
                end, line1=getString(32077), line2=getString(32110)
            )
            return

        self.__log("removed from the ReTrak collection", shows)
        count = utilities.countEpisodes(shows)
        self.sync.UpdateProgress(
            start, line1=getString(32077), line2=getString(32111) % count
        )
        if self.sync.upload(
            self.sync.retrakapi.removeFromCollection, "shows", shows, start, end
        ):
            self.sync.UpdateProgress(end, line2=getString(32112) % count)

    def __addEpisodesToReTrakWatched(
        self, kodiShows: Dict, retrakShows: Dict, start: int, end: int
    ) -> None:
        if not self.__isEnabled("retrak_episode_playcount"):
            return
        shows = self.__compare(kodiShows, retrakShows, watched=True)
        if not shows:
            self.sync.UpdateProgress(
                end, line1=getString(32071), line2=getString(32106)
            )
            return

        self.__log("marked as watched on ReTrak", shows)
        self.sync.UpdateProgress(
            start, line1=getString(32071), line2=getString(32070) % len(shows)
        )
        self.sync.retrakapi.addShowsToHistory(shows, self.sync.IsCanceled)
        self.sync.UpdateProgress(end, line2=getString(32072) % len(shows))

    def __addEpisodesToKodiWatched(
        self,
        retrakShows: Dict,
        kodiShows: Dict,
        kodiCollected: Dict,
        start: int,
        end: int,
    ) -> None:
        if not self.__isEnabled("kodi_episode_playcount"):
            return
        shows = self.__compare(
            retrakShows, kodiShows, watched=True, restrict=True, collected=kodiCollected
        )
        if not shows:
            self.sync.UpdateProgress(
                end, line1=getString(32074), line2=getString(32107)
            )
            return

        self.__log("marked as watched in Kodi", shows)
        updates = [
            {
                "episodeid": episode["ids"]["episodeid"],
                "playcount": episode["plays"],
                "lastplayed": utilities.convertUtcToDateTime(episode["last_watched_at"])
                or "",
            }
            for _, _, episode in self.__episodes(shows)
        ]
        if self.sync.updateKodi(
            "VideoLibrary.SetEpisodeDetails", updates, start, end, 32108
        ):
            self.sync.UpdateProgress(end, line2=getString(32109) % len(updates))

    def __addEpisodeProgressToKodi(self, kodiShows: Dict, start: int, end: int) -> None:
        if not self.__isEnabled("retrak_episode_playback"):
            return
        self.sync.UpdateProgress(start, line1=getString(1485), line2=getString(32119))
        retrakShows = self.sync.retrakapi.getEpisodePlaybackProgress()
        self.__useReTrakNumbers(kodiShows, retrakShows)
        shows = self.__compare(
            retrakShows,
            kodiShows,
            restrict=True,
            playback=True,
        )
        updates = []
        for show, season, episode in self.__episodes(shows):
            # the library item may not have a runtime
            runtime = episode["runtime"] or self.sync.retrakapi.getRuntimeSeconds(
                "episode", show, season["number"], episode["number"]
            )
            if runtime:
                resume = self.sync.resumePoint(runtime, episode["progress"])
                updates.append(
                    {"episodeid": episode["ids"]["episodeid"], "resume": resume}
                )
        if not updates:
            self.sync.UpdateProgress(end, line1=getString(1441), line2=getString(32129))
            return

        if self.sync.updateKodi(
            "VideoLibrary.SetEpisodeDetails", updates, start, end, 32130
        ):
            self.sync.UpdateProgress(end, line2=getString(32131) % len(updates))

    def __syncShowsRatings(self, kodiShows: Dict, start: int, end: int) -> None:
        if not self.__isEnabled("retrak_sync_ratings"):
            return
        retrakShows = self.sync.retrakapi.getShowsRated()
        fallback = getSettingAsBool("scrobble_fallback")

        shows = utilities.compareShows(kodiShows, retrakShows, fallback, rating=True)[
            "shows"
        ]
        if shows:
            self.sync.UpdateProgress(start, line2=getString(32182) % len(shows))
            self.sync.retrakapi.addRatings("show", shows, self.sync.IsCanceled)
        else:
            self.sync.UpdateProgress(start, line2=getString(32181))

        # restricted, because only shows in the Kodi library can be rated there
        shows = utilities.compareShows(
            retrakShows, kodiShows, fallback, rating=True, restrict=True
        )["shows"]
        if not shows:
            self.sync.UpdateProgress(end, line2=getString(32176))
            return

        updates = [
            {"tvshowid": show["tvshowid"], "userrating": show["rating"]}
            for show in shows
        ]
        if self.sync.updateKodi(
            "VideoLibrary.SetTVShowDetails", updates, start, end, 32177
        ):
            self.sync.UpdateProgress(end, line2=getString(32178) % len(updates))

    def __syncEpisodeRatings(self, kodiShows: Dict, start: int, end: int) -> None:
        if not self.__isEnabled("retrak_sync_ratings"):
            return
        retrakShows = self.sync.retrakapi.getEpisodesRated()
        self.__useReTrakNumbers(kodiShows, retrakShows)

        shows = self.__compare(kodiShows, retrakShows, rating=True)
        if shows:
            self.__log("rated on ReTrak", shows)
            self.sync.UpdateProgress(start, line2=getString(32182) % len(shows))
            self.sync.retrakapi.addRatings("episode", shows, self.sync.IsCanceled)
        else:
            self.sync.UpdateProgress(start, line2=getString(32181))

        shows = self.__compare(retrakShows, kodiShows, restrict=True, rating=True)
        if not shows:
            self.sync.UpdateProgress(end, line2=getString(32173))
            return

        self.__log("rated in Kodi", shows)
        updates = [
            {"episodeid": episode["ids"]["episodeid"], "userrating": episode["rating"]}
            for _, _, episode in self.__episodes(shows)
        ]
        if self.sync.updateKodi(
            "VideoLibrary.SetEpisodeDetails", updates, start, end, 32174
        ):
            self.sync.UpdateProgress(end, line2=getString(32175) % len(updates))

    @staticmethod
    def __episodes(shows: List[Dict]) -> Iterator[Tuple[Dict, Dict, Dict]]:
        for show in shows:
            for season in show["seasons"]:
                for episode in season["episodes"]:
                    yield show, season, episode

    def __log(self, action: str, shows: List[Dict]) -> None:
        for show in shows:
            episodes = ", ".join(
                "S%02dE%02d" % (season["number"], episode["number"])
                for _, season, episode in self.__episodes([show])
            )
            logger.debug(
                "[Episodes Sync] Will be %s: %s - %s"
                % (action, show["title"], episodes)
            )
