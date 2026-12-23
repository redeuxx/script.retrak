# -*- coding: utf-8 -*-
import threading
import logging
from typing import Any, Dict, Optional, Callable
import xbmc
import time
import xbmcgui
import re
import urllib.parse

from resources.lib import globals
from resources.lib import sqlitequeue
from resources.lib import utilities
from resources.lib import kodiUtilities
from resources.lib.rating import rateMedia
from resources.lib.scrobbler import Scrobbler
from resources.lib.sync import Sync
from resources.lib.retrakapi import ReTrakAPI, ReTrakError

logger = logging.getLogger(__name__)


class ReTrakService:
    scrobbler: Optional[Scrobbler] = None
    updateTagsThread: Optional[threading.Thread] = None
    syncThread: Optional[threading.Thread] = None
    dispatchQueue: sqlitequeue.SqliteQueue = sqlitequeue.SqliteQueue()

    def _dispatchQueue(self, data: Dict) -> None:
        logger.debug("Queuing for dispatch: %s" % data)
        self.dispatchQueue.append(data)

    def _dispatch(self, data: Dict) -> None:
        try:
            logger.debug("Dispatch: %s" % data)
            action = data["action"]
            if action == "started":
                del data["action"]
                self.scrobbler.playbackStarted(data)
            elif action == "ended" or action == "stopped":
                self.scrobbler.playbackEnded()
            elif action == "paused":
                self.scrobbler.playbackPaused()
            elif action == "resumed":
                self.scrobbler.playbackResumed()
            elif action == "seek" or action == "seekchapter":
                self.scrobbler.playbackSeek()
            elif action == "scanFinished":
                if kodiUtilities.getSettingAsBool("sync_on_update"):
                    logger.debug("Performing sync after library update.")
                    self.doSync()
            elif action == "databaseCleaned":
                if kodiUtilities.getSettingAsBool("sync_on_update") and (
                    kodiUtilities.getSettingAsBool("clean_retrak_movies")
                    or kodiUtilities.getSettingAsBool("clean_retrak_episodes")
                ):
                    logger.debug("Performing sync after library clean.")
                    self.doSync()
            elif action == "markWatched":
                del data["action"]
                self.doMarkWatched(data)
            elif action == "manualRating":
                ratingData = data["ratingData"]
                self.doManualRating(ratingData)
            elif action == "addtowatchlist":  # add to watchlist
                del data["action"]
                self.doAddToWatchlist(data)
            elif action == "manualSync":
                logger.debug("Performing a manual sync.")
                self.doSync(manual=True, silent=data["silent"], library=data["library"])
            elif action == "settings":
                kodiUtilities.showSettings()
            elif action == "settingsChanged":
                self.initApi()
            else:
                logger.debug("Unknown dispatch action, '%s'." % action)
        except Exception as ex:
            message = utilities.createError(ex)
            logger.fatal(message)

    def initApi(self) -> None:
        globals.retrakapi = ReTrakAPI()
        if self.scrobbler:
            self.scrobbler.retrakapi = globals.retrakapi

    def run(self) -> None:
        startup_delay = kodiUtilities.getSettingAsInt("startup_delay")
        if startup_delay:
            logger.debug("Delaying startup by %d seconds." % startup_delay)
            xbmc.sleep(startup_delay * 1000)

        logger.debug("Service thread starting.")

        # purge queue before doing anything
        self.dispatchQueue.purge()

        # setup event driven classes
        self.Player = ReTrakPlayer(action=self._dispatchQueue)
        self.Monitor = ReTrakMonitor(action=self._dispatchQueue)

        self.initApi()

        # init sync thread
        self.syncThread = syncThread()

        # init scrobbler class
        self.scrobbler = Scrobbler(globals.retrakapi)

        # start loop for events
        while not self.Monitor.abortRequested():
            while len(self.dispatchQueue) and (not self.Monitor.abortRequested()):
                data = self.dispatchQueue.get()
                logger.debug("Queued dispatch: %s" % data)
                self._dispatch(data)

            try:
                if xbmc.Player().isPlayingVideo():
                    self.scrobbler.transitionCheck()
            except Exception as ex:
                # playback can stop at any time, this must not end the service
                logger.error(utilities.createError(ex))

            if self.Monitor.waitForAbort(1):
                # Abort was requested while waiting. We should exit
                break

        # we are shutting down
        logger.debug("Beginning shut down.")

        # delete player/monitor
        del self.Player
        del self.Monitor

        # check if sync thread is running, if so, join it.
        if self.syncThread.is_alive():
            self.syncThread.join()

    def doManualRating(self, data: Dict) -> None:
        action = data["action"]
        media_type = data["media_type"]

        if not utilities.isValidMediaType(media_type):
            logger.debug(
                "doManualRating(): Invalid media type '%s' passed for manual %s."
                % (media_type, action)
            )
            return

        if action not in ["rate", "unrate"]:
            logger.debug("doManualRating(): Unknown action passed.")
            return

        logger.debug("doManualRating(): %s" % data)
        ids = (
            data.get("video_ids")
            or utilities.guessBestReTrakId(str(data.get("video_id")), media_type)[0]
        )
        api = globals.retrakapi
        summaryInfo = api.getSummary(
            media_type,
            {"ids": ids, "title": data.get("title"), "year": data.get("year")},
            data.get("season"),
            data.get("episode"),
        )
        try:
            if summaryInfo:
                summaryInfo["user_rating"] = api.getRating(
                    media_type, summaryInfo["item_id"]
                )
        except ReTrakError as ex:
            logger.warning("doManualRating(): %s" % ex)
            summaryInfo = None
        if not summaryInfo:
            kodiUtilities.notification(
                kodiUtilities.getString(32044), data.get("title") or ""
            )
            return

        id_keys = {"movie": "movieid", "show": "tvshowid", "episode": "episodeid"}
        if media_type in id_keys:
            summaryInfo[id_keys[media_type]] = data.get("dbid")

        rateMedia(
            media_type,
            [summaryInfo],
            unrate=action == "unrate",
            rating=data.get("rating"),
        )

    def doAddToWatchlist(self, data: Dict) -> None:
        media_type = data["media_type"]
        logger.debug("doAddToWatchlist(): %s" % data)

        summaryInfo = globals.retrakapi.getSummary(
            media_type, data, data.get("season"), data.get("number")
        )
        success = summaryInfo is not None and globals.retrakapi.addToWatchlist(
            media_type, summaryInfo["item_id"]
        )
        kodiUtilities.notification(
            kodiUtilities.getString(32165 if success else 32166),
            utilities.getFormattedItemName(media_type, summaryInfo or data),
        )

    def doMarkWatched(self, data: Dict) -> None:
        media_type = data["media_type"]
        logger.debug("doMarkWatched(): %s" % data)
        api = globals.retrakapi

        # seasons and episodes are found through their show
        lookup_type = "movie" if utilities.isMovie(media_type) else "show"
        summaryInfo = api.getSummary(lookup_type, data)
        s = utilities.getFormattedItemName(media_type, dict(summaryInfo or {}, **data))
        added = 0
        try:
            if not summaryInfo:
                raise ReTrakError("%s not found" % lookup_type)
            if utilities.isMovie(media_type):
                if not api.isWatched(summaryInfo["item_id"]):
                    added = api.addMoviesToHistory([data])
            else:
                if utilities.isShow(media_type):
                    # the queue stores the season numbers as strings
                    seasons = {int(k): v for k, v in data["seasons"].items()}
                elif utilities.isSeason(media_type):
                    seasons = {data["season"]: data["episodes"]}
                else:
                    seasons = {data["season"]: [data["number"]]}
                show = {
                    "ids": data["ids"],
                    "title": data.get("title"),
                    "year": data.get("year"),
                    "seasons": [
                        {"number": k, "episodes": [{"number": n} for n in v]}
                        for k, v in seasons.items()
                    ],
                }
                added = api.addShowsToHistory([show])
        except ReTrakError as ex:
            logger.warning("doMarkWatched(): %s" % ex)
            kodiUtilities.notification(kodiUtilities.getString(32114), s)
            return

        if not added:
            logger.debug("doMarkWatched(): '%s' is already watched or unknown." % s)
            return
        if utilities.isShow(media_type) or utilities.isSeason(media_type):
            s = kodiUtilities.getString(32115) % (added, s)
        kodiUtilities.notification(kodiUtilities.getString(32113), s)

    def doSync(
        self, manual: bool = False, silent: bool = False, library: str = "all"
    ) -> None:
        # two syncs at once would add the same plays twice
        if self.syncThread and self.syncThread.is_alive():
            logger.debug("There already is a sync in progress.")
            if manual and not silent:
                kodiUtilities.notification("ReTrak", kodiUtilities.getString(32195))
            return
        self.syncThread = syncThread(manual, silent, library)
        self.syncThread.start()


