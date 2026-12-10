# created-by: opus
# created: 2026-10-08
# purpose: Family Week board (Gal/Matt shifts, meals, Jaina drop/pick, notes, restock) -> TRMNL plugin + HA webhook + family-board.json
# lifespan: infrastructure
# project: relay-move-out (discord-claude-relay/MOVE-OUT.md)
"""Family Board Push, moved out of claude-relay (was /workspace/family-board-push.js, built 2026-08-09).

A line-for-line port that runs on the Ashaman HOST with its own Python (google-api-python-client is
already installed there). The board logic is unchanged; only paths and hosts moved:
  service-account key + Mealie token  -> C:/Users/Matt/.relay-secrets (Matt-only ACL, staged 10/08)
  Mealie / Nexus                      -> 127.0.0.1 (was host.docker.internal / aernhome-dashboard)
  jaina-overrides.json, family-board.json -> C:/tcg-inventory (/data/tcg-inventory, /data/aernbot in the relay)
Times are Ashaman local time, which is Central (the relay converted to America/Chicago explicitly).

Usage: py family_board_push.py [--dry-run]
"""
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

SECRETS = os.environ.get("RELAY_SECRETS_DIR", "C:/Users/Matt/.relay-secrets")
SA = os.path.join(SECRETS, "claudendar-service-account.json")
MEALIE_TOKEN = os.path.join(SECRETS, "mealie-token")
# Aern's published Outlook calendar ICS URL (holds a token; Aern places it, one line).
WORK_ICS_URL_FILE = os.path.join(SECRETS, "work-calendar-ics-url")
CAL_MATT = "mcarroll203@gmail.com"
CAL_GAL = "b672e5962b42a874240c3440c400888d0275a64f6d471ebcd5067b8325592db7@group.calendar.google.com"
TRMNL_URL = "https://trmnl.com/api/custom_plugins/7cc25d15-44e3-4a65-8ff0-37e588c23013"
HA_WEBHOOK = "http://192.168.1.70:8123/api/webhook/family-board-d8dad8d5e3e65bd1ee669e26c2830ecc7dd8931d"
MEALIE = "http://127.0.0.1:9925"
NEXUS = "http://127.0.0.1:5555"
SCHOOL_ID = "245e1964-1273-4ff7-ab6c-fead625072b4"
# Host path on Ashaman; the aernhome container sees the same dir at /tcg (Nexus home reads it too).
JAINA_FILE = os.environ.get("JAINA_FILE") or next(
    (p for p in ("C:/tcg-inventory/jaina-overrides.json", "/tcg/jaina-overrides.json") if os.path.exists(p)),
    "C:/tcg-inventory/jaina-overrides.json")
BOARD_FILE = "C:/tcg-inventory/aernbot/family-board.json"
DRY = "--dry-run" in sys.argv

# ---- ported from sync_family_agenda.py (Phoenix) via family-board-push.js ----
SHIFT_MAP = {
    "mc yellow": ("both", "Service"), "mc red": ("both", "Service"),
    "mc eve": ("pm", "Evening shift"), "mc eve 2": ("pm", "Evening shift"),
    "mc we eve": ("pm", "Evening shift"), "mc night": ("pm", "Night Shift"),
    "mc we call": ("both", "Service"), "bu 1": ("both", "Home"),
    "bu night": ("pm", "Backup Evening"), "wc 2": ("both", "Service"),
    # Seen in her QGenda feed 11/03, same 7a day-service shape as Yellow/Red (Aern confirmed 11/03).
    "mc silver": ("both", "Service"), "mc bronze": ("both", "Service"),
    "mc day 2": ("both", "Service"), "mc wd call": ("both", "Service"),
}
# QGenda titles read "MC Yellow 7a-3p [Name]* comment"; the code is what precedes the hours.
SHIFT_HOURS_RE = re.compile(r"^(.+?)\s+\d{1,2}(?::\d{2})?[ap]-\d{1,2}(?::\d{2})?[ap]\b")
MATT_CODE_MAP = [
    ("gyn bu", "GYN Backup"), ("l&d night", "Labor"), ("l&d", "Labor"),
    ("post call", "Postcall"), ("clinic", "Clinic"), ("education", "Education"),
]
MATT_FALLBACK = "Service"
NO_SCHOOL_RE = re.compile(r"\bno school\b", re.I)
JAINA_SWAP_RE = re.compile(r"\bjaina\s+(drop|pick)\w*\s*:\s*([A-Za-z][A-Za-z ]*)", re.I)
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def week_dates():
    today = datetime.now().date()
    monday = today - timedelta(days=today.weekday())
    return [monday + timedelta(days=i) for i in range(7)]


