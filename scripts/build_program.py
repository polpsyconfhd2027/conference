#!/usr/bin/env python3
"""Build the conference program from the program database in data/.

The database is four spreadsheet files (open them in ONLYOFFICE or Excel):
  data/schedule.csv   time slots of both days (blocks, breaks, keynote, ...), room of
                      the welcome, keynote etc. Times in one cell: 09:00–10:15
  data/sessions.csv   one row per session: block, room, title, chair, discussant
  data/talks.csv      one row per talk: session, order, speakers, authors, title, abstract
  data/rooms.csv      one row per room: room number, code letter, name shown in the program
  data/keynote.csv    the keynote: speaker, affiliation, talk title, abstract, chair, bio, photo

Typical changes
  * Speaker cancels      -> talks.csv: write "cancelled" in the status column
  * Different presenter  -> talks.csv: change the speakers cell (several: separate with ";")
  * Author list          -> talks.csv: authors cell, names separated by ";"
  * Move a session       -> sessions.csv: change block and/or room
  * Room of the keynote  -> schedule.csv: room column
  * Room names / codes   -> rooms.csv (a session in room 116 = C gets the code 2C in block 2)
  * Keynote title/abstract -> keynote.csv (goes to the schedule.csv row with kind "Keynote")
  * Add a chair          -> sessions.csv: fill in chair / discussant
Then run this script again. It checks for clashes (the same person in two
parallel sessions) and rebuilds:
  assets/program-data.js    overview schedule at the top of program.html
  assets/full-program.js    full program with abstracts on program.html
  print/booklet.html        printable A4 booklet
  assets/<PDF_FILE>         the downloadable PDF (needs Google Chrome or Chromium)
  program.html              keynote title/abstract (between the KEYNOTE TALK markers) and
                            version tags (?v=...) on the program files, so browsers load
                            the new files instead of old copies from their cache

Usage
  python3 scripts/build_program.py           # website files + PDF
  python3 scripts/build_program.py --no-pdf  # website files only

Only the Python standard library is required. If PyMuPDF is installed
(pip install pymupdf), the PDF also gets page numbers in the contents and
index, and bookmarks for every session.
"""
import csv
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import defaultdict
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent
DATA = SITE / "data"
ASSETS = SITE / "assets"
PRINT_DIR = SITE / "print"

# --------------------------------------------------------------------------
# Settings (texts that are not part of the database)
# --------------------------------------------------------------------------
PDF_FILE = "24h-polpsy-2027-program.pdf"
OVERVIEW = {
    "title": "24 Hours of Political Psychology",
    "dateRange": "February 11-12, 2027",
    "location": "Heidelberg, Germany",
    "note": "Overall schedule for the conference. See below for the full program "
            "with all sessions and abstracts. Check back regularly for updates.",
}
BOOKLET = {
    "header_left": "Conference Program",
    "header_right": "11–12 February 2027",
    "title": "24 Hours of Political Psychology",
    "subtitle": "7th Annual Meeting of the German Political Psychology Network",
    "theme": "Conference Theme: Digitalization, Discourse, and Democracy: "
             "Political Psychology in the Modern Age",
    "venue": "Charlotte Fresenius Hochschule · Heidelberg",
    "sponsor_text": "We thank the Charlotte Fresenius Hochschule for the financial and "
                    "organizational support of this year’s conference!",
}
# Shown for sessions without a chair, and as a general note while any session has none.
CHAIR_PLACEHOLDER = "will be assigned soon"
CHAIR_NOTE = "Chairs for the remaining sessions will be assigned soon."
# Shown while keynote.csv has no talk title / abstract yet.
KEYNOTE_TITLE_PLACEHOLDER = "Title to be announced"
KEYNOTE_ABSTRACT_PLACEHOLDER = "The abstract will be published soon."
INACTIVE = {"cancelled", "canceled", "removed", "hidden", "x"}
# How a room is shown when rooms.csv gives no name for it.
ROOM_LABEL = "Room {}"


# --------------------------------------------------------------------------
# Reading the database
# --------------------------------------------------------------------------
class Problems:
    def __init__(self):
        self.errors, self.warnings, self.notes = [], [], []

    def report(self):
        for label, items in (("ERROR", self.errors), ("WARNING", self.warnings), ("note", self.notes)):
            for item in items:
                print(f"  {label}: {item}")


def read_table(name, required, problems, optional=False):
    path = DATA / name
    if not path.exists():
        if not optional:
            problems.errors.append(f"{name} not found in {DATA}")
        return []
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:  # e.g. saved by Excel as "CSV (Windows)"
        text = raw.decode("cp1252")
        problems.warnings.append(f"{name} is not UTF-8; read it as Windows-1252. Save it as 'CSV UTF-8' next time.")
    first_line = text.splitlines()[0] if text else ""
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    rows = []
    for row in csv.DictReader(io.StringIO(text), delimiter=delimiter):
        clean = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if any(clean.values()):
            rows.append(clean)
    missing = [c for c in required if rows and c not in rows[0]]
    if missing:
        problems.errors.append(f"{name} is missing column(s): {', '.join(missing)}")
    return rows


def split_people(value):
    return [p.strip() for p in re.split(r";|\n", value or "") if p.strip()]


def person_key(name):
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z]", "", s)


TIME = re.compile(r"(\d{1,2})[:.](\d{2})")


