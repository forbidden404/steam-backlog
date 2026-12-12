"""Export a Steam library to CSV with genres and time to beat, and track it in Obsidian.

    py steam_backlog.py            export the CSV, then update the Obsidian notes
    py steam_backlog.py export     only write the CSV
    py steam_backlog.py obsidian   only update the notes, from the existing CSV

Standard library only. Settings come from .env (see .env.example).
"""
import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSV_PATH = HERE / "games.csv"
FIELDS = [
    "game", "genre", "time_to_beat", "main_hours", "main_extra_hours", "completionist_hours",
    "playtime_hours", "last_played", "appid", "cover_url",
]
TIME_FIELDS = ("main_hours", "main_extra_hours", "completionist_hours")


class AppError(Exception):
    """A problem the user can fix; printed without a traceback."""


# --- settings and HTTP -------------------------------------------------------

def load_env(path=HERE / ".env"):
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def setting(name):
    value = os.environ.get(name, "")
    if not value:
        raise AppError(f"{name} is not set. Fill it in in {HERE / '.env'} (see README.md).")
    return value


def request_json(url, *, params=None, data=None, headers=None, attempts=4):
    """GET (or POST, when data is given) and parse JSON, waiting out rate limits."""
    # Errors name only this, never the query string: it can hold the API key.
    where = url
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(url, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if attempt < attempts and (error.code == 429 or error.code >= 500):
                time.sleep(2 ** attempt)
                continue
            hint = " Check your keys in .env." if error.code in (400, 401, 403) else ""
            raise AppError(f"{where} answered HTTP {error.code}.{hint}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt == attempts:
                raise AppError(f"Could not reach {where}: {error}") from None
            time.sleep(2 ** attempt)


# --- Steam -------------------------------------------------------------------

def fetch_library():
    body = request_json(
        "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/",
        params={
            "key": setting("STEAM_API_KEY"),
            "steamid": setting("STEAM_ID"),
            "include_appinfo": 1,
            "include_played_free_games": 1,
        },
    )
    games = body.get("response", {}).get("games")
    if not games:
        raise AppError(
            "Steam returned no games. Check STEAM_ID, and that 'Game details' is "
            "public in your Steam privacy settings."
        )
    return games


def fetch_store_genres(appid):
    """Genres from the Steam store, for games IGDB has none for."""
    body = request_json(
        "https://store.steampowered.com/api/appdetails",
        params={"appids": appid, "filters": "genres", "l": "english"},
        attempts=2,
    )
    entry = (body or {}).get(str(appid), {})
    data = entry.get("data") if entry.get("success") else None
    # "data" is an empty list, not an object, when the game has no genres.
    return [g["description"] for g in data.get("genres", [])] if data else []


# --- IGDB --------------------------------------------------------------------

class Igdb:
    PAGE = 500  # the most rows one query may return

    def __init__(self):
        client_id = setting("TWITCH_CLIENT_ID")
        form = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": setting("TWITCH_CLIENT_SECRET"),
            "grant_type": "client_credentials",
        }).encode()
        token = request_json("https://id.twitch.tv/oauth2/token", data=form)["access_token"]
        self.headers = {"Client-ID": client_id, "Authorization": f"Bearer {token}"}

    def query(self, endpoint, fields, where):
        """Every row that matches, across pages."""
        rows = []
        while True:
            body = (f"fields {fields}; where {where}; sort id asc; "
                    f"limit {self.PAGE}; offset {len(rows)};")
            page = request_json(f"https://api.igdb.com/v4/{endpoint}",
                                data=body.encode(), headers=self.headers)
            time.sleep(0.26)  # the limit is 4 requests a second
            rows += page
            if len(page) < self.PAGE:
                return rows

    def games_by_appid(self, appids):
        """{appid: [IGDB game, ...]}; one app can be listed under several games."""
        sources = self.query("external_game_sources", "name", 'name = "Steam"')
        if not sources:
            raise AppError("IGDB no longer lists Steam as an external source.")
        found = {}
        for batch in chunks(appids, 200):
            uids = ",".join(f'"{appid}"' for appid in batch)
            rows = self.query(
                "external_games",
                "uid,game.name,game.genres.name,game.cover.image_id,game.version_parent",
                f"external_game_source = {sources[0]['id']} & uid = ({uids})",
            )
            for row in rows:
                if isinstance(row.get("game"), dict):
                    found.setdefault(int(row["uid"]), []).append(row["game"])
        return found

    def times_to_beat(self, game_ids):
        times = {}
        for batch in chunks(sorted(game_ids), 200):
            ids = ",".join(map(str, batch))
            for row in self.query("game_time_to_beats", "game_id,hastily,normally,completely",
                                  f"game_id = ({ids})"):
                times[row["game_id"]] = row
        return times


