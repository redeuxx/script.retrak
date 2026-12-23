# -*- coding: utf-8 -*-
import xbmc
import sys
import logging
from resources.lib import utilities
from resources.lib import kodiUtilities
from resources.lib import sqlitequeue
from typing import Dict, List, Optional
from resources.lib.retrakContextMenu import retrakContextMenu

logger = logging.getLogger(__name__)


def __getArguments() -> Dict:
    data = None
    default_actions = {0: "sync"}
    if len(sys.argv) == 1:
        data = {"action": default_actions[0]}
    else:
        data = {}
        for item in sys.argv:
            values = item.split("=")
            if len(values) == 2:
                data[values[0].lower()] = values[1]
        data["action"] = data.get("action", default_actions[0]).lower()

    return data


def __getSelectedId() -> int:
    # empty for items that are not in the library, -1 is never found
    return int(xbmc.getInfoLabel("ListItem.DBID") or -1)


def __getSelectedItem(media_type: str) -> Optional[Dict]:
    """The selected library item. For seasons and episodes the ids and title are those of the show"""
    dbid = __getSelectedId()
    if utilities.isMovie(media_type):
        details = kodiUtilities.getMovieDetailsFromKodi(
            dbid, ["imdbnumber", "uniqueid", "title", "year", "playcount"]
        )
        if not details:
            return None
        return {
            "media_type": media_type,
            "ids": details.get("uniqueid"),
            "title": details["title"],
            "year": details["year"],
            "playcount": details["playcount"],
        }

    item = {"media_type": media_type}
    show_id = dbid
    if utilities.isEpisode(media_type):
        details = kodiUtilities.getEpisodeDetailsFromKodi(
            dbid, ["season", "episode", "tvshowid", "playcount"]
        )
        if not details:
            return None
        show_id = details["tvshowid"]
        item.update(
            season=details["season"],
            number=details["episode"],
            playcount=details["playcount"],
        )
    elif utilities.isSeason(media_type):
        details = kodiUtilities.getSeasonDetailsFromKodi(dbid, ["tvshowid", "season"])
        if not details:
            return None
        show_id = details["tvshowid"]
        item["season"] = details["season"]

    show = kodiUtilities.getShowDetailsFromKodi(
        show_id, ["title", "year", "imdbnumber", "uniqueid"]
    )
    if not show:
        return None
    item.update(
        tvshowid=show_id,
        ids=show.get("uniqueid"),
        title=show["title"],
        year=show["year"],
    )
    return item


def __getUnwatchedEpisodes(item: Dict) -> Dict[int, List[int]]:
    """Numbers of the unwatched episodes of a show or season, by season"""
    params = {
        "tvshowid": item["tvshowid"],
        "properties": ["season", "episode", "playcount"],
    }
    if "season" in item:
        params["season"] = item["season"]
    result = kodiUtilities.kodiJsonRequest(
        {
            "jsonrpc": "2.0",
            "method": "VideoLibrary.GetEpisodes",
            "params": params,
            "id": 0,
        }
    )
    seasons = {}
    for episode in (result or {}).get("episodes", []):
        if episode["playcount"] == 0:
            seasons.setdefault(episode["season"], []).append(episode["episode"])
    return seasons


