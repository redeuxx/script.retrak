# ReTrak.tv scrobbler and library sync

### Table of Contents

- [What is ReTrak?](#what-is-retrak)
- [What can this addon do?](#what-can-this-addon-do)
- [What can be scrobbled?](#what-can-be-scrobbled)
- [Installation](#installation)

---

### What is ReTrak?

Automatically scrobble all TV episodes and movies you are watching to ReTrak! Keep a comprehensive history of everything you've watched and be part of a community of TV and movie enthusiasts. Sign up for a free account at [ReTrak.tv](https://retrak.tv) and get a ton of features:

- Automatically scrobble what you're watching
- Personalized calendar so you never miss a TV show
- Follow your friends and track your progress
- Use watchlists so you don't forget what to watch
- Track your media collections

---

### What can this addon do?

- Automatically scrobble TV episodes and movies you are watching
- Sync your TV episode and movie collections to ReTrak (manually, or after a library update if you turn that on)
- Keep watched statuses synced between Kodi and ReTrak
- Rate movies and episodes after watching them
- Custom skin/keymap actions for toggling watched status and rating

---

### What can be scrobbled?

This plugin will scrobble local media and most remote streaming content. Local media should be played in Kodi library mode. ReTrak identifies movies and TV shows by the IDs in their metadata, and falls back to the title and year when no usable ID is available.

[TMDb](https://themoviedb.org) is the recommended scraper for both movies and TV shows. Watched status, ratings, and the watchlist need a TMDb ID, a TVDb or IMDb ID of something already in your ReTrak library, or a title that matches exactly. Scrobbling works with any TVDb or IMDb ID that ReTrak already knows. If your library orders episodes differently than TMDb (DVD or absolute order), they are matched correctly only when they have TMDb episode IDs.

---

### Installation

You need Kodi 19 or newer and a ReTrak account with the Supporter role, which is what unlocks API keys.

1. Download **script.retrak-&lt;version&gt;.zip** from the [latest release](https://github.com/redeuxx/script.retrak/releases/latest). Do not use GitHub's *Source code* downloads, because their folder name is wrong for Kodi.
2. In Kodi, allow *Unknown sources* under *Settings* > *System* > *Add-ons*.
3. Go to *Settings* > *Add-ons* > *Install from zip file* and select the downloaded file.
4. Kodi installs the required modules (such as `dateutil`) from its own repository.
5. Navigate to *Settings* > *Add-ons* > *My add-ons* > *Services* > **ReTrak**.
6. Select *ReTrak* and go to **Configure**.
7. Under **General**:
   - Set your **ReTrak URL** (defaults to `https://retrak.tv`).
   - Enter your personal **ReTrak API Key** (typically starting with `dnt_`). The server only accepts API keys from accounts with the Supporter role.
8. Select **OK** to save your settings.
9. Watch something and see it show up on your ReTrak dashboard!

#### Updating

Kodi does not update this add-on by itself. Install the zip of the new release over the old one.

- **From 1.0.0 downloaded before December 24, 2026:** install the current 1.0.0 zip again. It was replaced under the same number. Your settings are kept.
- **From ReTrak 3.8.2:** version numbers started again at 1.0.0, so Kodi sees 1.0.0 as older and never offers it as an update. Install the zip by hand. Your ReTrak URL and API key are kept, but several sync settings go back to their defaults, which turns on uploads you may have turned off. Check the **Synchronize** settings before the next sync.

#### Known limits

- Version 1.0.0 is covered by automated tests against a simulated Kodi, but has not been tested in a running Kodi yet. Back up your Kodi profile before the first sync of a large library.
- Running the add-on from the *Add-ons* menu starts a full sync right away, without asking first.
- Syncing after a library update and removing deleted items from your ReTrak collection are off by default. Turn them on in the add-on settings.

---

### Development

```sh
pip install pytest mock python-dateutil ruff==0.17.8
pytest
ruff check .
ruff format --check .
```

This add-on is a fork and is licensed under the [GNU GPL v2](LICENSE).