def chunks(items, size):
    items = list(items)
    return (items[i:i + size] for i in range(0, len(items), size))


# --- export ------------------------------------------------------------------

def hours(amount, per_hour):
    return round(amount / per_hour, 1) if amount else ""


def build_row(game, candidates, times):
    """Combine one Steam game with its IGDB matches into a CSV row."""
    # Prefer the match with its own times, then one whose base edition has them.
    best, beat = (candidates[0] if candidates else {}), {}
    for key in ("id", "version_parent"):
        match = next((c for c in candidates if c.get(key) in times), None)
        if match:
            best, beat = match, times[match[key]]
            break
    played = game.get("rtime_last_played")
    cover = best.get("cover", {}).get("image_id")
    times_found = [hours(beat.get(key), 3600) for key in ("hastily", "normally", "completely")]
    return {
        "game": game.get("name") or f"App {game['appid']}",
        "genre": "; ".join(g["name"] for g in best.get("genres", [])),
        # Many games have only some of the three, so use the first one there is.
        "time_to_beat": next(filter(None, times_found), ""),
        **dict(zip(TIME_FIELDS, times_found)),
        "playtime_hours": hours(game.get("playtime_forever"), 60) or 0,
        "last_played": date.fromtimestamp(played).isoformat() if played else "",
        "appid": game["appid"],
        "cover_url": f"https://images.igdb.com/igdb/image/upload/t_cover_big/{cover}.jpg"
                     if cover else "",
    }


def fill_missing_genres(rows):
    missing = [row for row in rows if not row["genre"]]
    if missing:
        print(f"Looking up {len(missing)} missing genres on the Steam store...")
    for row in missing:
        try:
            row["genre"] = "; ".join(fetch_store_genres(row["appid"]))
        except AppError as error:
            print(f"Stopped early, the remaining genres stay blank: {error}")
            return
        time.sleep(1.5)  # the store allows about 200 requests per 5 minutes


def export(csv_path=CSV_PATH):
    library = fetch_library()
    print(f"Steam: {len(library)} games")
    igdb = Igdb()
    matches = igdb.games_by_appid(game["appid"] for game in library)
    ids = {game[key] for games in matches.values() for game in games
           for key in ("id", "version_parent") if game.get(key)}
    times = igdb.times_to_beat(ids)
    rows = [build_row(game, matches.get(game["appid"], []), times) for game in library]
    fill_missing_genres(rows)
    rows.sort(key=lambda row: row["game"].casefold())

    # utf-8-sig so that Excel reads accents and symbols correctly.
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    timed = sum(any(row[field] for field in TIME_FIELDS) for row in rows)
    print(f"IGDB: matched {len(matches)}, time to beat for {timed}")
    print(f"Wrote {csv_path}")


# --- Obsidian ----------------------------------------------------------------