class syncThread(threading.Thread):
    _isManual: bool = False
    _runSilent: bool = False
    _library: str = "all"

    def __init__(
        self, isManual: bool = False, runSilent: bool = False, library: str = "all"
    ) -> None:
        threading.Thread.__init__(self)
        self.name = "retrak-sync"
        self._isManual = isManual
        self._runSilent = runSilent
        self._library = library

    def run(self) -> None:
        sync = Sync(
            show_progress=self._isManual,
            run_silent=self._runSilent,
            library=self._library,
            api=globals.retrakapi,
        )
        sync.sync()


class ReTrakMonitor(xbmc.Monitor):
    action: Callable[[Dict], None]
    scanning_video: bool = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.action = kwargs["action"]
        # xbmc.getCondVisibility('Library.IsScanningVideo') returns false when cleaning during update...
        self.scanning_video = False
        logger.debug("[ReTrakMonitor] Initalized.")

    # called when the user saved the add-on settings
    def onSettingsChanged(self) -> None:
        self.action({"action": "settingsChanged"})

    def onNotification(self, sender: str, method: str, data: str) -> None:
        # method looks like Other.NEXTUPWATCHEDSIGNAL
        if "." not in method or method.split(".")[1].upper() != "NEXTUPWATCHEDSIGNAL":
            return

        logger.debug("Callback received - Upnext skipped to the next episode")
        data = {"action": "ended"}
        self.action(data)

    # called when database gets updated and return video or music to indicate which DB has been changed
    def onScanFinished(self, database: str) -> None:
        if database == "video":
            self.scanning_video = False
            logger.debug("[ReTrakMonitor] onScanFinished(database: %s)" % database)
            data = {"action": "scanFinished"}
            self.action(data)

    # called when database update starts and return video or music to indicate which DB is being updated
    def onDatabaseScanStarted(self, database: str) -> None:
        if database == "video":
            self.scanning_video = True
            logger.debug(
                "[ReTrakMonitor] onDatabaseScanStarted(database: %s)" % database
            )

    def onCleanFinished(self, database: str) -> None:
        if database == "video" and not self.scanning_video:  # Ignore clean on update.
            data = {"action": "databaseCleaned"}
            self.action(data)