# TRMNL's edge answers 403 to Python's default "Python-urllib" agent (10/08); name ourselves.
UA = {"user-agent": "family-board-push/1.1 (aernhome)"}


def get_json(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def post_json(url, payload, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={**UA, "content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def fetch_events(cal, calendar_id, dates):
    # timeMin/timeMax = midnight UTC + 5h, i.e. about midnight Central (as the relay did).
    start = f"{dates[0].isoformat()}T05:00:00Z"
    end = f"{(dates[6] + timedelta(days=1)).isoformat()}T05:00:00Z"
    try:
        r = cal.events().list(calendarId=calendar_id, singleEvents=True, orderBy="startTime",
                              maxResults=100, timeMin=start, timeMax=end,
                              timeZone="America/Chicago").execute()
        return r.get("items", [])
    except Exception as e:
        print(f"calendar {calendar_id[:18]} fetch failed: {str(e)[:80]}", file=sys.stderr)
        return []


def _ics_when(prop, value):
    """One DTSTART/DTEND line -> Google-API-shaped {"date"} or {"dateTime"}."""
    if "VALUE=DATE" in prop and "T" not in value:
        return {"date": f"{value[:4]}-{value[4:6]}-{value[6:8]}"}
    dt = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z") or re.search(r"TZID=[^:;]*(UTC|Greenwich)", prop):
        dt = dt.replace(tzinfo=timezone.utc)
    # Any other TZID is Outlook's "Central Standard Time" = Ashaman local, so naive is right.
    return {"dateTime": dt.astimezone().isoformat()}


def fetch_ics(url_file, label, dates, keep=lambda summary: True):
    """Events from an ICS feed whose URL sits in url_file. The Claudendar service account
    gets 404 on Google @import copies (verified 10/29), so read the feed itself.
    No URL file = [] (board as before)."""
    try:
        with open(url_file, encoding="utf-8") as f:
            url = f.read().strip()
    except OSError:
        return []
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"{label} ICS fetch failed: {type(e).__name__}", file=sys.stderr)  # never the URL: it is a token
        return []
    lines = re.sub(r"\r?\n[ \t]", "", text).splitlines()  # unfold continuation lines
    first, last = dates[0].isoformat(), dates[6].isoformat()
    out, ev = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            ev = {}
        elif line == "END:VEVENT" and ev is not None:
            summary = ev.get("SUMMARY", ("", ""))[1].replace("\\,", ",").replace("\\;", ";").strip()
            if (keep(summary) and "DTSTART" in ev and "RRULE" not in ev
                    and ev.get("STATUS", ("", ""))[1] != "CANCELLED"):
                try:
                    item = {"summary": summary, "start": _ics_when(*ev["DTSTART"])}
                    if "DTEND" in ev:
                        item["end"] = _ics_when(*ev["DTEND"])
                    w = ev_local(item)
                    if w and first <= w["date"] <= last:
                        out.append(item)
                except ValueError:
                    pass
            ev = None
        elif ev is not None and ":" in line:
            prop, value = line.split(":", 1)
            ev[prop.split(";", 1)[0]] = (prop, value)
    return out


def ev_local(ev):
    s = ev.get("start") or {}
    if s.get("date") and not s.get("dateTime"):
        return {"all_day": True, "date": s["date"]}
    if not s.get("dateTime"):
        return None
    dt = datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00")).astimezone()
    end_h = None
    e = ev.get("end") or {}
    if e.get("dateTime"):
        end_h = datetime.fromisoformat(e["dateTime"].replace("Z", "+00:00")).astimezone().hour
    return {"all_day": False, "date": dt.date().isoformat(), "hour": dt.hour, "min": dt.minute, "end_h": end_h}


def gal_shift(key, hour):
    """(slots, category) for a lowercased title, or None if it is not a shift."""
    if "called to mc" in key:          # "BU 1 7a-7p [Name]* called to MC": backup got called in
        return ("both", "Service")
    m = SHIFT_HOURS_RE.match(key)
    code = m.group(1).strip() if m else key
    if code in SHIFT_MAP:
        return SHIFT_MAP[code]
    if m and code.startswith("mc "):   # a new MC code must not read as "Meetings"
        return ("both", "Service") if hour < 12 else ("pm", "Evening shift")
    return None


def classify_gal(events):
    by_day, notes, timed = {}, {}, []

    def day(d):
        return by_day.setdefault(d, {"am": None, "pm": None, "amS": False, "pmS": False})

    for ev in events:
        summary = (ev.get("summary") or "").strip()
        if not summary:
            continue
        key = summary.lower()
        w = ev_local(ev)
        if not w:
            continue
        if w["all_day"]:
            if "gal off" in key:
                D = day(w["date"]); D["am"] = D["pm"] = "Off"; D["amS"] = D["pmS"] = True
            elif "gal working" in key:
                D = day(w["date"]); D["am"] = D["pm"] = "Service"; D["amS"] = D["pmS"] = True
            else:
                notes.setdefault(w["date"], []).append(summary)
            continue
        timed.append((w, key))
    for w, key in timed:                      # pass 1: shift codes win
        shift = gal_shift(key, w["hour"])
        if not shift:
            continue
        slots, cat = shift
        D = day(w["date"])
        if slots in ("am", "both"):
            D["am"] = cat; D["amS"] = True
        if slots in ("pm", "both"):
            D["pm"] = cat; D["pmS"] = True
    for w, key in timed:                      # pass 2: meetings fallback
        if gal_shift(key, w["hour"]):
            continue
        slot = "am" if w["hour"] < 12 else "pm"
        D = day(w["date"])
        if not D[slot + "S"]:
            D[slot] = "Meetings"
    return by_day, notes


def classify_matt(events):
    by_day, notes = {}, {}

    def day(d):
        return by_day.setdefault(d, {"am": None, "pm": None})

    for ev in events:
        summary = (ev.get("summary") or "").strip()
        if not summary:
            continue
        key = summary.lower()
        w = ev_local(ev)
        if not w:
            continue
        if not key.startswith("gen"):
            # non-clinical -> NOTES candidates (skip fleet-generated noise)
            if not re.search(r"no call|first day of school menu", summary, re.I):
                if w["all_day"]:
                    label = summary
                else:
                    h = w["hour"]
                    label = f"{summary} {h % 12 or 12}{'a' if h < 12 else 'p'}"
                notes.setdefault(w["date"], []).append(label)
            continue
        cat = MATT_FALLBACK
        for sub, c in MATT_CODE_MAP:
            if sub in key:
                cat = c
                break
        if w["all_day"]:
            for slot in (["am"] if cat == "Postcall" else ["am", "pm"]):
                day(w["date"])[slot] = cat
            continue
        D = day(w["date"])
        if key.endswith(" am"):
            D["am"] = cat
        elif key.endswith(" pm"):
            D["pm"] = cat
        elif cat == "Night Shift":
            D["pm"] = cat
        elif cat == "Postcall":
            D["am"] = cat
        else:
            if w["hour"] < 12:
                D["am"] = cat
            if w["hour"] >= 12 or (w["end_h"] is not None and w["end_h"] > 13):
                D["pm"] = cat
    return by_day, notes


def school_lunch(dates):
    out = {}
    try:
        mmdd = dates[0].strftime("%m/%d/%Y")
        u = ("https://webapis.schoolcafe.com/api/CalendarView/GetWeeklyMenuitemsByGrade"
             f"?SchoolId={SCHOOL_ID}&ServingDate={urllib.parse.quote(mmdd, safe='')}"
             "&ServingLine=K-8%20Lunch&MealType=Lunch&Grade=KG&PersonId=null")
        wk = get_json(u, {"accept": "application/json"})
        for i in range(5):
            d = dates[i]
            cats = (wk or {}).get(f"{d.month}/{d.day}/{d.year}")
            if not cats:
                continue
            items = [re.sub(r"\s+", " ", x.get("MenuItemDescription") or "").strip()
                     for x in cats.get("MEAT/MEAT ALTERNATE & GRAINS", [])]
            rot = [n for n in items if n and not re.match(r"soy butter", n, re.I)]
            if rot:
                out[DAY_NAMES[i]] = rot[0][:22]
    except Exception:
        pass  # lunch optional
    return out


def mealie_dinner(dates):
    out = {}
    try:
        with open(MEALIE_TOKEN, encoding="utf-8") as f:
            tok = f.read().strip()
        u = f"{MEALIE}/api/households/mealplans?start_date={dates[0].isoformat()}&end_date={dates[6].isoformat()}&perPage=50"
        for it in get_json(u, {"authorization": f"Bearer {tok}"}).get("items", []):
            if (it.get("entryType") or "").lower() != "dinner":
                continue
            title = (((it.get("recipe") or {}).get("name")) or it.get("title") or "").strip()
            if not title:
                continue
            out[DAY_NAMES[date.fromisoformat(it["date"]).weekday()]] = title[:24]
    except Exception:
        pass  # dinner optional
    return out


def restock():
    out = {"count": 0, "top": ""}
    try:
        d = get_json(f"{NEXUS}/api/restock")
        out["count"] = d.get("count") or 0
        names = [i.get("item") for c in d.get("categories", []) for i in c.get("items", [])]
        out["top"] = ", ".join(str(s)[:18] for s in names[:3])
    except Exception:
        pass  # optional
    return out


def jaina_overrides():
    out = {}
    try:
        with open(JAINA_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        for day_key, v in raw.items():
            dn = next((d for d in DAY_NAMES if d.lower().startswith(day_key.lower()[:3])), None)
            if dn:
                out[dn] = {"drop": (v.get("drop") or "")[:8], "pick": (v.get("pick") or "")[:8]}
    except Exception:
        pass  # no overrides file -> blank Jaina row
    return out


# Jaina's school run (Aern 12/10): drop-off 7:00; pickup any time 4:30-5:45. A parent "can't"
# when a timed event overlaps the window below. Pickup only needs the tail of its window
# free: clinic to 5:00 still makes a 5:45 pickup, a meeting to 6:00 does not.
DROP_FREE = ((6, 45), (7, 15))
PICK_FREE = ((17, 15), (17, 45))
FLAG_STATE = "C:/tcg-inventory/aernbot/jaina-flags.json"
FLEET_QUIET = (22, 7)   # same quiet window as jp_listing_alert.py


def busy_spans(events):
    """(start, end) aware datetimes for timed events that block time."""
    out = []
    for e in events:
        s, t = (e.get("start") or {}).get("dateTime"), (e.get("end") or {}).get("dateTime")
        if not s or not t or e.get("transparency") == "transparent":
            continue
        try:
            out.append((datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(),
                        datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone()))
        except ValueError:
            pass
    return out


def is_busy(spans, day, window):
    (h1, m1), (h2, m2) = window
    lo = datetime(day.year, day.month, day.day, h1, m1).astimezone()
    hi = datetime(day.year, day.month, day.day, h2, m2).astimezone()
    return any(s < hi and e > lo for s, e in spans)


def resolve_run(who, swapped, day, window, busy):
    """Final name for one slot. A calendar swap wins; otherwise a booked Matt hands it to
    Gal and a booked Gal to Matt. Both booked -> ("NOBODY", True) = flag Aern."""
    if swapped or who not in ("Matt", "Gal"):
        return who, False
    if not is_busy(busy[who], day, window):
        return who, False
    other = "Gal" if who == "Matt" else "Matt"
    if not is_busy(busy[other], day, window):
        return other, False
    return "NOBODY", True


def flag_conflicts(conflicts):
    """Signal Aern once per (date, slot) where nobody is free. Quiet hours defer the send
    (unmarked, so the next run retries); a failed send also stays unmarked."""
    try:
        with open(FLAG_STATE, encoding="utf-8") as f:
            sent = set(json.load(f))
    except Exception:
        sent = set()
    new = [c for c in conflicts if f"{c[0]}|{c[1]}" not in sent]
    h = datetime.now().hour
    if not new or h >= FLEET_QUIET[0] or h < FLEET_QUIET[1]:
        return
    lines = [f"{datetime.fromisoformat(d).strftime('%a %m/%d')} {slot}: Matt and Gal both booked"
             for d, slot in new]
    msg = "Jaina: nobody free for\n" + "\n".join(lines) + "\nAdd 'Jaina pick: <who>' (or drop) to your calendar."
    try:
        r = subprocess.run(["docker", "exec", "claude-relay", "node", "/workspace/send-signal.js", msg, "--force"],
                           capture_output=True, text=True, encoding="utf-8", timeout=90)
        ok = bool(json.loads(r.stdout or "{}").get("success"))  # exit 0 even when blocked
    except Exception as e:
        print(f"jaina flag send failed: {type(e).__name__}", file=sys.stderr)
        return
    if ok:
        sent.update(f"{d}|{slot}" for d, slot in new)
        today = date.today().isoformat()
        with open(FLAG_STATE, "w", encoding="utf-8") as f:
            json.dump(sorted(k for k in sent if k[:10] >= today), f)
        print(f"jaina flag sent: {len(new)}")
    else:
        print(f"jaina flag NOT sent: rc={r.returncode} {(r.stdout or '')[:120]}", file=sys.stderr)


def jaina_day_swaps(summaries):
    """One-day swaps from all-day events on Matt's calendar titled "Jaina pick: Gal" or
    "Jaina drop: Gal" (Aern 12/10: the Thursday template said Matt picks up while the
    Winter CCC ran to 7). Returns {"drop": who, "pick": who} for the slots named."""
    out = {}
    for s in summaries:
        m = JAINA_SWAP_RE.search(s or "")
        if m:
            out[m.group(1).lower()] = m.group(2).strip()[:8]
    return out


def jaina_for(day_name, no_school, overrides, swaps=None):
    """Jaina's (drop, pick) for one day: "Home"/"Home" when the day has an all-day
    "No school" event, else the weekly template with any one-day swaps applied.
    Shared by the board and Nexus home."""
    if no_school:
        return "Home", "Home"
    j = overrides.get(day_name, {})
    swaps = swaps or {}
    return swaps.get("drop", j.get("drop", "")), swaps.get("pick", j.get("pick", ""))


def calendar_client():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    creds = service_account.Credentials.from_service_account_file(
        SA, scopes=["https://www.googleapis.com/auth/calendar.readonly"])
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def main():
    if sys.stdout:  # None under pythonw (the scheduled task: no console window every 15 min)
        sys.stdout.reconfigure(encoding="utf-8")  # calendar titles carry emoji; cp1252 consoles choke
    dates = week_dates()
    cal = calendar_client()
    # gal_qgenda_sync.py keeps her QGenda shifts on this calendar, alongside hand-entered notes and days off.
    gal_events = fetch_events(cal, CAL_GAL, dates)
    gal_by, gal_notes = classify_gal(gal_events)
    matt_events = fetch_events(cal, CAL_MATT, dates)
    # Shifts come from the Work ICS; the primary has had none since the one-time 6/8 AutoSync.
    # The board shows only GEN shifts, but every work meeting counts as busy for the school run.
    work_all = fetch_ics(WORK_ICS_URL_FILE, "work", dates)
    matt_by, matt_notes = classify_matt(matt_events + [e for e in work_all
                                                       if (e.get("summary") or "").lower().startswith("gen")])
    busy = {"Matt": busy_spans(matt_events + work_all), "Gal": busy_spans(gal_events)}
    conflicts = []
    lunch, dinner, jaina, buy = school_lunch(dates), mealie_dinner(dates), jaina_overrides(), restock()
    # The Jaina row is a fixed weekly template, so it showed "Matt/Matt" on the 10/09
    # HISD PD day. An all-day "No school" event on Matt's calendar wins over it.
    no_school = {w["date"] for w in (ev_local(e) for e in matt_events
                                      if NO_SCHOOL_RE.search(e.get("summary") or ""))
                 if w and w["all_day"]}
    swaps_by = {}
    for e in matt_events:
        w = ev_local(e)
        if w and w["all_day"]:
            swaps_by.setdefault(w["date"], []).append(e.get("summary") or "")

    days = []
    for i, d in enumerate(dates):
        k, dn = d.isoformat(), DAY_NAMES[i]
        g, m = gal_by.get(k, {}), matt_by.get(k, {})
        din, lun = dinner.get(dn, ""), lunch.get(dn, "")
        meal = (f"{din} \u00b7 L: {lun}" if din else f"L: {lun}") if lun else din
        notes = " \u00b7 ".join([n for n in matt_notes.get(k, []) + gal_notes.get(k, [])
                                 if not JAINA_SWAP_RE.search(n)][:2])[:60]
        sw = jaina_day_swaps(swaps_by.get(k, []))
        j_drop, j_pick = jaina_for(dn, k in no_school, jaina, sw)
        if k not in no_school and d >= date.today():
            j_drop, f1 = resolve_run(j_drop, "drop" in sw, d, DROP_FREE, busy)
            j_pick, f2 = resolve_run(j_pick, "pick" in sw, d, PICK_FREE, busy)
            conflicts += [(k, s) for s, f in (("drop-off 7:00", f1), ("pickup 4:30-5:45", f2)) if f]
        days.append({
            "day": dn,
            "gal_am": g.get("am") or "", "gal_pm": g.get("pm") or "",
            "matt_am": m.get("am") or "", "matt_pm": m.get("pm") or "",
            "jaina_drop": j_drop, "jaina_pick": j_pick,
            "meal": meal, "meal_type": "", "notes": notes,
        })

    now = datetime.now()
    merge_variables = {
        "days": days,
        "week_label": f"{MONTHS[dates[0].month - 1]} {dates[0].day}\u2013{dates[6].day}",
        "today": DAY_NAMES[now.weekday()],
        "updated": f"{now.hour:02d}:{now.minute:02d}",
        "restock_count": buy["count"],
        "restock_top": buy["top"],
    }

    if DRY:
        for d in days:
            print(f"{d['day'].ljust(9)} G:{(d['gal_am'] + '/' + d['gal_pm']).ljust(22)} "
                  f"M:{(d['matt_am'] + '/' + d['matt_pm']).ljust(20)} "
                  f"J:{(d['jaina_drop'] + '/' + d['jaina_pick']).ljust(12)} meal='{d['meal']}' notes='{d['notes']}'")
        print("label:", merge_variables["week_label"], "| today:", merge_variables["today"])
        print("jaina conflicts (would flag):", conflicts or "none")
        return 0

    flag_conflicts(conflicts)

    status = post_json(TRMNL_URL, {"merge_variables": merge_variables}, 20)
    print(f"pushed to TRMNL: {status}")

    board = {"state": merge_variables["updated"],
             "attributes": {"friendly_name": "Family Board", "icon": "mdi:calendar-week", **merge_variables}}
    try:
        with open(BOARD_FILE, "w", encoding="utf-8") as f:
            json.dump(board, f, ensure_ascii=False)
        print("wrote family-board.json")
    except OSError as e:
        print(f"board json write skipped: {str(e)[:60]}")

    try:
        print(f"HA webhook push: {post_json(HA_WEBHOOK, board, 15)}")
    except Exception as e:
        print(f"HA webhook push failed (board stays stale until next cycle): {str(e)[:60]}")
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
