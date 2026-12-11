# Program database

The conference program (website and PDF) is built from the spreadsheet files in this folder.
Open them with ONLYOFFICE or Excel and save as **CSV UTF-8** (comma or semicolon both work).

| File | One row per | Columns |
|---|---|---|
| `schedule.csv` | time slot (blocks, breaks, keynote, …) | day, date, time, title, kind, block, room, link |
| `sessions.csv` | session | session_id, block, room, type, title, chair, discussant, status, notes |
| `talks.csv` | talk | talk_id, session_id, order, speakers, authors, title, abstract, status, notes |
| `rooms.csv` | room | room, code, name |
| `keynote.csv` | keynote | speaker, affiliation, title, abstract, chair, bio, photo, website, status, notes |

After every change, rebuild (from the `conference` folder):

```
python3 scripts/build_program.py
```

This updates `assets/program-data.js` (schedule at the top of program.html), `assets/full-program.js`
(full program with abstracts) and the PDF `assets/24h-polpsy-2027-program.pdf` (via `print/booklet.html`).
It also warns if the same person is needed in two parallel sessions.
The build also adds version tags (`?v=…`) to the program files in `program.html`, so visitors' browsers
load the new files instead of old cached copies.

To look at the site locally, use `python3 scripts/serve.py` (http://localhost:8000/program.html) instead of
`python3 -m http.server`: the plain server lets the browser show outdated pages for hours.

Requirements: Python 3 and Google Chrome (for the PDF); with PyMuPDF (`pip install pymupdf`) the PDF gets
page numbers in the contents and index, and bookmarks. Use `--no-pdf` to update only the website.

## Common changes

- **Speaker cancels:** in `talks.csv`, write `cancelled` in `status`. The talk disappears from the website
  and the PDF; the row stays for your records.
- **Other presenter / name typo:** edit `speakers` (several: separate with `;`).
- **Author list:** edit `authors` (separated by `;`). It is hidden when it only repeats the speaker.
- **Talk order:** edit `order`.
- **New talk:** add a row to `talks.csv` with a new `talk_id` and an existing `session_id`.
- **Move a session:** in `sessions.csv`, change `block` and/or `room` (one session per block and room).
- **Chairs / discussants:** fill in `chair` / `discussant` in `sessions.csv`. Empty chairs show
  "will be assigned soon".
- **Rooms:** `room` in `sessions.csv` is the room number (e.g. `116`). `rooms.csv` gives each room its
  code letter and the name shown in the program: `116,C,Room 116` makes the session in block 2 / room 116
  "2C", shown as "Room 116". A room missing in `rooms.csv` gets the next free letter, with a warning.
- **Room of the welcome, keynote, closing:** `room` column of `schedule.csv` (a room number from
  `rooms.csv`, or free text such as `Atrium`).
- **Link in the schedule overview:** the optional `link` column of `schedule.csv` makes the title in the
  schedule at the top of program.html a link, e.g. `#social-dinner` (the dinner section at the end of the
  page) or a web address. Session blocks and the keynote link to the full program automatically.
- **Times:** the whole slot goes in the one `time` cell, e.g. `09:00–10:15` (en dash) or `09:00 - 10:15`
  (hyphen with spaces). Never `09:00-10:15` without spaces, and no separate start/end cells: ONLYOFFICE
  turns those into dates or saves them a minute early (10:15 → 10:14).

## Keynote (`keynote.csv`)

One row per keynote. It is attached to the row in `schedule.csv` whose `kind` is `Keynote`
(that row sets the time and room).

| Column | What | Example |
|---|---|---|
| `speaker` | name | Sacha Altay |
| `affiliation` | shown under the name | University of Zurich |
| `title` | title of the talk | |
| `abstract` | the abstract; a line break in the cell (Alt+Enter) starts a new paragraph | |
| `chair` | who chairs/introduces the keynote (optional) | |
| `bio` | "About the speaker" text (optional) | |
| `photo` | picture for the PDF, path inside this website (optional) | assets/Sacha_Picture.jpg |
| `website` | speaker's website (optional) | https://sachaaltay.github.io |
| `status` | `cancelled` hides the keynote | |

Without `title` / `abstract`, the program says "Title to be announced" / "The abstract will be published soon."
The keynote gets its own page in the PDF (after Session Block 3, in schedule order), an entry with page
number in "Program at a Glance", the index and the PDF bookmarks; on the website it appears in the full
program with an expandable abstract. In the keynote box at the top of `program.html`, the build writes the talk
title and abstract between the `KEYNOTE TALK START` / `END` markers; the rest of that box (speaker, intro text,
photo) is hand-written HTML.