def clean_time(value, what, problems):
    """'9:00 - 10:15', '09:00–10:15', '9.00 to 10.15' -> '09:00–10:15'; text such as 'open end' is kept.

    Times are kept in one cell on purpose: spreadsheet programs turn a cell with only
    '10:15' into a time value and may save it back as '10:14' (ONLYOFFICE does).
    """
    v = (value or "").strip()
    if not v:
        problems.errors.append(f"schedule.csv: '{what}' has no time")
        return ""
    parts = re.split(r"\s*[–—]\s*|\s+-\s+|\s+(?:to|bis)\s+|(?<=\d)-(?=\d)", v)
    out = []
    for part in parts:
        m = TIME.fullmatch(part.strip())
        if m:
            h, mi = int(m.group(1)), int(m.group(2))
            if h > 24 or mi > 59:
                problems.errors.append(f"schedule.csv: '{what}' has the impossible time {part}")
            elif mi % 5:
                problems.warnings.append(f"schedule.csv: '{what}' at {part}? Not a 5-minute step: spreadsheet programs "
                                         "sometimes save times a minute too early, please check.")
            out.append(f"{h:02d}:{mi:02d}")
        elif re.search(r"\d", part):
            problems.errors.append(f"schedule.csv: the time of '{what}' reads '{v}', which is not a time "
                                   "(a spreadsheet may have turned it into a date). Write it as 12:30–13:00.")
            return v
        else:
            out.append(part.strip())  # e.g. "open end"
    return "–".join(out)


# --------------------------------------------------------------------------
# Rooms
# --------------------------------------------------------------------------
def room_key(value):
    """'003', '03' and '3' are the same room (spreadsheets like to drop leading zeros)."""
    v = re.sub(r"\s+", " ", (value or "").strip()).upper()
    return (v.lstrip("0") or "0") if v.isdigit() else v


class Rooms:
    """rooms.csv: room -> code letter (used in session codes such as 2C) and display name."""

    def __init__(self, rows, problems):
        self.problems = problems
        self.by_key, self.codes = {}, {}
        for i, r in enumerate(rows, 2):
            room, code = r.get("room", ""), r.get("code", "").upper()
            if not room or not code:
                problems.errors.append(f"rooms.csv line {i}: room and code are both needed")
                continue
            if not re.fullmatch(r"[A-Z0-9]+", code):
                problems.errors.append(f"rooms.csv: code '{code}' of room {room} may only contain letters/digits")
                continue
            key = room_key(room)
            if key in self.by_key:
                problems.errors.append(f"rooms.csv: room {room} is listed twice")
                continue
            if code in self.codes:
                problems.errors.append(f"rooms.csv: code {code} is used for room {self.codes[code]['room']} and room {room}")
                continue
            entry = {"room": room, "code": code, "name": r.get("name") or ROOM_LABEL.format(room)}
            self.by_key[key] = self.codes[code] = entry
        self.from_file = bool(self.by_key)

    def for_session(self, value, sid):
        """The room entry of a session; rooms missing in rooms.csv get the next free letter."""
        key = room_key(value)
        if key not in self.by_key:
            if re.fullmatch(r"[A-Z]", key) and key not in self.codes:
                code = key  # a plain room letter (A-E) as in the first version of the database
            else:
                code = next(c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in self.codes)
                message = (f"sessions.csv: room '{value}' ({sid}) is not in rooms.csv, so it got the code letter {code}. "
                           "Add the room to rooms.csv to choose the letter and name.")
                (self.problems.warnings if self.from_file else self.problems.notes).append(message)
            entry = {"room": value, "code": code, "name": ROOM_LABEL.format(value)}
            self.by_key[key] = self.codes[code] = entry
        return self.by_key[key]

    def label(self, value):
        """Display name for a room in schedule.csv (free text such as 'Aula' is kept)."""
        if not value:
            return ""
        entry = self.by_key.get(room_key(value))
        if entry:
            return entry["name"]
        return ROOM_LABEL.format(value) if re.fullmatch(r"\d+[A-Za-z]?|[A-Za-z]", value) else value


def load(problems):
    schedule = read_table("schedule.csv", ["day", "date", "title", "kind", "block"], problems)
    sessions = read_table("sessions.csv", ["session_id", "block", "room", "type", "title", "chair", "discussant", "status"], problems)
    talks = read_table("talks.csv", ["talk_id", "session_id", "order", "speakers", "title", "abstract", "status"], problems)
    rooms = Rooms(read_table("rooms.csv", ["room", "code"], problems, optional=True), problems)
    keynotes = read_table("keynote.csv", ["speaker", "title", "abstract"], problems, optional=True)
    if problems.errors:
        return None

    days, blocks = [], {}
    for item in schedule:
        if not days or days[-1]["title"] != item["day"]:
            days.append({"title": item["day"], "date": item["date"], "items": []})
        # "time" (09:00–10:15); older files had separate "start" and "end" columns
        raw_time = item.get("time") or "–".join(x for x in (item.get("start", ""), item.get("end", "")) if x)
        entry = {"time": clean_time(raw_time, f'{item["day"]}: {item["title"]}', problems),
                 "title": item["title"], "kind": item["kind"],
                 "room": "" if item["block"] else rooms.label(item.get("room", "")),
                 "link": item.get("link", "")}  # optional: where the title links to in the website overview
        if item["block"]:
            entry["block"] = item["block"]
            entry["sessions"] = []
            entry["day"] = item["day"]
            entry["date"] = item["date"]
            blocks[item["block"]] = entry
        days[-1]["items"].append(entry)
    attach_keynotes(days, keynotes, problems)

    by_id, slots = {}, {}
    for s in sessions:
        sid = s["session_id"]
        if not sid:
            problems.errors.append(f"sessions.csv: a row without session_id ({s.get('title', '')[:40]})")
            continue
        if sid in by_id:
            problems.errors.append(f"sessions.csv: session_id '{sid}' is used twice")
            continue
        s["active"] = s["status"].lower() not in INACTIVE
        s["talks"] = []
        by_id[sid] = s
        if not s["active"]:
            continue
        if s["block"] not in blocks:
            problems.errors.append(f"sessions.csv: '{sid}' has block '{s['block']}', which is not in schedule.csv")
            continue
        if not s["room"]:
            problems.errors.append(f"sessions.csv: '{sid}' has no room")
            continue
        s["room_info"] = rooms.for_session(s["room"], sid)
        slot = (s["block"], s["room_info"]["code"])
        if slot in slots:
            problems.errors.append(f"sessions.csv: '{sid}' and '{slots[slot]}' are both in block {slot[0]}, room {s['room']}")
        slots[slot] = sid

    for i, t in enumerate(talks):
        s = by_id.get(t["session_id"])
        if s is None:
            problems.errors.append(f"talks.csv: talk '{t['talk_id'] or i + 2}' points to unknown session_id '{t['session_id']}'")
            continue
        if t["status"].lower() in INACTIVE:
            continue
        try:
            order = float(t["order"].replace(",", "."))
        except ValueError:
            order = 1000 + i
        s["talks"].append({"order": order, "row": i, "speakers": split_people(t["speakers"]),
                           "authors": split_people(t.get("authors", "")),
                           "title": t["title"], "abstract": t["abstract"], "id": t["talk_id"]})

    for sid, s in by_id.items():
        if not s["active"]:
            continue
        s["talks"].sort(key=lambda t: (t["order"], t["row"]))
        s["room_code"] = s["room_info"]["code"]
        s["room_name"] = s["room_info"]["name"]
        s["code"] = f"{s['block']}{s['room_code']}"
        s["chairs"] = split_people(s["chair"])
        s["discussants"] = split_people(s["discussant"])
        if not s["talks"]:
            problems.warnings.append(f"session {s['code']} '{s['title']}' has no active talks")
        if s["block"] in blocks:
            blocks[s["block"]]["sessions"].append(s)
        for t in s["talks"]:
            if not t["abstract"]:
                problems.notes.append(f"{s['code']} {', '.join(t['speakers'])}: no abstract")
            if not t["speakers"]:
                problems.warnings.append(f"{s['code']} talk '{t['title'][:50]}' has no speaker")
    for b in blocks.values():
        b["sessions"].sort(key=lambda s: (len(s["room_code"]), s["room_code"]))
    check_clashes(blocks, problems)
    used = {s["room_code"]: s["room_name"] for b in blocks.values() for s in b["sessions"]}
    room_list = [{"code": c, "name": used[c]} for c in sorted(used, key=lambda c: (len(c), c))]
    return {"days": days, "blocks": blocks, "rooms": room_list}


