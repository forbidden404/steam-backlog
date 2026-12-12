# Steam backlog

Exports your Steam library to `games.csv` with genres and time to beat, then keeps one
Obsidian note per game plus a `Games.base` page to track progress.

Needs Python 3.9 or newer and nothing else.

## Where the times come from

[IGDB](https://api-docs.igdb.com/) (free for non-commercial use), **not** HowLongToBeat.
HowLongToBeat has no public API and puts a bot check in front of automated requests.
IGDB collects its own times, so they differ a little and more games have none.

| CSV column | Meaning |
| --- | --- |
| `time_to_beat` | The first of the three below that IGDB has |
| `main_hours` | To the credits, skipping most extras |
| `main_extra_hours` | With some extras |
| `completionist_hours` | 100% |

## Setup

Fill in `.env` (copy `.env.example` if you don't have one):

1. `STEAM_API_KEY`: get one at <https://steamcommunity.com/dev/apikey> (any domain name works).
2. `TWITCH_CLIENT_ID` and `TWITCH_CLIENT_SECRET`: turn on two-factor sign-in on your Twitch
   account, then register an app at <https://dev.twitch.tv/console/apps> with redirect URL
   `http://localhost` and client type *Confidential*.
3. `STEAM_ID` and `OBSIDIAN_VAULT`.

## Use

    py steam_backlog.py            # CSV, then Obsidian
    py steam_backlog.py export     # only the CSV
    py steam_backlog.py obsidian   # only the notes, from the existing CSV

Run it again whenever you like. It adds new games and refreshes `playtime_hours` and
`last_played`. Other properties are filled in only while blank, so your edits stay, including
any times you type in yourself. `Games.base` is created once and never overwritten.

## Tracking

Set `status` on a note, or right in the table, to `backlog`, `playing`, `finished` or `dropped`.
New notes start as `playing` if you played in the last 30 days, otherwise `backlog`.
`score`, `started_at` and `finished_at` are yours to fill in.

## Tests

    py -m unittest
