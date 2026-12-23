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
- Sync your TV episode and movie collections to ReTrak (manually or triggered by a library update)
- Keep watched statuses synced between Kodi and ReTrak
- Rate movies and episodes after watching them
- Custom skin/keymap actions for toggling watched status and rating

---

### What can be scrobbled?

This plugin will scrobble local media and most remote streaming content. Local media should be played in Kodi library mode. ReTrak identifies movies and TV shows by the IDs in their metadata, and falls back to the title and year when no usable ID is available.

[TMDb](https://themoviedb.org) is the recommended scraper for both movies and TV shows. Watched status, ratings, and the watchlist need a TMDb ID, a TVDb or IMDb ID of something already in your ReTrak library, or a title that matches exactly. Scrobbling works with any TVDb or IMDb ID that ReTrak already knows. If your library orders episodes differently than TMDb (DVD or absolute order), they are matched correctly only when they have TMDb episode IDs.

---

### Installation

If you are not a developer, you should install this add-on from a repository. If you are a developer, here is how you install it manually:

1. Clone this repository or download the ZIP archive.
2. Place or extract it into a folder called **script.retrak** inside your Kodi **addons** folder.
3. Start Kodi (or restart it if it's already running).
4. Make sure you have the required Kodi modules installed (including `dateutil`).
5. Navigate to *Settings* > *Add-ons* > *My add-ons* > *Services* > **ReTrak**.
6. Select *ReTrak* and go to **Configure**.
7. Under **General settings**:
   - Set your **ReTrak URL** (defaults to `https://retrak.tv`).
   - Enter your personal **ReTrak API Key** (typically starting with `dnt_`). The server only accepts API keys from accounts with the Supporter role.
8. Select **OK** to save your settings.
9. Watch something and see it show up on your ReTrak dashboard!

---

### Development

```sh
pip install pytest mock python-dateutil ruff==0.17.8
pytest
ruff check .
ruff format --check .
```

This add-on is a fork and is licensed under the [GNU GPL v2](LICENSE).