def room_legend(program):
    """'A = Room 003 · B = Room 014 · ...'"""
    return " · ".join(f'{r["code"]} = {r["name"]}' for r in program["rooms"])


def paragraphs(text):
    """Line breaks inside a spreadsheet cell start a new paragraph."""
    return [p.strip() for p in re.split(r"\n+", text or "") if p.strip()]


def attach_keynotes(days, rows, problems):
    """keynote.csv rows go, in order, to the schedule.csv rows whose kind is 'Keynote'."""
    slots = [it for day in days for it in day["items"] if it["kind"].strip().lower() == "keynote"]
    rows = [r for r in rows if r.get("status", "").lower() not in INACTIVE]
    if len(rows) > len(slots):
        problems.warnings.append(f"keynote.csv has {len(rows)} keynote(s), but schedule.csv has {len(slots)} row(s) "
                                 "with kind 'Keynote'. Only the first one(s) are shown.")
    for i, (slot, r) in enumerate(zip(slots, rows), 1):
        photo = r.get("photo", "")
        if photo and not (SITE / photo).is_file():
            problems.warnings.append(f"keynote.csv: photo '{photo}' not found. Give the path inside the website "
                                     "folder, e.g. assets/Sacha_Picture.jpg")
            photo = ""
        k = {"id": f"keynote-{i}", "speaker": r.get("speaker", ""), "affiliation": r.get("affiliation", ""),
             "title": r.get("title", ""), "abstract": r.get("abstract", ""), "chairs": split_people(r.get("chair", "")),
             "bio": r.get("bio", ""), "photo": photo, "website": r.get("website", "")}
        if not k["speaker"]:
            problems.errors.append(f"keynote.csv line {i + 1}: the speaker is missing")
        missing = [w for w in ("title", "abstract") if not k[w]]
        if missing:
            problems.notes.append(f"keynote {k['speaker']}: no {' and no '.join(missing)} yet")
        slot["keynote"] = k


def people_of(session):
    roles = defaultdict(set)
    for n in session["chairs"]:
        roles[n].add("chair")
    for n in session["discussants"]:
        roles[n].add("discussant")
    for t in session["talks"]:
        for n in t["speakers"]:
            roles[n].add("speaker")
    return roles


def check_clashes(blocks, problems):
    """The same person must not be needed in two parallel sessions."""
    for b in blocks.values():
        seen = defaultdict(list)
        for s in b["sessions"]:
            for name, roles in people_of(s).items():
                seen[person_key(name)].append((name, s["code"], "/".join(sorted(roles))))
        for entries in seen.values():
            if len({code for _, code, _ in entries}) > 1:
                where = ", ".join(f"{code} ({roles})" for _, code, roles in entries)
                problems.warnings.append(f"CLASH in block {b['block']}: {entries[0][0]} is in {where}")
        # Co-authors who do not present: not a hard clash, but they cannot attend both sessions
        coauthors = defaultdict(set)
        for s in b["sessions"]:
            for t in s["talks"]:
                for name in t["authors"]:
                    coauthors[person_key(name)].add((name, s["code"]))
        for key, entries in coauthors.items():
            codes = sorted({code for _, code in entries} | {code for _, code, _ in seen.get(key, [])})
            if len(codes) > 1 and len({code for _, code, _ in seen.get(key, [])}) <= 1:
                problems.notes.append(f"block {b['block']}: co-author {sorted(entries)[0][0]} has talks in {', '.join(codes)}")


