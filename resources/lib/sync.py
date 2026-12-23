# -*- coding: utf-8 -*-


import logging
from typing import Any, Callable, Dict, List

import xbmc
import xbmcgui
from resources.lib import kodiUtilities, syncEpisodes, syncMovies, utilities
from resources.lib.kodiUtilities import getSettingAsBool
from resources.lib.retrakapi import ReTrakError

progress = xbmcgui.DialogProgress()
logger = logging.getLogger(__name__)

KODI_BATCH_SIZE = 50
# the server may have to look up every item of a request at TMDB first
UPLOAD_BATCH_SIZES = {"movies": 50, "shows": 10}


class Sync:
    retrakapi: Any = None
    show_progress: bool = False
    progress_open: bool = False
    run_silent: bool = False
    library: str = "all"
    sync_on_update: bool = False
    notify: bool = False
    notify_during_playback: bool = False

    def __init__(
        self,
        show_progress: bool = False,
        run_silent: bool = False,
        library: str = "all",
        api: Any = None,
    ) -> None:
        self.retrakapi = api
        self.show_progress = show_progress
        self.run_silent = run_silent
        self.library = library
        if self.show_progress and self.run_silent:
            logger.debug("Sync is being run silently.")
        self.sync_on_update = getSettingAsBool("sync_on_update")
        self.notify = getSettingAsBool("show_sync_notifications")
        self.notify_during_playback = not getSettingAsBool(
            "hide_notifications_playback"
        )

    def __syncCheck(self, media_type: str) -> bool:
        return (
            self.__syncCollectionCheck(media_type)
            or self.__syncWatchedCheck(media_type)
            or self.__syncPlaybackCheck(media_type)
            or self.__syncRatingsCheck()
        )

    def __syncPlaybackCheck(self, media_type: str) -> bool:
        if media_type == "movies":
            return getSettingAsBool("retrak_movie_playback")
        else:
            return getSettingAsBool("retrak_episode_playback")

    def __syncCollectionCheck(self, media_type: str) -> bool:
        if media_type == "movies":
            return getSettingAsBool("add_movies_to_retrak") or getSettingAsBool(
                "clean_retrak_movies"
            )
        else:
            return getSettingAsBool("add_episodes_to_retrak") or getSettingAsBool(
                "clean_retrak_episodes"
            )

    def __syncRatingsCheck(self) -> bool:
        return getSettingAsBool("retrak_sync_ratings")

    def __syncWatchedCheck(self, media_type: str) -> bool:
        if media_type == "movies":
            return getSettingAsBool("retrak_movie_playcount") or getSettingAsBool(
                "kodi_movie_playcount"
            )
        else:
            return getSettingAsBool("retrak_episode_playcount") or getSettingAsBool(
                "kodi_episode_playcount"
            )

    @property
    def show_notification(self) -> bool:
        return (
            not self.show_progress
            and self.sync_on_update
            and self.notify
            and (self.notify_during_playback or not xbmc.Player().isPlayingVideo())
        )

    def sync(self) -> None:
        logger.debug("Starting synchronization with ReTrak")
        try:
            self.__syncLibraries()
        except Exception as ex:
            # nothing else reports errors of the sync thread
            if isinstance(ex, ReTrakError):
                logger.error("[Sync] Stopped: %s" % ex)
            else:
                logger.error(utilities.createError(ex))
            if (self.show_progress and not self.run_silent) or self.show_notification:
                kodiUtilities.notification("ReTrak", kodiUtilities.getString(32194))
        finally:
            self.closeProgress()
        logger.debug("[Sync] Finished synchronization with ReTrak")

    def __syncLibraries(self) -> None:
        for library, run in (
            ("movies", syncMovies.SyncMovies),
            ("episodes", syncEpisodes.SyncEpisodes),
        ):
            if self.library not in ("all", library):
                logger.debug("[Sync] Skipping %s for this manual sync." % library)
            elif not self.__syncCheck(library):
                logger.debug("[Sync] Syncing %s is disabled, skipping." % library)
            else:
                run(self)
                if self.IsCanceled():
                    return

    def openProgress(self, title: str) -> None:
        self.closeProgress()
        if self.show_progress and not self.run_silent:
            progress.create(title, "")
            self.progress_open = True

    def closeProgress(self) -> None:
        # Kodi raises an error for a dialog that was not created
        if self.progress_open:
            self.progress_open = False
            progress.close()

    def upload(
        self,
        send: Callable[[Dict], None],
        media_type: str,
        items: List[Dict],
        fromPercent: int,
        toPercent: int,
    ) -> bool:
        """Send items to ReTrak in batches, returns False if the user canceled"""
        done = 0
        for batch in utilities.chunks(items, UPLOAD_BATCH_SIZES[media_type]):
            if self.IsCanceled():
                return False
            send({media_type: batch})
            done += len(batch)
            self.UpdateProgress(
                int(fromPercent + done / len(items) * (toPercent - fromPercent))
            )
        return True

    def updateKodi(
        self,
        method: str,
        updates: List[Dict],
        fromPercent: int,
        toPercent: int,
        message: int,
    ) -> bool:
        """Write to the Kodi library in batches, returns False if the user canceled"""
        requests = [
            {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
            for i, params in enumerate(updates)
        ]
        done = 0
        for batch in utilities.chunks(requests, KODI_BATCH_SIZE):
            if self.IsCanceled():
                return False
            done += len(batch)
            self.UpdateProgress(
                int(fromPercent + done / len(updates) * (toPercent - fromPercent)),
                line2=kodiUtilities.getString(message) % (done, len(updates)),
            )
            for response in kodiUtilities.kodiJsonRequest(batch) or []:
                if "error" in response:
                    logger.warning("[Sync] %s failed: %s" % (method, response["error"]))
        return True

    @staticmethod
    def resumePoint(runtime: float, percent: float) -> Dict:
        return {"position": runtime / 100.0 * percent, "total": runtime}

    def IsCanceled(self) -> bool:
        if self.show_progress and not self.run_silent and progress.iscanceled():
            logger.debug("Sync was canceled by user.")
            return True
        else:
            return False

    def UpdateProgress(self, *args: Any, **kwargs: Any) -> None:
        if self.show_progress and not self.run_silent:
            line1 = ""
            line2 = ""
            line3 = ""

            if "line1" in kwargs:
                line1 = kwargs["line1"]

            if "line2" in kwargs:
                line2 = kwargs["line2"]

            if "line3" in kwargs:
                line3 = kwargs["line3"]

            percent = args[0]
            message = f"{line1}\n{line2}\n{line3}"
            progress.update(percent, message)