BASE = """\
filters:
  and:
    - file.hasProperty("steam_appid")
formulas:
  time_to_beat: if(main_hours, main_hours, if(main_extra_hours, main_extra_hours, completionist_hours))
  hours_left: if(formula.time_to_beat, max(formula.time_to_beat - playtime_hours, 0).round(1), "")
  progress: if(formula.time_to_beat, min(playtime_hours / formula.time_to_beat * 100, 100).round() + "%", "")
properties:
  file.name:
    displayName: Game
  note.status:
    displayName: Status
  note.genres:
    displayName: Genres
  note.last_played:
    displayName: Last played
  note.score:
    displayName: Score
  note.started_at:
    displayName: Started
  note.finished_at:
    displayName: Finished
  formula.time_to_beat:
    displayName: Time to beat (h)
  note.main_hours:
    displayName: Main story (h)
  note.main_extra_hours:
    displayName: Main + extras (h)
  note.completionist_hours:
    displayName: Completionist (h)
  note.playtime_hours:
    displayName: Played (h)
  formula.hours_left:
    displayName: Left (h)
  formula.progress:
    displayName: Progress
views:
  - type: cards
    name: Playing
    filters:
      and:
        - status == "playing"
    order:
      - file.name
      - formula.progress
      - formula.hours_left
    sort:
      - property: last_played
        direction: DESC
    image: note.cover_url
    cardSize: 160
    imageAspectRatio: 1.33
    imageFit: contain
  - type: cards
    name: Backlog, shortest first
    filters:
      and:
        - status == "backlog"
        - formula.time_to_beat > 0
    order:
      - file.name
      - status
      - genres
      - formula.time_to_beat
      - playtime_hours
      - formula.progress
    sort:
      - property: formula.time_to_beat
        direction: ASC
    summaries:
      formula.time_to_beat: Sum
    image: note.cover_url
    cardSize: 160
    imageAspectRatio: 1.33
    imageFit: contain
  - type: cards
    name: Backlog, time unknown
    filters:
      and:
        - status == "backlog"
        - not:
            - formula.time_to_beat > 0
    order:
      - file.name
      - status
      - genres
      - main_hours
      - playtime_hours
    sort:
      - property: file.name
        direction: ASC
    image: note.cover_url
    cardSize: 160
    imageAspectRatio: 1.33
    imageFit: contain
  - type: cards
    name: Started, not finished
    filters:
      and:
        - status == "backlog"
        - playtime_hours > 0
    order:
      - file.name
      - status
      - genres
      - playtime_hours
      - formula.time_to_beat
      - formula.hours_left
      - last_played
    sort:
      - property: last_played
        direction: DESC
    image: note.cover_url
    cardSize: 160
    imageAspectRatio: 1.33
    imageFit: contain
  - type: cards
    name: Finished
    filters:
      and:
        - status == "finished"
    order:
      - file.name
      - score
      - started_at
      - finished_at
      - playtime_hours
    sort:
      - property: finished_at
        direction: DESC
    image: note.cover_url
    cardSize: 160
    imageAspectRatio: 1.33
    imageFit: contain
  - type: cards
    name: All games
    order:
      - file.name
      - status
      - genres
      - main_hours
      - main_extra_hours
      - completionist_hours
      - playtime_hours
      - score
    sort:
      - property: file.name
        direction: ASC
    image: note.cover_url
    cardSize: 160
    imageAspectRatio: 1.33
    imageFit: contain
"""


