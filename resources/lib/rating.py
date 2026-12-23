# -*- coding: utf-8 -*-
"""Module used to launch rating dialogues and send ratings to ReTrak"""

import xbmcaddon
import xbmcgui
from resources.lib import utilities
from resources.lib import kodiUtilities
from typing import Dict, List, Optional, Any
from resources.lib import globals
import logging

logger = logging.getLogger(__name__)

__addon__ = xbmcaddon.Addon("script.retrak")


def ratingCheck(
    media_type: str, items_to_rate: List[Dict], watched_time: float, total_time: float
) -> None:
    """Check if a video should be rated and if so launches the rating dialog"""
    logger.debug("Rating Check called for '%s'" % media_type)
    if not kodiUtilities.getSettingAsBool("rate_%s" % media_type):
        logger.debug("'%s' is configured to not be rated." % media_type)
        return
    if not items_to_rate or total_time <= 0:
        logger.debug("Nothing to rate, or the duration is unknown, aborting.")
        return
    watched = (watched_time / total_time) * 100
    if watched >= kodiUtilities.getSettingAsFloat("rate_min_view_time"):
        rateMedia(media_type, items_to_rate)
    else:
        logger.debug(
            "'%s' does not meet minimum view time for rating (watched: %0.2f%%, minimum: %0.2f%%)"
            % (
                media_type,
                watched,
                kodiUtilities.getSettingAsFloat("rate_min_view_time"),
            )
        )


def rateMedia(
    media_type: str,
    itemsToRate: List[Dict],
    unrate: bool = False,
    rating: Optional[int] = None,
) -> None:
    """Launches the rating dialog"""
    if not utilities.isValidMediaType(media_type):
        logger.debug("Not a valid media type")
        return

    for summary_info in itemsToRate:
        if "user_rating" not in summary_info:
            logger.debug("No user data")
            continue

        s = utilities.getFormattedItemName(media_type, summary_info)
        current = summary_info["user_rating"]

        logger.debug("Summary Info %s" % summary_info)

        if unrate:
            if current:
                logger.debug("'%s' is being unrated." % s)
                __rateOnReTrak(0, media_type, summary_info)
            else:
                logger.debug("'%s' has not been rated, so not unrating." % s)
            continue

        rerate = kodiUtilities.getSettingAsBool("rate_rerate")
        if current and not rerate:
            logger.debug("'%s' has already been rated." % s)
            kodiUtilities.notification(kodiUtilities.getString(32041), s)
            continue

        if rating is not None:
            if rating == current:
                logger.debug("'%s' already has a rating of '%d'." % (s, rating))
                kodiUtilities.notification(kodiUtilities.getString(32043), s)
            else:
                logger.debug(
                    "Rating for '%s' is being set to '%d' manually." % (s, rating)
                )
                __rateOnReTrak(rating, media_type, summary_info)
            continue

        gui = RatingDialog(
            "script-retrak-RatingDialog.xml",
            __addon__.getAddonInfo("path"),
            media_type,
            summary_info,
            rerate,
        )

        gui.doModal()
        if gui.rating:
            # choosing the current rating again removes it
            __rateOnReTrak(
                0 if gui.rating == current else gui.rating, media_type, summary_info
            )
        else:
            logger.debug("Rating dialog was closed with no rating.")

        del gui


def __rateOnReTrak(rating: int, media_type: str, media: Dict) -> None:
    """Set the rating on ReTrak and in the Kodi library, 0 removes it"""
    logger.debug("Sending rating (%s) to ReTrak" % rating)

    if rating:
        success = globals.retrakapi.addRating(media_type, media["item_id"], rating)
    else:
        success = globals.retrakapi.removeRating(media_type, media["item_id"])

    s = utilities.getFormattedItemName(media_type, media)
    if not success:
        kodiUtilities.notification(kodiUtilities.getString(32044), s)
        return

    # seasons have no user rating in Kodi
    methods = {
        "movie": ("VideoLibrary.SetMovieDetails", "movieid"),
        "show": ("VideoLibrary.SetTVShowDetails", "tvshowid"),
        "episode": ("VideoLibrary.SetEpisodeDetails", "episodeid"),
    }
    if media_type in methods:
        method, key = methods[media_type]
        if media.get(key):
            kodiUtilities.kodiJsonRequest(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": method,
                    "params": {key: media[key], "userrating": rating},
                }
            )

    kodiUtilities.notification(kodiUtilities.getString(32040 if rating else 32042), s)


class RatingDialog(xbmcgui.WindowXMLDialog):
    media_type: str
    media: Dict
    rating: Optional[int]
    rerate: bool
    default_rating: int

    buttons = {
        11030: 1,
        11031: 2,
        11032: 3,
        11033: 4,
        11034: 5,
        11035: 6,
        11036: 7,
        11037: 8,
        11038: 9,
        11039: 10,
    }

    focus_labels = {
        11030: 32028,
        11031: 32029,
        11032: 32030,
        11033: 32031,
        11034: 32032,
        11035: 32033,
        11036: 32034,
        11037: 32035,
        11038: 32036,
        11039: 32027,
    }

    def __init__(
        self,
        xmlFile: str,
        resourcePath: str,
        media_type: str,
        media: Dict,
        rerate: bool,
    ) -> None:
        self.media_type = media_type
        self.media = media
        self.rating = None
        self.rerate = rerate
        self.default_rating = kodiUtilities.getSettingAsInt("rating_default")

    def __new__(
        cls, xmlFile: str, resourcePath: str, media_type: str, media: Dict, rerate: bool
    ) -> Any:
        return super(RatingDialog, cls).__new__(cls, xmlFile, resourcePath)

    def onInit(self) -> None:
        s = utilities.getFormattedItemName(self.media_type, self.media)
        self.getControl(10012).setLabel(s)

        rateID = 11029 + self.default_rating
        if self.rerate and self.media["user_rating"]:
            rateID = 11029 + self.media["user_rating"]
        self.setFocus(self.getControl(rateID))

    def onClick(self, controlID: int) -> None:
        if controlID in self.buttons:
            self.rating = self.buttons[controlID]
            self.close()

    def onFocus(self, controlID: int) -> None:
        if controlID in self.focus_labels:
            s = kodiUtilities.getString(self.focus_labels[controlID])

            if self.rerate:
                if self.media["user_rating"] == self.buttons[controlID]:
                    if utilities.isMovie(self.media_type):
                        s = kodiUtilities.getString(32037)
                    elif utilities.isShow(self.media_type):
                        s = kodiUtilities.getString(32038)
                    elif utilities.isEpisode(self.media_type):
                        s = kodiUtilities.getString(32039)
                    elif utilities.isSeason(self.media_type):
                        s = kodiUtilities.getString(32132)
                    else:
                        pass

            self.getControl(10013).setLabel(s)
        else:
            self.getControl(10013).setLabel("")
