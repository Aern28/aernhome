# created-by: opus
# created: 2026-11-03
# purpose: Gal's QGenda shift titles classify correctly on the Family Board
# lifespan: helper
# project: aernhome
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import family_board_push as fb


def ev(title, start="2026-11-04T07:00:00-06:00"):
    return {"summary": title, "start": {"dateTime": start}}


def slots(title, start="2026-11-04T07:00:00-06:00"):
    by_day, notes = fb.classify_gal([ev(title, start)])
    assert not notes
    d = by_day["2026-11-04"]
    return d["am"], d["pm"]


PM = "2026-11-04T15:00:00-06:00"
NIGHT = "2026-11-04T22:00:00-06:00"


class GalShifts(unittest.TestCase):
    def test_timed_titles_map_like_bare_codes(self):
        self.assertEqual(slots("MC Yellow 7a-3p [Barak]"), ("Service", "Service"))
        self.assertEqual(slots("MC Red 7a-3p [Barak]* ML, Barak for BM out"), ("Service", "Service"))
        self.assertEqual(slots("MC Eve 3p-10p [Barak]", PM), (None, "Evening shift"))
        self.assertEqual(slots("MC Eve 2 3p-10p [Barak]", PM), (None, "Evening shift"))
        self.assertEqual(slots("MC WE Eve 3p-10p [Barak]", PM), (None, "Evening shift"))
        self.assertEqual(slots("MC Night 10p-7a [Barak]", NIGHT), (None, "Night Shift"))
        self.assertEqual(slots("BU Night 7p-7a [Barak]", PM), (None, "Backup Evening"))

    def test_codes_new_in_the_feed(self):
        self.assertEqual(slots("MC Silver 7a-7p [Barak]"), ("Service", "Service"))
        self.assertEqual(slots("MC Bronze 7a-3p [Barak]"), ("Service", "Service"))
        self.assertEqual(slots("MC WD Call 7a-3p [Barak]"), ("Service", "Service"))
        self.assertEqual(slots("MC Day 2 7a-3p [Barak]* Yellow with Tong"), ("Service", "Service"))

    def test_backup_called_in_is_service_not_home(self):
        self.assertEqual(slots("BU 1 7a-7p [Barak]"), ("Home", "Home"))
        self.assertEqual(slots("BU 1 7a-7p [Barak]* called to MC for BM out"), ("Service", "Service"))

    def test_unknown_mc_code_is_a_shift_not_a_meeting(self):
        self.assertEqual(slots("MC Purple 7a-3p [Barak]"), ("Service", "Service"))
        self.assertEqual(slots("MC Purple 3p-10p [Barak]", PM), (None, "Evening shift"))

    def test_old_bare_codes_and_meetings_still_work(self):
        self.assertEqual(slots("MC Yellow"), ("Service", "Service"))
        self.assertEqual(slots("Dentist", "2026-11-04T09:00:00-06:00"), ("Meetings", None))


class JainaSwaps(unittest.TestCase):
    TEMPLATE = {"Thursday": {"drop": "Matt", "pick": "Matt"}}

    def test_pick_swap_overrides_template(self):
        sw = fb.jaina_day_swaps(["Recycling Pickup", "Jaina pick: Gal"])
        self.assertEqual(fb.jaina_for("Thursday", False, self.TEMPLATE, sw), ("Matt", "Gal"))

    def test_pickup_spelling_and_drop(self):
        self.assertEqual(fb.jaina_day_swaps(["jaina pickup: Gal"]), {"pick": "Gal"})
        self.assertEqual(fb.jaina_day_swaps(["Jaina drop: Nana"]), {"drop": "Nana"})

    def test_no_swap_keeps_template(self):
        self.assertEqual(fb.jaina_for("Thursday", False, self.TEMPLATE), ("Matt", "Matt"))
        self.assertEqual(fb.jaina_for("Thursday", False, self.TEMPLATE, fb.jaina_day_swaps(["Recycling Pickup"])),
                         ("Matt", "Matt"))

    def test_busy_fallback(self):
        from datetime import date, datetime
        d = date(2026, 12, 10)
        def span(h1, m1, h2, m2, day=d):
            return (datetime(day.year, day.month, day.day, h1, m1).astimezone(),
                    datetime(day.year, day.month, day.day, h2, m2).astimezone())
        ccc = span(16, 0, 18, 0)                  # Winter CCC 4-6 PM
        clinic = span(12, 30, 17, 0)              # clinic to 5 still makes a 5:45 pickup
        gal_night = span(22, 0, 23, 59)           # MC Night starts 10 PM
        P, D = fb.PICK_FREE, fb.DROP_FREE
        self.assertEqual(fb.resolve_run("Matt", False, d, P, {"Matt": [clinic], "Gal": []}), ("Matt", False))
        self.assertEqual(fb.resolve_run("Matt", False, d, P, {"Matt": [ccc], "Gal": [gal_night]}), ("Gal", False))
        self.assertEqual(fb.resolve_run("Matt", False, d, P, {"Matt": [ccc], "Gal": [span(15, 0, 19, 0)]}),
                         ("NOBODY", True))
        self.assertEqual(fb.resolve_run("Matt", True, d, P, {"Matt": [ccc], "Gal": [ccc]}), ("Matt", False))
        # a night shift ending 7 AM blocks the 7:00 drop-off; a 7:15 meeting does not
        self.assertEqual(fb.resolve_run("Gal", False, d, D, {"Gal": [span(0, 0, 7, 0)], "Matt": [span(7, 15, 8, 0)]}),
                         ("Matt", False))
        self.assertEqual(fb.resolve_run("", False, d, P, {"Matt": [ccc], "Gal": [ccc]}), ("", False))

    def test_no_school_still_wins(self):
        self.assertEqual(fb.jaina_for("Thursday", True, self.TEMPLATE, {"pick": "Gal"}), ("Home", "Home"))


if __name__ == "__main__":
    unittest.main()