def note_filename(title):
    """A title without the characters Windows or Obsidian links do not allow."""
    name = re.sub(r"\s*:\s*", " - ", title)
    name = re.sub(r'[\\/*?"<>|#^\[\]\x00-\x1f]', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .-")[:120].rstrip(" .")


def genre_lines(row):
    genres = [genre for genre in row["genre"].split("; ") if genre]
    return [f"  - {json.dumps(genre, ensure_ascii=False)}" for genre in genres]


def new_note(row, today):
    recent = (today - timedelta(days=30)).isoformat()
    status = "playing" if row["last_played"] >= recent else "backlog"
    return "\n".join([
        "---",
        f"title: {json.dumps(row['game'], ensure_ascii=False)}",
        f"status: {status}",
        "genres:", *genre_lines(row),
        *(f"{field}: {row[field]}".rstrip() for field in TIME_FIELDS),
        f"playtime_hours: {row['playtime_hours']}",
        f"last_played: {row['last_played']}".rstrip(),
        "started_at:",
        "finished_at:",
        "score:",
        f"steam_appid: {row['appid']}",
        f"cover_url: {row['cover_url']}".rstrip(),
        "tags:",
        "  - games",
        "---",
        "",
        f"[Steam store page](https://store.steampowered.com/app/{row['appid']})",
        "",
        "## Notes",
        "",
    ])


def split_note(text):
    """(frontmatter lines, everything from the closing --- on), or None."""
    match = re.match(r"---\r?\n(.*?)(^---[ \t]*(?:\r?\n|\Z).*)", text, re.S | re.M)
    return (match[1].splitlines(), match[2]) if match else None


def updated_note(text, row):
    """Refresh playtime and fill blanks. Anything already filled in is left alone."""
    lines, rest = split_note(text)
    refresh = {"playtime_hours", "last_played"}
    result = []
    for i, line in enumerate(lines):
        key, _, value = line.partition(":")
        following = lines[i + 1] if i + 1 < len(lines) else ""
        blank = value.strip() in ("", "null", "[]") and not re.match(r"\s*- |\s+\S", following)
        if key == "genres" and blank and genre_lines(row):
            result += ["genres:", *genre_lines(row)]
        elif row.get(key) and (key in refresh or (blank and key in (*TIME_FIELDS, "cover_url"))):
            result.append(f"{key}: {row[key]}")
        else:
            result.append(line)
    newline = "\r\n" if "\r\n" in text else "\n"
    return newline.join(["---", *result, ""]) + rest


def read_note(path):
    with open(path, encoding="utf-8", newline="") as file:
        return file.read()


def write_note(path, text):
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(text)


def notes_by_appid(folder):
    """Notes are found by their steam_appid, so they can be renamed freely."""
    notes = {}
    for path in folder.rglob("*.md"):
        parts = split_note(read_note(path))
        for line in parts[0] if parts else []:
            match = re.match(r"steam_appid:\s*[\"']?(\d+)", line)
            if match:
                notes[match[1]] = path
    return notes


def sync_obsidian(csv_path=CSV_PATH, today=None):
    vault = Path(setting("OBSIDIAN_VAULT"))
    if not (vault / ".obsidian").is_dir():
        raise AppError(f"{vault} is not an Obsidian vault.")
    if not csv_path.exists():
        raise AppError(f"{csv_path} does not exist yet. Run the export first.")
    with open(csv_path, encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))

    folder = vault / os.environ.get("OBSIDIAN_GAMES_FOLDER", "02 - Areas/Games")
    folder.mkdir(parents=True, exist_ok=True)
    existing = notes_by_appid(folder)
    created = updated = 0
    for row in rows:
        # An open Obsidian misses files when hundreds change at once on Windows.
        if (created + updated) % 10 == 9:
            time.sleep(0.3)
        path = existing.get(row["appid"])
        if path:
            before = read_note(path)
            after = updated_note(before, row)
            if after != before:
                write_note(path, after)
                updated += 1
            continue
        name = note_filename(row["game"]) or f"App {row['appid']}"
        path = folder / f"{name}.md"
        if path.exists():
            path = folder / f"{name} ({row['appid']}).md"
        write_note(path, new_note(row, today or date.today()))
        created += 1
    print(f"Obsidian: {created} notes created, {updated} updated in {folder}")

    base = vault / os.environ.get("OBSIDIAN_BASE", "00 - Map of Content/Games.base")
    if base.exists():
        print(f"Kept your existing {base}")
    else:
        base.parent.mkdir(parents=True, exist_ok=True)
        write_note(base, BASE)
        print(f"Created {base}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", nargs="?", default="all", choices=["all", "export", "obsidian"])
    command = parser.parse_args().command
    load_env()
    try:
        if command == "all":
            setting("OBSIDIAN_VAULT")  # fail before the slow part, not after it
        if command in ("all", "export"):
            export()
        if command in ("all", "obsidian"):
            sync_obsidian()
    except AppError as error:
        sys.exit(f"Error: {error}")


if __name__ == "__main__":
    main()
