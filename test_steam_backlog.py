import csv
import os
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import steam_backlog as sb

LIBRARY = [
    {"appid": 620, "name": "Portal 2", "playtime_forever": 90, "rtime_last_played": 1765000000},
    {"appid": 10, "name": "Édition: Deluxe?", "playtime_forever": 0, "rtime_last_played": 0},
    {"appid": 11, "name": "Unknown Game", "playtime_forever": 0},
]


def fake_request(url, *, params=None, data=None, headers=None, attempts=4):
    body = data.decode() if data else ""
    if "GetOwnedGames" in url:
        return {"response": {"game_count": 3, "games": LIBRARY}}
    if "oauth2/token" in url:
        return {"access_token": "t"}
    if url.endswith("external_game_sources"):
        return [{"id": 1, "name": "Steam"}]
    if url.endswith("external_games"):
        assert 'uid = ("620","10","11")' in body, body
        return [
            {"id": 1, "uid": "620", "game": {"id": 70, "name": "Portal 2 duplicate"}},
            {"id": 2, "uid": "620", "game": {"id": 72, "name": "Portal 2",
                                             "genres": [{"name": "Puzzle"}, {"name": "Platform"}],
                                             "cover": {"id": 5, "image_id": "co1rs4"}}},
            {"id": 3, "uid": "10", "game": {"id": 80, "version_parent": 81,
                                            "genres": [{"name": "Indie"}]}},
        ]
    if url.endswith("game_time_to_beats"):
        return [{"id": 1, "game_id": 72, "hastily": 30600, "normally": 48600, "completely": 79200},
                {"id": 2, "game_id": 81, "hastily": 3600}]
    if "appdetails" in url:
        return {"11": {"success": True, "data": {"genres": [{"id": "1", "description": "Action"}]}}}
    raise AssertionError(url)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name)
        (self.vault / ".obsidian").mkdir()
        self.csv = self.vault / "games.csv"
        env = {"STEAM_API_KEY": "k", "STEAM_ID": "1", "TWITCH_CLIENT_ID": "c",
               "TWITCH_CLIENT_SECRET": "s", "OBSIDIAN_VAULT": str(self.vault)}
        for patch in (mock.patch.dict(os.environ, env), mock.patch("builtins.print"),
                      mock.patch.object(sb, "request_json", fake_request),
                      mock.patch.object(sb.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)
        sb.export(self.csv)
        self.games = self.vault / "02 - Areas" / "Games"

    def sync(self):
        sb.sync_obsidian(self.csv, today=date(2026, 12, 11))

    def rows(self):
        with open(self.csv, encoding="utf-8-sig", newline="") as file:
            return {row["appid"]: row for row in csv.DictReader(file)}

    def test_csv(self):
        rows = self.rows()
        portal = rows["620"]
        self.assertEqual(portal["genre"], "Puzzle; Platform")
        self.assertEqual([portal[f] for f in sb.TIME_FIELDS], ["8.5", "13.5", "22.0"])
        self.assertEqual(portal["time_to_beat"], "8.5")
        self.assertEqual(portal["playtime_hours"], "1.5")
        self.assertEqual(rows["10"]["main_hours"], "1.0")  # from the base edition
        self.assertEqual(rows["11"]["genre"], "Action")  # from the Steam store
        self.assertEqual(rows["11"]["main_hours"], "")

    def test_notes_and_base_are_created(self):
        self.sync()
        self.assertEqual({p.name for p in self.games.iterdir()},
                         {"Portal 2.md", "Édition - Deluxe.md", "Unknown Game.md"})
        self.assertTrue((self.vault / "00 - Map of Content" / "Games.base").exists())

    def test_second_sync_changes_nothing(self):
        self.sync()
        before = {p: p.read_bytes() for p in self.games.iterdir()}
        self.sync()
        self.assertEqual(before, {p: p.read_bytes() for p in self.games.iterdir()})

    def test_sync_keeps_edits_and_renames(self):
        self.sync()
        note = self.games / "Portal 2.md"
        text = sb.read_note(note)
        text = re.sub("status: .*", "status: finished", text)
        text = text.replace("score:", "score: 5").replace("main_hours: 8.5", "main_hours: 99")
        text += "\nplaytime_hours: in the body\n---\nGreat ending.\n"
        note.unlink()
        sb.write_note(self.games / "Renamed.md", text)

        sb.write_note(self.csv, self.csv.read_text("utf-8-sig").replace(",1.5,", ",12.0,"))
        self.sync()
        self.assertFalse(note.exists())
        self.assertEqual(sb.read_note(self.games / "Renamed.md"),
                         text.replace("playtime_hours: 1.5", "playtime_hours: 12.0"))

    def test_blanks_are_filled_later(self):
        self.sync()
        note = self.games / "Unknown Game.md"
        sb.write_note(note, sb.read_note(note).replace('genres:\n  - "Action"', "genres: []"))
        row = dict(self.rows()["11"], main_hours="7.0", genre="RPG; Indie")
        after = sb.updated_note(sb.read_note(note), row)
        self.assertIn("\nmain_hours: 7.0\n", after)
        self.assertIn('genres:\n  - "RPG"\n  - "Indie"\n', after)

    def test_unrelated_note_with_same_name_is_not_overwritten(self):
        self.games.mkdir(parents=True)
        (self.games / "Portal 2.md").write_text("mine", encoding="utf-8")
        self.sync()
        self.assertEqual((self.games / "Portal 2.md").read_text("utf-8"), "mine")
        self.assertTrue((self.games / "Portal 2 (620).md").exists())


class TimeToBeat(unittest.TestCase):
    def test_falls_back_when_there_is_no_main_story_time(self):
        row = sb.build_row({"appid": 1, "name": "X"}, [{"id": 5}], {5: {"normally": 7200}})
        self.assertEqual((row["time_to_beat"], row["main_hours"]), (2.0, ""))


if __name__ == "__main__":
    unittest.main()