def run() -> None:
    args = __getArguments()
    data = {}

    xbmc.log("start retrak with arguments: %s" % args, xbmc.LOGINFO)

    if args["action"] == "contextmenu":
        buttons = []
        media_type = kodiUtilities.getMediaType()

        if media_type in ["movie", "show", "season", "episode"]:
            buttons.append("rate")
            buttons.append("togglewatched")
            buttons.append("addtowatchlist")

        buttons.append("sync")

        contextMenu = retrakContextMenu(media_type=media_type, buttons=buttons)
        contextMenu.doModal()
        _action = contextMenu.action
        del contextMenu

        if _action is None:
            return

        logger.debug("'%s' selected from retrak.tv action menu" % _action)
        args["action"] = _action

    if args["action"] == "sync":
        data = {"action": "manualSync", "silent": False}
        if "silent" in args:
            data["silent"] = args["silent"].lower() == "true"
        data["library"] = "all"
        if "library" in args and args["library"] in ["episodes", "movies"]:
            data["library"] = args["library"]

    elif args["action"] in ["rate", "unrate"]:
        data = {"action": args["action"]}
        media_type = None
        if "media_type" in args and "dbid" in args:
            media_type = args["media_type"]
            try:
                data["dbid"] = int(args["dbid"])
            except ValueError:
                logger.debug(
                    "Manual %s triggered for library item, but DBID is invalid."
                    % args["action"]
                )
                return
        elif "media_type" in args and "remoteid" in args:
            media_type = args["media_type"]
            data["remoteid"] = args["remoteid"]
            try:
                data["season"] = int(args["season"])
                data["episode"] = int(args["episode"])
            except ValueError:
                logger.debug(
                    "Error parsing season or episode for manual %s" % args["action"]
                )
                return
            except KeyError:
                pass
        else:
            media_type = kodiUtilities.getMediaType()
            if not utilities.isValidMediaType(media_type):
                logger.debug("Error, not in video library.")
                return
            data["dbid"] = __getSelectedId()

        if media_type is None or media_type == "None":
            media_type = kodiUtilities.getMediaType()
            xbmc.log(
                "Got the mediatype from selected item: %s" % media_type, xbmc.LOGINFO
            )

        if media_type is None:
            logger.debug(
                "Manual %s triggered on an unsupported content container."
                % args["action"]
            )
        elif utilities.isValidMediaType(media_type):
            data["media_type"] = media_type
            if "dbid" in data:
                logger.debug(
                    "Manual %s of library '%s' with an ID of '%s'."
                    % (args["action"], media_type, data["dbid"])
                )
                if utilities.isMovie(media_type):
                    result = kodiUtilities.getMovieDetailsFromKodi(
                        data["dbid"], ["imdbnumber", "uniqueid", "title", "year"]
                    )
                    if not result:
                        logger.debug(
                            "No data was returned from Kodi, aborting manual %s."
                            % args["action"]
                        )
                        return

                elif utilities.isShow(media_type):
                    tvshow_id = data["dbid"]

                elif utilities.isSeason(media_type):
                    result = kodiUtilities.getSeasonDetailsFromKodi(
                        data["dbid"], ["tvshowid", "season"]
                    )
                    if not result:
                        logger.debug(
                            "No data was returned from Kodi, aborting manual %s."
                            % args["action"]
                        )
                        return
                    tvshow_id = result["tvshowid"]
                    data["season"] = result["season"]

                elif utilities.isEpisode(media_type):
                    result = kodiUtilities.getEpisodeDetailsFromKodi(
                        data["dbid"], ["season", "episode", "tvshowid"]
                    )
                    if not result:
                        logger.debug(
                            "No data was returned from Kodi, aborting manual %s."
                            % args["action"]
                        )
                        return
                    tvshow_id = result["tvshowid"]
                    data["season"] = result["season"]
                    data["episode"] = result["episode"]

                if (
                    utilities.isShow(media_type)
                    or utilities.isSeason(media_type)
                    or utilities.isEpisode(media_type)
                ):
                    result = kodiUtilities.getShowDetailsFromKodi(
                        tvshow_id, ["title", "year", "imdbnumber", "uniqueid"]
                    )
                    if not result:
                        logger.debug(
                            "No data was returned from Kodi, aborting manual %s."
                            % args["action"]
                        )
                        return

                data["video_ids"] = result.get("uniqueid")
                data["title"] = result["title"]
                data["year"] = result["year"]
            else:
                data["video_id"] = data["remoteid"]
                if "season" in data and "episode" in data:
                    logger.debug(
                        "Manual %s of non-library '%s' S%02dE%02d, with an ID of '%s'."
                        % (
                            args["action"],
                            media_type,
                            data["season"],
                            data["episode"],
                            data["remoteid"],
                        )
                    )
                elif "season" in data:
                    logger.debug(
                        "Manual %s of non-library '%s' S%02d, with an ID of '%s'."
                        % (args["action"], media_type, data["season"], data["remoteid"])
                    )
                else:
                    logger.debug(
                        "Manual %s of non-library '%s' with an ID of '%s'."
                        % (args["action"], media_type, data["remoteid"])
                    )

            if args["action"] == "rate" and "rating" in args:
                if args["rating"] in [
                    "1",
                    "2",
                    "3",
                    "4",
                    "5",
                    "6",
                    "7",
                    "8",
                    "9",
                    "10",
                ]:
                    data["rating"] = int(args["rating"])

            data = {"action": "manualRating", "ratingData": data}

        else:
            logger.debug(
                "Manual %s of '%s' is unsupported." % (args["action"], media_type)
            )

    elif args["action"] in ["togglewatched", "addtowatchlist"]:
        media_type = kodiUtilities.getMediaType()
        if utilities.isValidMediaType(media_type):
            item = __getSelectedItem(media_type)
            if not item:
                logger.debug("Error getting %s details from Kodi." % media_type)
                return

            if args["action"] == "addtowatchlist":
                data = dict(item, action="addtowatchlist")
            elif utilities.isShow(media_type) or utilities.isSeason(media_type):
                seasons = __getUnwatchedEpisodes(item)
                if not seasons:
                    logger.debug("'%s' is already marked as watched." % item["title"])
                    return
                data = dict(item, action="markWatched")
                if utilities.isSeason(media_type):
                    data["episodes"] = seasons[item["season"]]
                else:
                    data["seasons"] = seasons
            elif item["playcount"] == 0:
                data = dict(item, action="markWatched")
            else:
                logger.debug("%s already marked as watched in Kodi." % media_type)

        if args["action"] == "togglewatched":
            # execute toggle watched action
            xbmc.executebuiltin("Action(ToggleWatched)")

    q = sqlitequeue.SqliteQueue()
    if "action" in data:
        logger.debug("Queuing for dispatch: %s" % data)
        q.append(data)
