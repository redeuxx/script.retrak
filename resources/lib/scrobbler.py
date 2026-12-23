# -*- coding: utf-8 -*-
#

import xbmc
import time
import logging
from typing import Dict, List, Optional, Any
from resources.lib import utilities
from resources.lib import kodiUtilities
from resources.lib.rating import ratingCheck
from resources.lib.retrakapi import ReTrakError

logger = logging.getLogger(__name__)

MOVIE_FIELDS = [
    "uniqueid",
    "imdbnumber",
    "title",
    "year",
    "file",
    "lastplayed",
    "playcount",
]
EPISODE_FIELDS = [
    "showtitle",
    "season",
    "episode",
    "tvshowid",
    "uniqueid",
    "file",
    "playcount",
]

# seconds
PVR_SETTLE_TIME = 10
# seconds, for videos of an unknown length
DEFAULT_DURATIONS = {"movie": 90 * 60, "episode": 30 * 60}


class Scrobbler:
    def __init__(self, api: Any) -> None:
        self.retrakapi = api
        self.__reset()

    def __reset(self) -> None:
        self.isPlaying: bool = False
        self.isPaused: bool = False
        self.stopScrobbler: bool = False
        self.isPVR: bool = False
        self.isMultiPartEpisode: bool = False
        self.lastMPCheck: float = 0
        self.pvrChangedAt: float = 0
        self.curMPEpisode: int = 0
        self.videoDuration: float = 1
        self.watchedTime: float = 0
        self.pausedAt: float = 0
        self.curVideo: Dict = {}
        self.curVideoInfo: Optional[Dict] = None
        self.playlistIndex: int = 0
        self.retrakShowSummary: Dict = {}
        self.videosToRate: List[Dict] = []

    def _currentEpisode(self, watchedPercent: float, episodeCount: int) -> int:
        split = 100 / episodeCount
        for i in range(episodeCount - 1, 0, -1):
            if watchedPercent >= (i * split):
                return i
        return 0

    def transitionCheck(self, isSeek: bool = False) -> None:
        if not self.isPlaying or not xbmc.Player().isPlayingVideo():
            return

        if self.isPVR:
            if self.stopScrobbler:
                self.stopScrobbler = False
                self.lastMPCheck = time.time() + 600  # 10min transition sleep
                self.__stopWrongEpisode()
                return
            self.__checkPVRProgramme()
            return

        t = xbmc.Player().getTime()
        position = xbmc.PlayList(xbmc.PLAYLIST_VIDEO).getposition()
        if self.playlistIndex != position:
            logger.debug(
                "Current playlist item changed! Not updating time! (%d -> %d)"
                % (self.playlistIndex, position)
            )
            return

        previous = self.watchedTime
        self.watchedTime = t
        if self.isMultiPartEpisode:
            epIndex = self._currentEpisode(
                self.__calculateWatchedPercent(), self.curVideo["multi_episode_count"]
            )
            if self.curMPEpisode != epIndex:
                # the part that was left ends where it was last seen, not at the
                # position that was seeked to
                self.watchedTime = previous
                self.__scrobble("stop")
                self.__addVideoToRate()
                self.watchedTime = t
                self.curMPEpisode = epIndex
                self.__setVideoInfo()
                logger.debug("Multi episode transition - call start for next episode")
                self.__start()
        elif isSeek:
            self.__scrobble("start")

    def __stopWrongEpisode(self) -> None:
        # no progress keeps it out of the history
        self.watchedTime = 0
        self.__scrobble("stop")
        self.curVideoInfo = None

    def __updatePVRTimes(self) -> None:
        self.watchedTime = utilities._to_sec(
            xbmc.getInfoLabel("PVR.EpgEventElapsedTime(hh:mm:ss)")
        )
        self.videoDuration = utilities._to_sec(
            xbmc.getInfoLabel("PVR.EpgEventDuration(hh:mm:ss)")
        )

    def __checkPVRProgramme(self) -> None:
        previous = (self.watchedTime, self.videoDuration)
        self.__updatePVRTimes()
        current = (self.watchedTime, self.videoDuration)
        # do transition check every minute, or when the times are of another programme
        changed = current[0] < previous[0] or current[1] != previous[1]
        if not changed:
            self.pvrChangedAt = 0
            if time.time() <= self.lastMPCheck + 60:
                return
        self.lastMPCheck = time.time()

        activePlayers = kodiUtilities.kodiJsonRequest(
            {"jsonrpc": "2.0", "method": "Player.GetActivePlayers", "id": 1}
        )
        logger.debug("Scrobble - activePlayers: %s" % activePlayers)
        if not activePlayers:
            return
        result = kodiUtilities.kodiJsonRequest(
            {
                "jsonrpc": "2.0",
                "method": "Player.GetItem",
                "params": {"playerid": int(activePlayers[0]["playerid"])},
                "id": 1,
            }
        )
        if not result:
            return
        logger.debug("Scrobble - %s" % result)
        curVideo = kodiUtilities.getInfoLabelDetails(result)[1]
        curVideo.pop("action", None)
        if curVideo == self.curVideo:
            # the names can follow later than the times, look again for a while
            if changed:
                self.pvrChangedAt = self.pvrChangedAt or time.time()
                if time.time() - self.pvrChangedAt < PVR_SETTLE_TIME:
                    self.watchedTime, self.videoDuration = previous
                    return
            self.pvrChangedAt = 0
        else:
            self.pvrChangedAt = 0
            logger.debug("Scrobble PVR transition")
            self.watchedTime, self.videoDuration = previous
            self.__scrobble("stop")
            self.watchedTime, self.videoDuration = current
            self.lastMPCheck = time.time()
            self.curVideo = curVideo
            self.__setVideoInfo()
            self.__scrobble("start")

    def __setVideoInfo(self) -> None:
        """Find out what to send to ReTrak for the current video"""
        self.curVideoInfo = None
        self.retrakShowSummary = {}
        video = self.curVideo
        media_type = video.get("type")

        if utilities.isMovie(media_type):
            if "id" in video:
                details = kodiUtilities.getMovieDetailsFromKodi(
                    video["id"], MOVIE_FIELDS
                )
                if details:
                    self.curVideoInfo = kodiUtilities.kodiRpcToReTrakMediaObject(
                        "movie", details
                    )
            elif video.get("video_ids") or ("title" in video and "year" in video):
                self.curVideoInfo = {
                    "ids": video.get("video_ids") or {},
                    "title": video.get("title"),
                    "year": video.get("year"),
                }

        elif utilities.isEpisode(media_type):
            if "id" in video:
                episode_id = video["id"]
                if self.isMultiPartEpisode:
                    episode_id = video["multi_episode_data"][self.curMPEpisode]
                details = kodiUtilities.getEpisodeDetailsFromKodi(
                    episode_id, EPISODE_FIELDS
                )
                if details:
                    self.retrakShowSummary = self.__showSummary(
                        details["showtitle"], details.get("year"), details["show_ids"]
                    )
                    self.curVideoInfo = kodiUtilities.kodiRpcToReTrakMediaObject(
                        "episode", details
                    )
            elif (
                (video.get("video_ids") or "title" in video)
                and video.get("season", -1) >= 0
                and video.get("episode", -1) >= 0
            ):
                self.curVideoInfo = {
                    "title": video.get("title"),
                    "season": video["season"],
                    "number": video["episode"],
                }
                self.retrakShowSummary = self.__showSummary(
                    video.get("showtitle") or "",
                    video.get("year"),
                    video.get("video_ids"),
                )

        logger.debug(
            "Type: %s, curVideoInfo: %s, retrakShowSummary: %s"
            % (media_type, self.curVideoInfo, self.retrakShowSummary)
        )

    @staticmethod
    def __showSummary(showtitle: str, year: Any, ids: Optional[Dict]) -> Dict:
        title, title_year = utilities.regex_year(showtitle)
        return {
            "title": title or showtitle,
            "year": title_year or year,
            "ids": ids or {},
        }

    def playbackStarted(self, data: Dict) -> None:
        logger.debug("playbackStarted(data: %s)" % data)
        if not data:
            return
        self.__reset()

        if (
            not kodiUtilities.getSettingAsBool("scrobble_fallback")
            and "id" not in data
            and "video_ids" not in data
        ):
            logger.debug("Aborting scrobble to avoid fallback: %s" % data)
            return

        if "type" not in data:
            return
        logger.debug("Watching: %s" % data["type"])
        if not xbmc.Player().isPlayingVideo():
            logger.debug("Suddenly stopped watching item")
            return
        # Wait for possible silent seek (caused by resuming)
        xbmc.sleep(1000)
        try:
            self.isPVR = xbmc.getCondVisibility(
                "Pvr.IsPlayingTv"
            ) or xbmc.Player().getPlayingFile().startswith("pvr://")
            if self.isPVR:
                self.__updatePVRTimes()
            else:
                self.watchedTime = xbmc.Player().getTime()
                self.videoDuration = xbmc.Player().getTotalTime()
        except Exception as e:
            logger.debug("Suddenly stopped watching item: %s" % str(e))
            self.__reset()
            return

        if self.videoDuration <= 0:
            self.videoDuration = DEFAULT_DURATIONS.get(data["type"], 1)

        self.curVideo = data
        self.playlistIndex = xbmc.PlayList(xbmc.PLAYLIST_VIDEO).getposition()
        if data.get("multi_episode_count", 0) > 1:
            self.isMultiPartEpisode = True
            # playback may have been resumed in a later part
            self.curMPEpisode = self._currentEpisode(
                self.__calculateWatchedPercent(), data["multi_episode_count"]
            )

        self.__setVideoInfo()
        if not self.curVideoInfo and not self.isPVR:
            logger.debug("Not enough information to scrobble, aborting.")
            self.__reset()
            return

        self.isPlaying = True
        self.__start()

    def __start(self) -> None:
        """Send the start of a video, and get what is needed to rate it at the end"""
        if not self.curVideoInfo:
            return
        media_type = self.curVideo["type"]
        summary = None
        if kodiUtilities.getSettingAsBool("scrobble_%s" % media_type):
            summary = (self.__scrobble("start") or {}).get(media_type)

        # live programmes are not rated
        if self.isPVR or not kodiUtilities.getSettingAsBool("rate_%s" % media_type):
            return
        logger.debug("Rating is enabled, pre-fetching summary information.")
        if not summary:
            if utilities.isMovie(media_type):
                summary = self.retrakapi.getSummary(media_type, self.curVideoInfo)
            else:
                summary = self.retrakapi.getSummary(
                    media_type,
                    self.retrakShowSummary,
                    self.curVideoInfo["season"],
                    self.curVideoInfo["number"],
                )
        if not summary:
            return
        try:
            rating = self.retrakapi.getRating(media_type, summary["item_id"])
        except ReTrakError as ex:
            logger.warning("Could not get the current rating: %s" % ex)
            return

        self.curVideoInfo["item_id"] = summary["item_id"]
        self.curVideoInfo["user_rating"] = rating
        for key in ("title", "year"):
            self.curVideoInfo[key] = summary.get(key) or self.curVideoInfo.get(key)
        if "id" in self.curVideo:
            if utilities.isMovie(media_type):
                self.curVideoInfo["movieid"] = self.curVideo["id"]
            elif self.isMultiPartEpisode:
                self.curVideoInfo["episodeid"] = self.curVideo["multi_episode_data"][
                    self.curMPEpisode
                ]
            else:
                self.curVideoInfo["episodeid"] = self.curVideo["id"]

    def __addVideoToRate(self) -> None:
        info = self.curVideoInfo
        # seeking back and forth can play a part more than once
        if info and info.get("item_id") not in [
            video.get("item_id") for video in self.videosToRate
        ]:
            self.videosToRate.append(info)

    def playbackResumed(self) -> None:
        if not self.isPlaying or self.isPVR:
            return

        logger.debug("playbackResumed()")
        if self.isPaused:
            logger.debug("Resumed after: %s" % (time.time() - self.pausedAt))
            self.pausedAt = 0
            self.isPaused = False
            self.__scrobble("start")

    def playbackPaused(self) -> None:
        if not self.isPlaying or self.isPVR:
            return

        logger.debug("playbackPaused()")
        logger.debug("Paused after: %s" % str(self.watchedTime))
        self.isPaused = True
        self.pausedAt = time.time()
        self.__scrobble("pause")

    def playbackSeek(self) -> None:
        if not self.isPlaying:
            return

        logger.debug("playbackSeek()")
        self.transitionCheck(isSeek=True)

    def playbackEnded(self) -> None:
        if not self.isPlaying:
            return

        logger.debug("playbackEnded()")
        try:
            if self.stopScrobbler:
                self.__stopWrongEpisode()
            elif self.watchedTime != 0 and "type" in self.curVideo:
                self.__scrobble("stop")
                if not self.isPVR:
                    self.__addVideoToRate()
                    ratingCheck(
                        self.curVideo["type"],
                        self.videosToRate,
                        self.watchedTime,
                        self.videoDuration,
                    )
        finally:
            self.__reset()

    def __calculateWatchedPercent(self) -> float:
        """Progress in the whole file"""
        if self.videoDuration <= 0:
            return 0
        return self.watchedTime / self.videoDuration * 100

    def __scrobble(self, status: str) -> Optional[Dict]:
        if not self.curVideoInfo:
            return None

        media_type = self.curVideo["type"]
        if not kodiUtilities.getSettingAsBool("scrobble_%s" % media_type):
            return None

        watchedPercent = self.__calculateWatchedPercent()
        if self.isMultiPartEpisode:
            count = self.curVideo["multi_episode_count"]
            logger.debug(
                "Multi-part episode, scrobbling part %d of %d."
                % (self.curMPEpisode + 1, count)
            )
            watchedPercent = watchedPercent * count - 100 * self.curMPEpisode

        response = self.retrakapi.scrobble(
            media_type,
            self.curVideoInfo,
            watchedPercent,
            status,
            show=self.retrakShowSummary,
        )
        logger.debug("Scrobble %s response: %s" % (status, response))
        if response is None:
            return None

        # Don't scrobble incorrect episode, episode numbers can differ from database.
        # ie Aired vs. DVD order. Use fuzzy logic to match episode title.
        if self.isPVR and utilities.isEpisode(media_type):
            title = self.curVideoInfo.get("title")
            found = response.get("episode", {}).get("title")
            # without an episode name the title is that of the show
            named = title and title != self.curVideo.get("showtitle")
            if named and found and not utilities._fuzzyMatch(title, found, 50.0):
                logger.debug(
                    "Scrobbled the wrong episode, stopping: %s != %s" % (title, found)
                )
                self.stopScrobbler = status != "stop"

        self.__scrobbleNotification(response)
        return response

    def __scrobbleNotification(self, response: Dict) -> None:
        if kodiUtilities.getSettingAsBool("scrobble_notification"):
            media_type = self.curVideo["type"]
            s = utilities.getFormattedItemName(
                media_type, response.get(media_type) or self.curVideoInfo
            )
            kodiUtilities.notification(kodiUtilities.getString(32015), s)