class ReTrakPlayer(xbmc.Player):
    _playing: bool = False
    plIndex: Optional[int] = None
    action: Callable[[Dict], None]
    type: Optional[str] = None
    id: Optional[int] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.action = kwargs["action"]
        logger.debug("[ReTrakPlayer] Initalized.")

    # called when kodi starts playing a file
    def onAVStarted(self) -> None:
        xbmc.sleep(1000)
        self.type = None
        self.id = None

        # take the user start scrobble offset into account
        scrobbleStartOffset = (
            kodiUtilities.getSettingAsInt("scrobble_start_offset") * 60
        )
        if scrobbleStartOffset > 0:
            waitFor = 10
            waitedFor = 0
            # check each 10 seconds if we can abort or proceed
            while scrobbleStartOffset > waitedFor:
                waitedFor += waitFor
                time.sleep(waitFor)
                if not self.isPlayingVideo():
                    logger.debug(
                        "[ReTrakPlayer] Playback stopped before reaching the scrobble offset"
                    )
                    return

        # only do anything if we're playing a video
        if self.isPlayingVideo():
            # get item data from json rpc
            activePlayers = kodiUtilities.kodiJsonRequest(
                {"jsonrpc": "2.0", "method": "Player.GetActivePlayers", "id": 1}
            )
            logger.debug(
                "[ReTrakPlayer] onAVStarted() - activePlayers: %s" % activePlayers
            )
            if not activePlayers:
                return
            playerId = int(activePlayers[0]["playerid"])
            logger.debug(
                "[ReTrakPlayer] onAVStarted() - Doing Player.GetItem kodiJsonRequest"
            )
            result = kodiUtilities.kodiJsonRequest(
                {
                    "jsonrpc": "2.0",
                    "method": "Player.GetItem",
                    "params": {
                        "playerid": playerId,
                        "properties": ["customproperties"],
                    },
                    "id": 1,
                }
            )
            if result:
                logger.debug("[ReTrakPlayer] onAVStarted() - %s" % result)
                # check for exclusion
                _filename = None
                try:
                    _filename = self.getPlayingFile()
                except:  # noqa: E722
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - Exception trying to get playing filename, player suddenly stopped."
                    )
                    return

                custom_proprties = result["item"].get("customproperties")
                if custom_proprties and "script.retrak.exclude" in custom_proprties:
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - '%s' has exclusion property, ignoring."
                        % _filename
                    )
                    return

                if kodiUtilities.checkExclusion(_filename):
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - '%s' is in exclusion settings, ignoring."
                        % _filename
                    )
                    return

                if kodiUtilities.getSettingAsBool("scrobble_mythtv_pvr"):
                    logger.debug(
                        "[ReTrakPlayer] Setting is enabled to try scrobbling mythtv pvr recording, if necessary."
                    )

                self.type = result["item"]["type"]
                data = {"action": "started"}
                # check type of item
                if "id" not in result["item"] or self.type == "channel":
                    # get non-library details by infolabel (ie. PVR, plugins, etc.)
                    self.type, data = kodiUtilities.getInfoLabelDetails(result)
                    if not data:
                        return
                elif self.type == "episode" or self.type == "movie":
                    # get library id
                    self.id = result["item"]["id"]
                    data["id"] = self.id
                    data["type"] = self.type

                    if self.type == "episode":
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - Doing multi-part episode check."
                        )
                        result = kodiUtilities.kodiJsonRequest(
                            {
                                "jsonrpc": "2.0",
                                "method": "VideoLibrary.GetEpisodeDetails",
                                "params": {
                                    "episodeid": self.id,
                                    "properties": [
                                        "tvshowid",
                                        "season",
                                        "episode",
                                        "file",
                                    ],
                                },
                                "id": 1,
                            }
                        )
                        if result:
                            logger.debug("[ReTrakPlayer] onAVStarted() - %s" % result)
                            tvshowid = int(result["episodedetails"]["tvshowid"])
                            season = int(result["episodedetails"]["season"])
                            currentfile = result["episodedetails"]["file"]

                            result = kodiUtilities.kodiJsonRequest(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "VideoLibrary.GetEpisodes",
                                    "params": {
                                        "tvshowid": tvshowid,
                                        "season": season,
                                        "properties": ["episode", "file"],
                                        "sort": {"method": "episode"},
                                    },
                                    "id": 1,
                                }
                            )
                            if result:
                                logger.debug(
                                    "[ReTrakPlayer] onAVStarted() - %s" % result
                                )
                                # make sure episodes array exists in results
                                if "episodes" in result:
                                    multi = [
                                        episode["episodeid"]
                                        for episode in result["episodes"]
                                        if episode["file"] == currentfile
                                    ]
                                    if len(multi) > 1:
                                        data["multi_episode_data"] = multi
                                        data["multi_episode_count"] = len(multi)
                                        logger.debug(
                                            "[ReTrakPlayer] onAVStarted() - This episode is part of a multi-part episode."
                                        )
                                    else:
                                        logger.debug(
                                            "[ReTrakPlayer] onAVStarted() - This is a single episode."
                                        )
                elif (
                    kodiUtilities.getSettingAsBool("scrobble_mythtv_pvr")
                    and self.type == "unknown"
                    and result["item"]["label"]
                ):
                    # If we have label/id but no show type, then this might be a PVR recording.

                    # DEBUG INFO: This code is useful when trying to figure out what info is available. Many of the fields
                    # that you'd expect (TVShowTitle, episode, season, etc) are always blank. In Kodi v15, we got the show
                    # and episode name in the VideoPlayer label. In v16, that's gone, but the Player.Filename infolabel
                    # is populated with several interesting things. If these things change in future versions, uncommenting
                    # this code will hopefully provide some useful info in the debug log.
                    # logger.debug("[ReTrakPlayer] onAVStarted() - TEMP Checking all videoplayer infolabels.")
                    # for il in ['VideoPlayer.Time','VideoPlayer.TimeRemaining','VideoPlayer.TimeSpeed','VideoPlayer.Duration','VideoPlayer.Title','VideoPlayer.TVShowTitle','VideoPlayer.Season','VideoPlayer.Episode','VideoPlayer.Genre','VideoPlayer.Director','VideoPlayer.Country','VideoPlayer.Year','VideoPlayer.Rating','VideoPlayer.UserRating','VideoPlayer.Votes','VideoPlayer.RatingAndVotes','VideoPlayer.mpaa',VideoPlayer.EpisodeName','VideoPlayer.PlaylistPosition','VideoPlayer.PlaylistLength','VideoPlayer.Cast','VideoPlayer.CastAndRole','VideoPlayer.Album','VideoPlayer.Artist','VideoPlayer.Studio','VideoPlayer.Writer','VideoPlayer.Tagline','VideoPlayer.PlotOutline','VideoPlayer.Plot','VideoPlayer.LastPlayed','VideoPlayer.PlayCount','VideoPlayer.VideoCodec','VideoPlayer.VideoResolution','VideoPlayer.VideoAspect','VideoPlayer.AudioCodec','VideoPlayer.AudioChannels','VideoPlayer.AudioLanguage','VideoPlayer.SubtitlesLanguage','VideoPlayer.StereoscopicMode','VideoPlayer.EndTime','VideoPlayer.NextTitle','VideoPlayer.NextGenre','VideoPlayer.NextPlot','VideoPlayer.NextPlotOutline','VideoPlayer.NextStartTime','VideoPlayer.NextEndTime','VideoPlayer.NextDuration','VideoPlayer.ChannelName','VideoPlayer.ChannelNumber','VideoPlayer.SubChannelNumber','VideoPlayer.ChannelNumberLabel','VideoPlayer.ChannelGroup','VideoPlayer.ParentalRating','Player.FinishTime','Player.FinishTime(format)','Player.Chapter','Player.ChapterCount','Player.Time','Player.Time(format)','Player.TimeRemaining','Player.TimeRemaining(format)','Player.Duration','Player.Duration(format)','Player.SeekTime','Player.SeekOffset','Player.SeekOffset(format)','Player.SeekStepSize','Player.ProgressCache','Player.Folderpath','Player.Filenameandpath','Player.StartTime','Player.StartTime(format)','Player.Title','Player.Filename']:
                    #    logger.debug("[ReTrakPlayer] TEMP %s : %s" % (il, xbmc.getInfoLabel(il)))
                    # for k,v in result.items():
                    #    logger.debug("[ReTrakPlayer] onAVStarted() - result - %s : %s" % (k,v))
                    # for k,v in result['item'].items():
                    #    logger.debug("[ReTrakPlayer] onAVStarted() - result.item - %s : %s" % (k,v))

                    # As of Kodi v17, many of the VideoPlayer labels are populated by the MythTV PVR addon, though sadly this
                    # does not include IMDB number. That means we're still stuck using the show title/episode name to look up
                    # IDs to feed to the scrobbler. Still, much easier than previous versions!
                    foundShowName = xbmc.getInfoLabel("VideoPlayer.Title")
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - Found VideoPlayer.Title: %s"
                        % foundShowName
                    )
                    foundEpisodeName = xbmc.getInfoLabel("VideoPlayer.EpisodeName")
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - Found VideoPlayer.EpisodeName: %s"
                        % foundEpisodeName
                    )
                    if foundShowName and foundEpisodeName:
                        # If the show/episode are populated, we can skip all the mess of trying to extract the info from the
                        # Player.Filename infolabel.
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - Got info from VideoPlayer labels"
                        )
                    else:
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - No love from VideoPlayer labels, trying Player.Filename infolabel"
                        )
                        # If that didn't work, we can fall back on the Player.Filename infolabel. It shows up like this:
                        # (v16) ShowName [sXXeYY ](year) EpisodeName, channel, PVRFileName
                        # (v17) ShowName [sXXeYY ](year) EpisodeName, channel, date, PVRFileName
                        # The season and episode info may or may not be present. Also, sometimes there are some URL encodings
                        # (i.e. %20 instead of space) so those need removing. For example:
                        # Powerless s01e08 (2017)%20Green%20Furious, TV%20(WOOD%20TV), 20170414_003000, 1081_1492129800_4e1.pvr
                        # DC's Legends of Tomorrow (2016) Pilot, Part 2, TV (CW W MI), 20160129_010000, 1081_1492129800_4e1.pvr
                        foundLabel = urllib.parse.unquote(
                            xbmc.getInfoLabel("Player.Filename")
                        )
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - Found unknown video type with label: %s. Might be a PVR episode, searching ReTrak for it."
                            % foundLabel
                        )
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - After urllib.unquote: %s."
                            % foundLabel
                        )
                        splitLabel = foundLabel.rsplit(", ", 3)
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - Post-split of label: %s "
                            % splitLabel
                        )
                        if len(splitLabel) != 4:
                            logger.debug(
                                "[ReTrakPlayer] onAVStarted() - Label doesn't have the ShowName sXXeYY (year) EpisodeName, channel, date, PVRFileName format that was expected. Might be the v16 version with no date instead."
                            )
                            splitLabel = foundLabel.rsplit(", ", 2)
                            logger.debug(
                                "[ReTrakPlayer] onAVStarted() - Post-split of label: %s "
                                % splitLabel
                            )
                            if len(splitLabel) != 3:
                                logger.debug(
                                    "[ReTrakPlayer] onAVStarted() - Label doesn't have the ShowName sXXeYY (year) EpisodeName, channel, PVRFileName format that was expected. Giving up."
                                )
                                return
                        foundShowAndEpInfo = splitLabel[0]
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - show plus episode info: %s"
                            % foundShowAndEpInfo
                        )
                        splitShowAndEpInfo = re.split(
                            r" (s\d\de\d\d)? ?\((\d\d\d\d)\) ",
                            foundShowAndEpInfo,
                            maxsplit=1,
                        )
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - Post-split of show plus episode info: %s "
                            % splitShowAndEpInfo
                        )
                        if len(splitShowAndEpInfo) != 4:
                            logger.debug(
                                "[ReTrakPlayer] onAVStarted() - Show plus episode info doesn't have the ShowName sXXeYY (year) EpisodeName format that was expected. Giving up."
                            )
                            return
                        foundShowName = splitShowAndEpInfo[0]
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - using show name: %s"
                            % foundShowName
                        )
                        foundEpisodeName = splitShowAndEpInfo[3]
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - using episode name: %s"
                            % foundEpisodeName
                        )
                    # The names have to be turned into an id, a season, and an episode number.
                    try:
                        found = globals.retrakapi.findEpisodeByTitle(
                            foundShowName, foundEpisodeName
                        )
                    except ReTrakError as ex:
                        logger.warning("[ReTrakPlayer] onAVStarted() - %s" % ex)
                        found = None
                    if not found:
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - Couldn't get info for this show and episode. Skipping."
                        )
                        return
                    self.type = "episode"
                    data["type"] = "episode"
                    data["title"] = foundEpisodeName
                    data["showtitle"] = foundShowName
                    data["video_ids"], data["season"], data["episode"] = found
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - Playing a non-library 'episode' : show %s, season: %d, episode: %d"
                        % (data["video_ids"], data["season"], data["episode"])
                    )
                else:
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - Video type '%s' unrecognized, skipping."
                        % self.type
                    )
                    return

                pl = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
                plSize = len(pl)
                if plSize > 1:
                    pos = pl.getposition()
                    if self.plIndex is not None:
                        logger.debug(
                            "[ReTrakPlayer] onAVStarted() - User manually skipped to next (or previous) video, forcing playback ended event."
                        )
                        self.onPlayBackEnded()
                    self.plIndex = pos
                    logger.debug(
                        "[ReTrakPlayer] onAVStarted() - Playlist contains %d item(s), and is currently on item %d"
                        % (plSize, (pos + 1))
                    )

                self._playing = True

                # send dispatch
                self.action(data)

    # called when kodi stops playing a file
    def onPlayBackEnded(self) -> None:
        xbmcgui.Window(10000).clearProperty("script.retrak.ids")
        xbmcgui.Window(10000).clearProperty("script.retrak.paused")
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackEnded() - %s" % self.isPlayingVideo()
            )
            self._playing = False
            self.plIndex = None
            data = {"action": "ended"}
            self.action(data)

    # called when user stops kodi playing a file
    def onPlayBackStopped(self) -> None:
        xbmcgui.Window(10000).clearProperty("script.retrak.ids")
        xbmcgui.Window(10000).clearProperty("script.retrak.paused")
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackStopped() - %s" % self.isPlayingVideo()
            )
            self._playing = False
            self.plIndex = None
            data = {"action": "stopped"}
            self.action(data)

    # called when user pauses a playing file
    def onPlayBackPaused(self) -> None:
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackPaused() - %s" % self.isPlayingVideo()
            )
            data = {"action": "paused"}
            self.action(data)

    # called when user resumes a paused file
    def onPlayBackResumed(self) -> None:
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackResumed() - %s" % self.isPlayingVideo()
            )
            data = {"action": "resumed"}
            self.action(data)

    # called when user queues the next item
    def onQueueNextItem(self) -> None:
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onQueueNextItem() - %s" % self.isPlayingVideo()
            )

    # called when players speed changes. (eg. user FF/RW)
    def onPlayBackSpeedChanged(self, speed: int) -> None:
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackSpeedChanged(speed: %s) - %s"
                % (str(speed), self.isPlayingVideo())
            )

    # called when user seeks to a time
    def onPlayBackSeek(self, time: int, offset: int) -> None:
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackSeek(time: %s, offset: %s) - %s"
                % (str(time), str(offset), self.isPlayingVideo())
            )
            data = {"action": "seek", "time": time, "offset": offset}
            self.action(data)

    # called when user performs a chapter seek
    def onPlayBackSeekChapter(self, chapter: int) -> None:
        if self._playing:
            logger.debug(
                "[ReTrakPlayer] onPlayBackSeekChapter(chapter: %s) - %s"
                % (str(chapter), self.isPlayingVideo())
            )
            data = {"action": "seekchapter", "chapter": chapter}
            self.action(data)