# --------------------------------------------------------------------------
# Website data
# --------------------------------------------------------------------------
def session_json(s):
    return {
        "id": s["session_id"], "code": s["code"], "room": s["room_name"],
        "type": s["type"], "title": s["title"], "chairs": s["chairs"], "discussants": s["discussants"],
        "talks": [{"speakers": t["speakers"], "authors": shown_authors(t), "title": t["title"], "abstract": t["abstract"]}
                  for t in s["talks"]],
    }


def shown_authors(talk):
    """The author list, unless it only repeats the speaker(s)."""
    if {person_key(a) for a in talk["authors"]} <= {person_key(p) for p in talk["speakers"]}:
        return []
    return talk["authors"]


def missing_chairs(program):
    return any(not s["chairs"] for b in program["blocks"].values() for s in b["sessions"])


def write_website_data(program):
    overview_days = []
    for day in program["days"]:
        items = []
        for it in day["items"]:
            entry = {"time": it["time"].replace("–", "-"), "title": it["title"], "tags": [it["kind"]]}
            if "block" in it:
                entry["link"] = f"#block-{it['block']}"
                entry["meta"] = f"{len(it['sessions'])} parallel sessions"
            elif it["room"]:
                entry["meta"] = it["room"]
            if "keynote" in it:
                entry["link"] = "#" + it["keynote"]["id"]
            if it["link"]:
                entry["link"] = it["link"]
            items.append(entry)
        overview_days.append({"title": day["title"], "date": day["date"], "sessions": items})
    write_js(ASSETS / "program-data.js", "programData", {"overview": OVERVIEW, "days": overview_days})

    full_days = []
    for day in program["days"]:
        items = []
        for it in day["items"]:
            if it["kind"].lower() == "break":
                continue
            entry = {"time": it["time"], "title": it["title"], "kind": it["kind"]}
            if it["room"]:
                entry["room"] = it["room"]
            if "block" in it:
                entry["block"] = it["block"]
                entry["sessions"] = [session_json(s) for s in it["sessions"]]
            if "keynote" in it:
                entry["keynote"] = it["keynote"]
            items.append(entry)
        full_days.append({"title": day["title"], "date": day["date"], "items": items})
    write_js(ASSETS / "full-program.js", "fullProgramData", {
        "published": True,
        "note": "Click a talk to read its abstract. " + code_explanation(program),
        "chairPlaceholder": CHAIR_PLACEHOLDER,
        "chairNote": CHAIR_NOTE if missing_chairs(program) else "",
        "keynoteTitlePlaceholder": KEYNOTE_TITLE_PLACEHOLDER,
        "keynoteAbstractPlaceholder": KEYNOTE_ABSTRACT_PLACEHOLDER,
        "rooms": program["rooms"],
        "pdfUrl": f"assets/{PDF_FILE}?v={dt.datetime.now():%Y%m%d%H%M}",
        "updated": dt.date.today().isoformat(),
        "days": full_days,
    })


# Files of the program page that change with a build; program.html loads them with ?v=<content hash>.
VERSIONED = ["assets/styles.css", "assets/program-data.js", "assets/full-program.js", "assets/site.js", "assets/program.js"]
KEYNOTE_MARKERS = (r"(<!-- KEYNOTE TALK START[^>]*-->)", r"(\s*<!-- KEYNOTE TALK END -->)")


def keynote_box_html(program, indent="              "):
    """Talk title and abstract for the keynote box on program.html."""
    parts = []
    for day in program["days"]:
        for it in day["items"]:
            k = it.get("keynote")
            if not k:
                continue
            when = " · ".join(x for x in (day["date"], it["time"], it["room"]) if x)
            title = E(k["title"]) if k["title"] else f'<span class="keynote-tba">{E(KEYNOTE_TITLE_PLACEHOLDER)}</span>'
            abstract = "".join(f"\n{indent}  <p>{E(x)}</p>" for x in paragraphs(k["abstract"])) or \
                f'\n{indent}  <p class="keynote-tba">{E(KEYNOTE_ABSTRACT_PLACEHOLDER)}</p>'
            parts.append(f'\n{indent}<div class="keynote-talk">'
                         f'\n{indent}  <p class="keynote-talk-when">Keynote talk · {E(when)}</p>'
                         f'\n{indent}  <h3 class="keynote-talk-title">{title}</h3>{abstract}'
                         f'\n{indent}  <p><a class="keynote-talk-link" href="#{k["id"]}">In the full program</a></p>'
                         f'\n{indent}</div>')
    return "".join(parts)


def update_program_page(program, problems):
    """Write the keynote talk into program.html and add version tags to the program files."""
    page = SITE / "program.html"
    if not page.exists():
        return
    text = page.read_text(encoding="utf-8")
    new = text
    start, end = KEYNOTE_MARKERS
    if re.search(start + r".*?" + end, new, flags=re.S):
        box = keynote_box_html(program)
        new = re.sub(start + r".*?" + end, lambda m: m.group(1) + box + m.group(2), new, count=1, flags=re.S)
    elif any("keynote" in it for d in program["days"] for it in d["items"]):
        problems.notes.append("program.html has no KEYNOTE TALK markers, so the keynote box there was not updated")
    for rel in VERSIONED:
        f = SITE / rel
        if f.exists():
            v = hashlib.md5(f.read_bytes()).hexdigest()[:10]
            new = re.sub(r'(["\'])' + re.escape(rel) + r'(\?v=[^"\']*)?\1', lambda m: f"{m.group(1)}{rel}?v={v}{m.group(1)}", new)
    if new != text:
        page.write_text(new, encoding="utf-8")


def write_js(path, var, data):
    body = json.dumps(data, ensure_ascii=False, indent=2)
    path.write_text(
        "// GENERATED FILE - do not edit by hand.\n"
        "// Edit the files in data/ and run: python3 scripts/build_program.py\n\n"
        f"window.{var} = {body};\n", encoding="utf-8")


# --------------------------------------------------------------------------
# Printable booklet (A4)
# --------------------------------------------------------------------------
E = html.escape


