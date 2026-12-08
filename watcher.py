"""Watch a booking page for free seats / new showtimes and email alerts.

Usage:
  python watcher.py --test     print every showtime's seat map, send nothing
  python watcher.py --email    send a test email
  python watcher.py            normal run (used by Task Scheduler)
"""
import datetime as dt
import http.cookiejar
import json
import os
import re
import smtplib
import sys
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console may be cp1256

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
# Email + password never live in the (public) repo: GitHub passes them as secrets
# (environment variables); on your PC they come from secret.json (git-ignored).
_SECRET_FILE = HERE / "secret.json"
_secret = json.loads(_SECRET_FILE.read_text("utf-8")) if _SECRET_FILE.exists() else {}
for _key in ("gmail_user", "gmail_app_password", "notify_to", "movie_url"):
    CONFIG[_key] = os.environ.get(_key.upper()) or _secret.get(_key, "")
if not CONFIG["notify_to"]:
    CONFIG["notify_to"] = CONFIG["gmail_user"]
STATE_FILE = HERE / "state.json"
LOG_FILE = HERE / "watcher.log"

MOVIE_URL = CONFIG["movie_url"]
BASE = "/".join(MOVIE_URL.split("/")[:3])  # scheme + host of the page
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
TAKEN = {"Occupied", "Hold", "Selected", "SeatRowTitle"}


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with self.opener.open(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")

    def post(self, url, data, headers):
        req = urllib.request.Request(
            url, data=urllib.parse.urlencode(data).encode(),
            headers={"User-Agent": UA, "X-Requested-With": "XMLHttpRequest", **headers})
        with self.opener.open(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace"))


def get_showtimes(client):
    """Return {showtime_id: {"day", "time", "type"}} for every listed day."""
    page = client.get(MOVIE_URL)
    days = sorted(set(re.findall(r"LoadShowtimes\('(\d{2}-\d{2}-\d{4})'\)", page)),
                  key=lambda d: dt.datetime.strptime(d, "%d-%m-%Y"))
    today = dt.date.today()
    shows = {}
    for day in days:
        if dt.datetime.strptime(day, "%d-%m-%Y").date() < today:
            continue
        html = client.get(f"{MOVIE_URL}?business_day={day}&ajax=1")
        # Each experience block (Standard, 4DX, ...) is followed by its list of times.
        for block in re.split(r'<span class="ex_stand">', html)[1:]:
            kind = block.split("<", 1)[0].strip()
            for sid, t in re.findall(r'showtime-([0-9a-f]+)">\s*([^<]+?)\s*<', block):
                shows[sid] = {"day": day, "time": t, "type": kind}
        time.sleep(1)
    return shows


def get_seats(client, sid):
    """Return (seats, rows): seats = {"G3": "Standard"|"Occupied"|...}."""
    page = client.get(f"{BASE}/booking-{sid}")
    token = re.search(r"X-CSRF-TOKEN': '([^']+)", page).group(1)
    order_id = re.search(r'order_id\s*=\s*"([^"]+)"', page).group(1)
    hall_id = re.search(r'hall_id\s*=\s*"([^"]+)"', page).group(1)
    data = client.post(f"{BASE}/seat-plan",
                       {"showtime_id": sid, "order_id": order_id, "hall_id": hall_id},
                       {"X-CSRF-TOKEN": token})["data"]

    # app_id is "grid-<row>-<col>"; row letters come from SeatRowTitle cells.
    row_letter = {}
    for item in data:
        if item.get("st") == "SeatRowTitle" and item.get("st_txt"):
            row_letter[item["app_id"].split("-")[1]] = item["st_txt"].strip()
    seats = {}
    for item in data:
        st, txt = item.get("st"), item.get("st_txt") or ""
        num = re.sub(r"[^0-9]", "", txt)
        if st == "SeatRowTitle" or not num:
            continue
        letter = row_letter.get(item["app_id"].split("-")[1], "?")
        status = "Selected" if item.get("st_name") == "Selected" else st
        seats[f"{letter}{num}"] = status
    return seats


def show_dt(show):
    return dt.datetime.strptime(f"{show['day']} {show['time']}", "%d-%m-%Y %I:%M %p")


def wanted(show):
    """Only your days (no Sat/Tue) and times between earliest_time and latest_time."""
    try:
        when = show_dt(show)
    except ValueError:
        return True  # unknown time format: better to over-alert than miss it
    if when.strftime("%a") not in CONFIG["allowed_weekdays"]:
        return False
    hm = when.strftime("%H:%M")
    return CONFIG["earliest_time"] <= hm <= CONFIG["latest_time"]


def is_priority(show):
    day = dt.datetime.strptime(show["day"], "%d-%m-%Y").date()
    return day <= dt.datetime.strptime(CONFIG["priority_until"], "%Y-%m-%d").date()


def label(show):
    star = "⭐ " if is_priority(show) else ""
    return f"{star}{show_dt(show):%a} {show['day']} {show['time']} ({show['type']})"


def is_target(seat):
    m = re.fullmatch(r"([A-Z])(\d+)", seat)
    return bool(m) and m.group(1) in CONFIG["rows"] and int(m.group(2)) in CONFIG["seat_numbers"]


def send_email(subject, body):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, CONFIG["gmail_user"], CONFIG["notify_to"]
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(CONFIG["gmail_user"], CONFIG["gmail_app_password"].replace(" ", ""))
        s.send_message(msg)
    log(f"email sent: {subject}")


def should_run_now(now):
    """Task Scheduler fires every 30 min; before the switch date only run on the hour."""
    if now.hour in CONFIG["quiet_hours"]:
        return False
    switch = dt.datetime.strptime(CONFIG["every_30_min_from"], "%Y-%m-%d")
    return now >= switch or now.minute < 30


def print_map(show, seats):
    print(f"\n=== {label(show)} ===")
    rows = sorted({s[0] for s in seats})
    for r in rows:
        nums = sorted((int(s[1:]), st) for s, st in seats.items() if s[0] == r)
        free = [n for n, st in nums if st not in TAKEN]
        print(f"  {r}: free {free if free else '-'}")
    targets = sorted(s for s, st in seats.items() if is_target(s) and st not in TAKEN)
    print(f"  -> free target seats: {targets if targets else 'none'}")


def main():
    test = "--test" in sys.argv
    if "--email" in sys.argv:
        send_email("Cinema watcher: test email", "If you got this, email alerts work.")
        return
    now = dt.datetime.now()
    if not test and not should_run_now(now):
        return
    if now.date() > dt.datetime.strptime(CONFIG["stop_after"], "%Y-%m-%d").date():
        log("past stop date, nothing to do")
        return

    state = json.loads(STATE_FILE.read_text("utf-8")) if STATE_FILE.exists() else {}
    first_run = not state
    known_shows = state.get("shows", {})
    known_free = state.get("free", {})

    client = Client()
    all_shows = get_showtimes(client)
    shows = {sid: s for sid, s in all_shows.items() if wanted(s)}
    log(f"found {len(all_shows)} showtimes, {len(shows)} match your days/times")

    new_shows = [sid for sid in shows if sid not in known_shows]
    alerts, free_now = [], {}
    for sid, show in shows.items():
        try:
            seats = get_seats(client, sid)
        except Exception as e:
            log(f"seat check failed for {show['day']} {show['time']}: {e}")
            free_now[sid] = known_free.get(sid, [])
            continue
        if test:
            print_map(show, seats)
        free = sorted(s for s, st in seats.items() if is_target(s) and st not in TAKEN)
        free_now[sid] = free
        newly = [s for s in free if s not in known_free.get(sid, [])]
        if newly and not first_run:
            alerts.append((not is_priority(show), show_dt(show),
                           f"{label(show)}: {', '.join(newly)} now free  ->  {BASE}/showtime-{sid}"))
        time.sleep(CONFIG["delay_between_showtimes_sec"])

    if test:
        return

    if new_shows and not first_run:
        for sid in new_shows:
            s = shows[sid]
            alerts.append((not is_priority(s), show_dt(s),
                           f"NEW SHOWTIME {label(s)}  ->  {BASE}/showtime-{sid}"))

    alerts.sort(key=lambda a: (a[0], a[1]))  # priority days (16-18 Dec) first, then by date
    has_priority = any(not a[0] for a in alerts)

    if first_run:
        ordered = sorted(shows.items(), key=lambda kv: (not is_priority(kv[1]), show_dt(kv[1])))
        lines = [f"{label(s)}: {', '.join(free_now.get(sid, [])) or 'none'}" for sid, s in ordered]
        send_email("Cinema watcher started",
                   "Watching these showtimes (⭐ = priority days). Free target seats right now:\n\n"
                   + "\n".join(lines))
    elif alerts:
        tag = "⭐ PRIORITY DAY - " if has_priority else ""
        send_email(f"🎬 {tag}Seats free ({len(alerts)})",
                   "Book fast - freed seats can be grabbed quickly.\n\n"
                   + "\n\n".join(a[2] for a in alerts))
    else:
        log("no changes")

    STATE_FILE.write_text(json.dumps({"shows": shows, "free": free_now}, indent=1), "utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ERROR: {e!r}")
        raise