def surname_key(name):
    parts = name.split()
    return (person_key(parts[-1]) if parts else "", person_key(name))


def booklet_html(program, pages=None, markers=False):
    """pages: {anchor: page number} from a first rendering pass (or None)."""
    pages = pages or {}
    B = BOOKLET

    def pg(anchor):
        return str(pages.get(anchor, "")) if pages else ""

    def marker(anchor):
        return f'<span class="mk">@@{anchor}@@</span>' if markers else ""

    def leader_row(code, title, meta, anchor):
        return (f'<a class="toc-row" href="#{anchor}"><span class="code">{E(code)}</span>'
                f'<span class="toc-title">{E(title)}<span class="toc-meta">{E(meta)}</span></span>'
                f'<span class="dots"></span><span class="pg">{pg(anchor)}</span></a>')

    footer_logos = ('<div class="cover-logos"><img src="../assets/Logo-CFH-bourdaux-01.svg" alt="Charlotte Fresenius Hochschule">'
                    '<img src="../assets/hd_logo_standard_sw_16cm_rgb.png" alt="Universität Heidelberg"></div>')
    head_line = f'<div class="cover-head"><span>{E(B["header_left"])}</span><span>{E(B["header_right"])}</span></div>'
    out = [f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>{E(B['title'])} 2027 – {E(B['header_left'])}</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&family=Instrument+Serif:ital@0;1&display=block" rel="stylesheet">
<style>{BOOKLET_CSS.replace('%HL%', css_str(B['header_left'])).replace('%HR%', css_str(B['header_right']))}</style>
</head><body>
<section class="cover">{head_line}
  <h1 class="cover-title">{E(B['title'])}</h1>
  <p class="cover-sub">{E(B['subtitle'])}</p>
  <img class="cover-network" src="../assets/Logo_PolPsyNetDE_New_v2.png" alt="Political Psychology Network DE">
  <p class="cover-theme">{E(B['theme'])}</p>
  <p class="cover-venue">{E(B['venue'])}</p>
  {footer_logos}
</section>
<section class="cover sponsor">{head_line}
  <p class="sponsor-label">SPONSORING</p>
  <h1 class="cover-title">Thank you!</h1>
  <p class="sponsor-text">{E(B['sponsor_text'])}</p>
  <img class="sponsor-logo" src="../assets/Logo-CFH-bourdaux-01.svg" alt="Charlotte Fresenius Hochschule">
  {footer_logos}
</section>
"""]
    # Overview / contents: one page per day
    for di, day in enumerate(program["days"]):
        out.append(f'<section class="glance">{marker("glance-" + str(di))}')
        out.append(f'<p class="kicker">Program at a Glance</p><h1>{E(day["title"])} · {E(day["date"])}</h1>')
        if di == 0:
            chair_note = f" {E(CHAIR_NOTE)}" if missing_chairs(program) else ""
            out.append(f'<p class="hint">{E(code_explanation(program))} '
                       'Page numbers lead to the session in this booklet.'
                       f'{chair_note}</p>')
        out.append('<div class="glance-list">')
        for it in day["items"]:
            cls = "g-item g-" + re.sub(r"[^a-z]", "", it["kind"].lower())
            if "block" in it:
                rows = "".join(leader_row(s["code"], s["title"], f'{s["room_name"]} · {s["type"]}',
                                          "s-" + s["code"]) for s in it["sessions"])
                out.append(f'<div class="{cls}"><div class="g-time">{E(it["time"])}</div><div class="g-body">'
                           f'<a class="g-title" href="#block-{it["block"]}">{E(it["title"])}</a>{rows}</div></div>')
            else:
                room = f'<span class="g-room">{E(it["room"])}</span>' if it["room"] else ""
                k = it.get("keynote")
                talk = leader_row("", k["title"] or KEYNOTE_TITLE_PLACEHOLDER,
                                  " · ".join(x for x in (k["speaker"], k["affiliation"]) if x), k["id"]) if k else ""
                out.append(f'<div class="{cls}"><div class="g-time">{E(it["time"])}</div>'
                           f'<div class="g-body"><span class="g-title">{E(it["title"])}</span>{room}{talk}</div></div>')
        out.append("</div>")
        if di == len(program["days"]) - 1:
            out.append('<div class="glance-extra">' + leader_row("", "Index of Speakers, Chairs and Discussants", "", "index") + "</div>")
        out.append("</section>")

    # Detailed program: the blocks and the keynote, in the order of the schedule
    for day in program["days"]:
        for it in day["items"]:
            if "keynote" in it:
                out.append(keynote_html(day, it, it["keynote"], marker(it["keynote"]["id"])))
            if "block" not in it:
                continue
            b = it
            out.append(f'<section class="block" id="block-{b["block"]}">{marker("block-" + b["block"])}'
                       f'<p class="kicker">{E(b["day"])} · {E(b["date"])}</p>'
                       f'<h1>{E(b["title"])}<span class="block-time">{E(b["time"])}</span></h1><div class="block-toc">')
            for s in b["sessions"]:
                out.append(f'<a href="#s-{s["code"]}"><span class="code">{s["code"]}</span>{E(s["title"])}</a>')
            out.append("</div>")
            for s in b["sessions"]:
                roles = []
                if s["chairs"]:
                    roles.append("Chair: " + ", ".join(map(E, s["chairs"])))
                else:
                    roles.append(f'Chair: <span class="tba">{E(CHAIR_PLACEHOLDER)}</span>')
                if s["discussants"]:
                    roles.append("Discussant: " + ", ".join(map(E, s["discussants"])))
                talks = [talk_html(i, t) for i, t in enumerate(s["talks"], 1)]
                first = talks[0] if talks else ""
                out.append(
                    f'<article class="session" id="s-{s["code"]}"><div class="keep">{marker("s-" + s["code"])}'
                    f'<div class="s-head"><span class="code big">{s["code"]}</span>'
                    f'<span class="s-meta">{E(s["room_name"])} · {E(s["type"])} · {E(b["time"])}</span></div>'
                    f'<h2>{E(s["title"])}</h2>' + (f'<p class="roles">{" · ".join(roles)}</p>' if roles else "") +
                    first + "</div>" + "".join(talks[1:]) + "</article>")
            out.append("</section>")

    # Index of people
    index = defaultdict(list)
    names = {}
    for b in program["blocks"].values():
        for s in b["sessions"]:
            for name, roles in people_of(s).items():
                k = person_key(name)
                names.setdefault(k, name)
                index[k].append((s["code"], sorted(roles - {"speaker"})))
    for day in program["days"]:
        for it in day["items"]:
            kn = it.get("keynote")
            for name, roles in ([(kn["speaker"], []), *[(c, ["chair"]) for c in kn["chairs"]]] if kn else []):
                k = person_key(name)
                names.setdefault(k, name)
                index[k].append((kn["id"], roles))
    out.append(f'<section class="index" id="index">{marker("index")}<p class="kicker">Index</p>'
               '<h1>Speakers, Chairs and Discussants</h1><div class="ix-cols">')
    for k in sorted(index, key=lambda k: surname_key(names[k])):
        refs = []
        for code, roles in sorted(set((c, tuple(r)) for c, r in index[k])):
            role = f' <i>{"/".join(roles)}</i>' if roles else ""
            anchor, label = (code, "Keynote") if code.startswith("keynote") else ("s-" + code, code)
            p = pg(anchor)
            refs.append(f'<a href="#{anchor}">{label}{role}{(" · " + p) if p else ""}</a>')
        out.append(f'<p class="ix"><span class="ix-name">{E(names[k])}</span> <span class="ix-refs">{", ".join(refs)}</span></p>')
    out.append("</div></section></body></html>")
    return "\n".join(out)


def code_explanation(program):
    """Plain text: 'Session codes: ... (e.g. 1A = Session Block 1 in Room 003). Rooms: A = Room 003 · ...'"""
    first = next((s for b in program["blocks"].values() for s in b["sessions"]), None)
    text = "Session codes: the number is the session block, the letter the room"
    if first:
        text += f' (e.g. {first["code"]} = {program["blocks"][first["block"]]["title"]} in {first["room_name"]})'
    text += "."
    if program["rooms"]:
        text += f" Rooms: {room_legend(program)}."
    return text


def keynote_html(day, item, k, mark=""):
    """One page for the keynote: speaker, talk title, abstract, short bio."""
    meta = [E(item["room"])] if item["room"] else []
    if k["chairs"]:
        meta.append("Chair: " + ", ".join(map(E, k["chairs"])))
    photo = f'<img class="kn-photo" src="../{E(k["photo"])}" alt="{E(k["speaker"])}">' if k["photo"] else ""
    web = re.sub(r"^https?://(www\.)?|/$", "", k["website"])
    web = f'<p class="kn-web"><a href="{E(k["website"])}">{E(web)}</a></p>' if web else ""
    aff = f'<p class="kn-aff">{E(k["affiliation"])}</p>' if k["affiliation"] else ""
    title = E(k["title"]) if k["title"] else f'<span class="tba">{E(KEYNOTE_TITLE_PLACEHOLDER)}</span>'
    abstract = "".join(f"<p>{E(x)}</p>" for x in paragraphs(k["abstract"])) or \
        f'<p class="tba">{E(KEYNOTE_ABSTRACT_PLACEHOLDER)}</p>'
    bio = ('<p class="kicker kn-label">About the speaker</p><div class="kn-bio">' +
           "".join(f"<p>{E(x)}</p>" for x in paragraphs(k["bio"])) + "</div>") if k["bio"] else ""
    return (f'<section class="keynote" id="{k["id"]}">{mark}'
            f'<p class="kicker">{E(day["title"])} · {E(day["date"])}</p>'
            f'<h1>{E(item["kind"])}<span class="block-time">{E(item["time"])}</span></h1>'
            + (f'<p class="kn-meta">{" · ".join(meta)}</p>' if meta else "") +
            f'<div class="kn-speaker">{photo}<div><p class="kn-name">{E(k["speaker"])}</p>{aff}{web}</div></div>'
            f'<h2 class="kn-title">{title}</h2><div class="kn-abstract">{abstract}</div>{bio}</section>')


def talk_html(i, t):
    speakers = " & ".join(map(E, t["speakers"])) if len(t["speakers"]) <= 2 else ", ".join(map(E, t["speakers"]))
    abstract = f'<p class="abstract">{E(t["abstract"])}</p>' if t["abstract"] else ""
    authors = shown_authors(t)
    authors = f'<p class="authors">Authors: {", ".join(map(E, authors))}</p>' if authors else ""
    return (f'<div class="talk"><div class="t-num">{i}</div><div class="t-body">'
            f'<p class="speaker">{speakers}</p><h3>{E(t["title"])}</h3>{authors}{abstract}</div></div>')


def css_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


BOOKLET_CSS = r"""
:root { --ink:#301E26; --accent:#691E40; --muted:#6f5b65; --line:#e7dde2; --soft:#f7f2f4; }
@page { size: A4; margin: 21mm 19mm 18mm 19mm;
  @top-left { content: %HL%; font: 600 8pt "Manrope", sans-serif; color: var(--accent); vertical-align: bottom; padding-bottom: 5mm; }
  @top-right { content: %HR%; font: 600 8pt "Manrope", sans-serif; color: var(--accent); vertical-align: bottom; padding-bottom: 5mm; }
  @bottom-center { content: counter(page); font: 600 8pt "Manrope", sans-serif; color: var(--muted); vertical-align: top; padding-top: 5mm; } }
@page cover { margin: 0; @top-left { content: none; } @top-right { content: none; } @bottom-center { content: none; } }
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { margin: 0; font-family: "Manrope", sans-serif; font-size: 9.5pt; line-height: 1.45; color: var(--ink); }
a { color: inherit; text-decoration: none; }
.mk { position: absolute; left: 0; top: 0; font-size: 1pt; color: #fff; }
h1, h2 { font-family: "Instrument Serif", serif; font-weight: 400; letter-spacing: -0.01em; margin: 0; }
.kicker { margin: 0 0 1.5mm; color: var(--accent); font-size: 8pt; font-weight: 800; letter-spacing: .12em; text-transform: uppercase; }

/* Cover pages: the A5 booklet layout, scaled to A4 */
.cover { page: cover; position: relative; width: 210mm; height: 297mm; padding: 11mm 13mm 0; break-after: page; overflow: hidden; text-align: center; }
.cover-head { display: flex; justify-content: space-between; font-size: 11pt; color: var(--accent); text-align: left; }
.cover-title { font-size: 66pt; line-height: 1.02; margin: 9mm auto 0; max-width: 150mm; color: var(--ink); }
.cover-sub { font-size: 14pt; margin: 2mm 0 0; }
.cover-network { width: 171mm; margin: 12mm auto 0; display: block; }
.cover-theme { font-size: 14pt; margin: 12mm 8mm 0; line-height: 1.35; }
.cover-venue { font-size: 14pt; margin: 7mm 0 0; }
.cover-logos { position: absolute; left: 13mm; right: 13mm; bottom: 9mm; display: flex; justify-content: space-between; align-items: flex-end; }
.cover-logos img:first-child { width: 44mm; }
.cover-logos img:last-child { width: 44mm; }
.sponsor { text-align: left; }
.sponsor-label { font-size: 11pt; color: var(--accent); margin: 8mm 0 0; }
.sponsor .cover-title { text-align: center; margin-top: 8mm; max-width: none; }
.sponsor-text { font-size: 14pt; margin: 6mm 0 0; line-height: 1.4; }
.sponsor-logo { display: block; width: 184mm; margin: 12mm 0 0; }

/* Program at a glance / contents */
.glance { position: relative; break-after: page; }
.glance h1 { font-size: 25pt; line-height: 1.05; margin-bottom: 2mm; }
.hint { margin: 0 0 3mm; color: var(--muted); font-size: 8pt; }
.g-item { display: grid; grid-template-columns: 27mm 1fr; gap: 4mm; padding: 1.6mm 0; border-top: 0.6pt solid var(--line); break-inside: avoid; }
.g-time { font-weight: 800; color: var(--accent); font-size: 9pt; }
.g-title { font-weight: 700; font-size: 9.5pt; }
.g-break .g-title, .g-break .g-time { color: var(--muted); font-weight: 500; }
.g-keynote .g-title { font-family: "Instrument Serif", serif; font-size: 13pt; font-weight: 400; line-height: 1.1; }
.g-room { display: block; margin-top: 0.3mm; color: var(--muted); font-size: 7.6pt; font-weight: 600; }
.toc-row { display: flex; align-items: baseline; gap: 2mm; margin-top: 0.9mm; font-size: 8.8pt; line-height: 1.32; }
.toc-title { flex: 0 1 auto; }
.toc-meta { display: block; color: var(--muted); font-size: 7.2pt; line-height: 1.25; }
.dots { flex: 1 1 8mm; border-bottom: 0.8pt dotted #b9a7b0; transform: translateY(-1mm); min-width: 6mm; }
.pg { flex: 0 0 8mm; text-align: right; font-weight: 700; }
.code { display: inline-block; flex: 0 0 auto; min-width: 7.5mm; padding: 0.3mm 1.2mm; border-radius: 1mm; background: var(--accent); color: #fff; font-size: 7.5pt; font-weight: 800; text-align: center; line-height: 1.35; }
.code:empty { background: none; }
.glance-extra { margin-top: 5mm; padding-top: 2mm; border-top: 0.6pt solid var(--line); font-weight: 700; }

/* Session blocks */
.block { position: relative; break-before: page; }
.block h1 { font-size: 32pt; line-height: 1; display: flex; align-items: baseline; gap: 5mm; }
.block-time { font-family: "Manrope", sans-serif; font-size: 13pt; font-weight: 800; color: var(--accent); letter-spacing: 0; }
.block-toc { margin: 4mm 0 6mm; padding: 3mm 4mm; background: var(--soft); border-radius: 2mm; display: grid; gap: 1.4mm; font-size: 8.8pt; }
.block-toc a { display: flex; gap: 2.5mm; align-items: baseline; }
.session { position: relative; margin-top: 7mm; }
.keep > .s-head, .keep > h2, .keep > .roles { break-after: avoid; break-inside: avoid; }
.s-head { display: flex; align-items: center; gap: 3mm; padding-top: 3mm; border-top: 1.4pt solid var(--accent); }
.code.big { font-size: 10pt; padding: 0.6mm 2mm; min-width: 10mm; }
.s-meta { color: var(--muted); font-size: 8.3pt; font-weight: 600; }
.session h2 { font-size: 20pt; line-height: 1.1; margin: 2.5mm 0 1mm; }
.roles { margin: 0 0 1mm; font-size: 8.8pt; font-weight: 600; color: var(--accent); }
.talk { display: grid; grid-template-columns: 6mm 1fr; gap: 2mm; padding: 3mm 0 2.5mm; border-bottom: 0.6pt solid var(--line); }
.speaker, .talk h3, .authors { break-after: avoid; break-inside: avoid; }
.authors { margin: -0.6mm 0 1.6mm; font-size: 8pt; line-height: 1.35; color: var(--muted); }
.tba { font-weight: 500; font-style: italic; color: var(--muted); }
.talk:last-child { border-bottom: 0; }
.t-num { font-weight: 800; color: var(--accent); font-size: 9pt; }
.speaker { margin: 0; font-weight: 800; font-size: 9pt; }
.talk h3 { margin: 0.6mm 0 1.4mm; font-size: 10pt; font-weight: 700; line-height: 1.3; }
.abstract { margin: 0; font-size: 8.4pt; line-height: 1.45; color: #4a3841; text-align: justify; hyphens: auto; orphans: 4; widows: 4; }

/* Keynote */
.keynote { position: relative; break-before: page; }
.keynote h1 { font-size: 32pt; line-height: 1; display: flex; align-items: baseline; gap: 5mm; }
.kn-meta { margin: 2.5mm 0 0; font-size: 9pt; font-weight: 700; color: var(--accent); }
.kn-speaker { display: flex; align-items: center; gap: 6mm; margin-top: 6mm; padding-top: 5mm; border-top: 1.4pt solid var(--accent); }
.kn-photo { width: 34mm; height: 34mm; border-radius: 3mm; object-fit: cover; flex: 0 0 auto; }
.kn-name { margin: 0; font-family: "Instrument Serif", serif; font-size: 26pt; line-height: 1.05; }
.kn-aff { margin: 1.2mm 0 0; font-size: 10pt; font-weight: 700; }
.kn-web { margin: 0.6mm 0 0; font-size: 8.5pt; color: var(--muted); }
.kn-title { font-size: 22pt; line-height: 1.12; margin: 8mm 0 3.5mm; }
.kn-abstract p { margin: 0 0 2.2mm; font-size: 9.8pt; line-height: 1.55; text-align: justify; hyphens: auto; }
.kn-label { margin-top: 7mm; }
.kn-bio p { margin: 0 0 1.5mm; font-size: 8.8pt; line-height: 1.5; color: var(--muted); }

/* Index */
.index { position: relative; break-before: page; }
.index h1 { font-size: 27pt; margin-bottom: 5mm; }
.ix-cols { columns: 3; column-gap: 7mm; font-size: 8pt; }
.ix { margin: 0 0 1.3mm; break-inside: avoid; line-height: 1.3; }
.ix-name { font-weight: 700; }
.ix-refs { color: var(--muted); white-space: normal; }
.ix-refs i { font-style: normal; font-size: 7pt; }
"""


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------
def find_chrome():
    candidates = [os.environ.get("CHROME", ""),
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                  r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
    for c in candidates:
        if c and Path(c).exists():
            return c
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def render_pdf(chrome, html_path, pdf_path):
    with tempfile.TemporaryDirectory() as profile:
        cmd = [chrome, "--headless", "--disable-gpu", "--no-first-run", "--no-pdf-header-footer",
               f"--user-data-dir={profile}", "--virtual-time-budget=20000",
               f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri()]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)


def build_pdf(program, problems):
    chrome = find_chrome()
    if not chrome:
        problems.warnings.append("Google Chrome/Chromium not found: PDF not built (set CHROME=/path/to/chrome).")
        return
    PRINT_DIR.mkdir(exist_ok=True)
    html_path = PRINT_DIR / "booklet.html"
    pdf_path = ASSETS / PDF_FILE
    try:
        import fitz  # PyMuPDF
    except ImportError:
        fitz = None
        problems.notes.append("PyMuPDF not installed: PDF built without page numbers in contents/index (pip install pymupdf).")
    pages = None
    if fitz:
        html_path.write_text(booklet_html(program, markers=True), encoding="utf-8")
        render_pdf(chrome, html_path, pdf_path)
        pages = {}
        with fitz.open(pdf_path) as doc:
            for i, page in enumerate(doc, 1):
                for anchor in re.findall(r"@@([\w-]+)@@", page.get_text()):
                    pages.setdefault(anchor, i)
    html_path.write_text(booklet_html(program, pages=pages), encoding="utf-8")
    render_pdf(chrome, html_path, pdf_path)
    if fitz and pages:
        with fitz.open(pdf_path) as doc:
            toc = [[1, "Program at a Glance", pages.get("glance-0", 3)]]
            for day in program["days"]:
                for it in day["items"]:
                    if "keynote" in it:
                        k = it["keynote"]
                        toc.append([1, f'Keynote: {k["speaker"]} · {day["title"]} {it["time"]}', pages.get(k["id"], 1)])
                    if "block" in it:
                        b = it
                        toc.append([1, f'{b["title"]} · {b["day"]} {b["time"]}', pages.get("block-" + b["block"], 1)])
                        for s in b["sessions"]:
                            toc.append([2, f'{s["code"]} {s["title"]}', pages.get("s-" + s["code"], 1)])
            toc.append([1, "Index of Speakers, Chairs and Discussants", pages.get("index", 1)])
            doc.set_toc(toc)
            doc.set_metadata({**doc.metadata, "title": f'{BOOKLET["title"]} 2027 – {BOOKLET["header_left"]}',
                              "author": "German Political Psychology Network"})
            doc.save(str(pdf_path) + ".tmp", garbage=3, deflate=True)
        os.replace(str(pdf_path) + ".tmp", pdf_path)
        with fitz.open(pdf_path) as doc:
            count = doc.page_count
        print(f"  PDF: {pdf_path.relative_to(SITE)} ({count} pages)")
    else:
        print(f"  PDF: {pdf_path.relative_to(SITE)}")


def main():
    problems = Problems()
    program = load(problems)
    if program is None:
        problems.report()
        sys.exit(1)
    n_sessions = sum(len(b["sessions"]) for b in program["blocks"].values())
    n_talks = sum(len(s["talks"]) for b in program["blocks"].values() for s in b["sessions"])
    print(f"Program: {n_sessions} sessions, {n_talks} talks")
    if problems.errors:
        problems.report()
        sys.exit(1)
    write_website_data(program)
    update_program_page(program, problems)
    print("  Website: assets/program-data.js, assets/full-program.js, program.html")
    if "--no-pdf" not in sys.argv:
        build_pdf(program, problems)
    problems.report()


if __name__ == "__main__":
    main()
