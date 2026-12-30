"""NCERT's whole site (tracker/ncert.py), without the network, the AI or a clock of its own.   python -m tests.test_ncert

The pages are cut from NCERT's own, the books' texts are made up. Every request goes to a pretend site that,
like the real one, answers with its home page whenever a file is missing or its guard is up."""
import datetime as dt
import json
import logging
import os
import pathlib
import re
import tempfile
import time
import types

from tracker import judge
from tracker import main as M
from tracker import ncert as N
from tracker import site_sources as S

HERE = pathlib.Path(__file__).resolve().parent / "fixtures"
EN, HI, BOOKS, SYLLABUS, OTHER = (
    (HERE / f"ncert_{x}.html").read_text(encoding="utf-8") for x in ("home_en", "home_hi", "textbooks", "syllabus", "other"))
DELETED = SYLLABUS.replace("<h2>Syllabus</h2>", "<h2>List of Rationalised Content</h2>").replace("pdf/syllabus/", "pdf/Booklet")
NEWS = OTHER.replace("<h2>Other Announcements</h2>", "<h2>News</h2>").replace("pdf/announcement/otherannouncements/", "pdf/news/")
A = "https://ncert.nic.in/"


# ---------------------------------------------------------------- the pretend site, and a clock that is told what it is

class Site:
    def __init__(self):
        self.now = dt.datetime(2026, 12, 30, 9, 0, tzinfo=N.IST)
        self.pages = {"index.php?ln=en": EN, "index.php?ln=hi": HI, "textbook.php?ln=en": BOOKS, "syllabus.php?ln=en": SYLLABUS,
                      "rationalised-content.php?ln=en": DELETED, "other-announcements.php?ln=en": OTHER, "ncert-news.php?ln=en": NEWS}
        self.files, self.guard, self.silent, self.mute_files, self.asked, self.slept = {}, False, False, False, [], []

    def web(self, url, method="GET", seconds=40):
        name = url[len(A):]
        self.asked.append((method, name))
        if self.silent or (self.mute_files and name.split("textbook/pdf/")[-1] in self.files):
            raise OSError("no answer")
        if name in self.pages and not self.guard:
            return types.SimpleNamespace(status=200, headers={"content-type": "text/html; charset=UTF-8"}, content=self.pages[name].encode())
        spot = self.files.get(name.split("textbook/pdf/")[-1])
        if spot and not self.guard:
            date, text = spot
            body = b"%PDF-" + text.encode()
            return types.SimpleNamespace(status=200, content=body if method == "GET" else b"",
                                         headers={"content-type": "application/pdf", "last-modified": f"{date:%a, %d %b %Y} 08:00:00 GMT", "content-length": str(len(body))})
        return types.SimpleNamespace(status=200, headers={"content-type": "text/html; charset=UTF-8"}, content=EN.encode() if method == "GET" else b"")

    def sleep(self, seconds):
        self.slept.append(seconds)

    def wait(self, **much):
        self.now += dt.timedelta(**much)

    def read(self, arrives=True):                  # part A, once, and its hand-off
        self.asked, self.slept = [], []
        rows = N.ncert()
        if arrives:
            N.handed_over()
        return rows

    def step(self, times=1, minutes=15):           # part B, so many runs
        for _ in range(times):
            self.asked, self.slept = [], []
            assert N.check_files() == 0
            assert len(self.asked) <= N.MOST_ASKS, len(self.asked)
            assert sum(m == "GET" for m, _ in self.asked) <= N.NEW_BOOK_CHAPTERS
            self.wait(minutes=minutes)


quiet = [True]
real_print = print
def say(*words, **kw):                             # what the reader prints is for its log
    if not quiet[0]:
        real_print(*words, **kw)
N.print = say
READ_PDF, WEB = N._pdf_pages, N._web
N._pdf_pages = lambda content: content[5:].decode().split("\f")
N.FEWEST_BOOKS = 20
there = [None]                                     # what the website says it has, when GitHub asks (None: no answer)
N.website.known = lambda ids, sources: there[0] and {"known": there[0] & set(ids), "started": set()}
M.load_state = lambda: {}
os.environ["WATCH_HOME"] = "1"
logging.disable(logging.ERROR)                     # pypdf's own words on the broken files below


def fresh():
    site = Site()
    N._web, N._sleep, N._now, N.DRY_RUN = site.web, site.sleep, (lambda: site.now), False
    N.FOLDER = pathlib.Path(tempfile.mkdtemp()) / "ncert"
    N.relay.ACTIVE = False
    return site


titles = lambda rows, start="": [r["title"] for r in rows if r["title"].startswith(start)]
happened = lambda rows: [r for r in rows if r["key"].split(":")[0] in ("changed", "files")]
state = lambda: json.loads((N.FOLDER / "state.json").read_text())

# ---------------------------------------------------------------- the pages, as rows

site = fresh()
rows = site.read()
by = {r["key"]: r for r in rows}
assert len(by) == len(rows) and {r["sub"] for r in rows} == set(N.LISTS) and all(r.get("settle") for r in rows)
assert len(site.asked) == 7 and site.slept == [N.PAUSE] * 6 and rows.warning == ""
doc = by[A + "pdf/notice/DF_Advt_2026.pdf"]
assert doc["title"] == "NCERT Doctoral Fellowship 2026: Advertisement" and doc["sub"] == "Notices and circulars" and "25/12/2026" in doc["detail"]
assert not any(k.endswith(("NDF_Advt_ENG_2026.pdf", "NDF_Advt_HI_2026.pdf")) or "form.ncert" in k for k in by)      # a language, the way in
assert by[A + "pdf/NCFSE2023_May2026.pdf"]["title"] == "National Curriculum Framework for School Education 2023 (NCFSE-2023)"
assert by[A + "dee/pdf/Combined_Pre_school_curriculumEng.pdf"]["title"] == "Preschool Curriculum" and A + "dee/pdf/Combined_Pre_school_curriculumHindi.pdf" not in by
assert by[A + "pdf/announcement/notices/65th_Foundation_Day_Press_Release.pdf"]["title"] == "Press Release on NCERT's 65th Foundation Day"
assert by[A + "cncl/resources/primers/hindi_cncl/bhag_3/ullas_bhag_3_complete.pdf"]["title"] == "ULLAS: Part 3"
assert by[A + "archive-academic.php"]["title"] == "Vacancies: Archive" and by[A + "tenders-archive.php"]["sub"] == "Tenders"
principal = [r for r in rows if "178/2026" in r["title"]]
assert len(principal) == 3 and principal[-1]["title"].endswith("Bhubaneswar and Shillong: Result") and {r["sub"] for r in principal} == {"Vacancies"}
# what stands only in the strip across the top, with its unclosed links, and only on the Hindi page
assert by[A + "pdf/announcement/notices/Conference_School_Libraries_2026.pdf"]["sub"] == "Notices and circulars"
assert by[A + "pdf/announcement/vacancies/academicvacancy/Corrigendum_177_2026.pdf"]["title"].endswith("Direct Recruitment, NCERT: Corrigendum")
assert by[A + "pdf/announcement/notices/NCERT_Press_Release_mphrd.pdf"]["title"].startswith("Press Release regarding Modules on 'Partition")
assert A + "syllabus_nep.php" in by and by[A + "textbook-ai-ct.php"]["title"] == "An Introductory Module on AI & CT"       # one page in two languages
# the ids "site: more:" gave these links until Dec 30
S._get = lambda url, **_: types.SimpleNamespace(content=EN.encode())
before = {r["key"] for r in S._page_rows({"source": "NCERT", "url": A, "match": "pdf/announcement/", "exclude": "seminar|conference"})}
assert len(before) > 5 and before - set(by) <= {A + "pdf/announcement/vacancies/academicvacancy/R-I_Advt-177_2026_EN.pdf"}, before - set(by)

# the strip's own name is no entry, and an entry's list does not hang on the next one's link
first = '<p>Latest Update</p> <a href="pdf/announcement/notices/First.pdf"><i class="far fa-hand-point-right"></i>NCERT withdraws a book from schools</a> || <i class="far fa-hand-point-right"></i> A module on computing <a href="pdf/module.pdf">PDF</a> || <a href="pdf/announcement/vacancies/Test.pdf"><i class="far fa-hand-point-right"></i> Typing test</a> || '
with_first = EN.replace('<marquee><ul class="list-inline">', '<marquee><ul class="list-inline">' + first)
strip = {r["title"]: r["sub"] for name, entries in N._boxes(with_first)[1].items() for e in entries for r in N._entry_rows(e, name, set())}
assert strip["NCERT withdraws a book from schools"] == "Notices and circulars" and strip["A module on computing"] == "Notices and circulars" and strip["Typing test"] == "Vacancies"
assert not any(x.startswith("Latest Update") for x in strip)
# the last tender gone is not a missing box; a page with no entries at all is not the home page
empty = N._boxes(re.sub(r"(<h5>TENDERS</h5>.*?<ul class=\"list\">).*?</ul>", r"\1</ul>", EN, flags=re.S))
assert empty[0] == "en" and empty[1]["Tenders"] == [] and N._boxes(re.sub(r"<li>.*?</li>", "", EN, flags=re.S)) == ("", {})

# the list of books: hidden ones left out, a language read from the title or the code
books = {k[5:]: r for k, r in by.items() if k.startswith("book:")}
assert books["jess1"]["title"] == 'NCERT textbook online: Class 10 Social Science, "Contemporary India" (English)' and books["jess1"]["url"] == A + "textbook.php?jess1=0-7"
assert books["hores1"]["title"].endswith('"Exploring Society India and Beyond Part-I" (Odia)') and books["jhss2"]["title"].endswith("(Hindi)") and books["luth1"]["title"].endswith("(Urdu)")
assert books["khsk1"]["title"] == 'NCERT textbook online: Class 11 Sanskrit, "Bhaswati"' and books["mehc1"]["title"].startswith("NCERT textbook online: Classes 11 and 12 Heritage")
assert not {"hess4", "hess2", "hhss1", "huss1"} & set(books) and len(books) == 39, len(books)
listed = N._books(BOOKS)
assert {"hess4", "hess2", "hhss1", "huss1"} <= set(N._hidden(BOOKS, listed)) and not set(N._hidden(BOOKS, listed)) & set(listed)
assert sorted(c for c, b in listed.items() if N._compared(c, b)) == ["hees1", "hees2", "jess1", "jess2", "jess3", "jess4", "lehs1", "lehs2", "lehs3"]
# a cover's title, "B.Ed" under its heading, the script's own words taken off
assert by[A + "pdf/syllabus/Syllabus_BEd.pdf"]["title"] == "Syllabus for Pupil Teachers: B.Ed" and by[A + "pdf/syllabus/vol1_el.zip"]["title"] == "Syllabus at Elementary Level"
assert by[A + "pdf/announcement/otherannouncements/students/2019-KGSP.pdf"]["sub"] == "Other announcements" and A + "tender.php" not in by

# ---------------------------------------------------------------- how often, with a memory and without one

site.wait(minutes=15)
again = site.read()
assert [n for _, n in site.asked] == ["index.php?ln=en", "index.php?ln=hi"] and not any(r.get("settle") for r in again)
assert {r["key"] for r in again} == {r["key"] for r in rows if r["sub"] in N.LISTS[:4]} and happened(again) == []
site.wait(minutes=45)
site.read()
assert len(site.asked) == 3 and site.asked[-1][1] == "textbook.php?ln=en"
site.wait(minutes=120)
assert len(site.read()) == len(rows) and len(site.asked) == 7
N.relay.ACTIVE = True                              # GitHub, standing in for the Mac: the clock decides, the rows are the same
os.environ.pop("WATCH_HOME")
seen_there = {}
for minute in range(0, 180, 15):
    site.now = dt.datetime(2026, 12, 31, 9, 2, tzinfo=N.IST) + dt.timedelta(minutes=minute)
    got = site.read()
    assert len(site.asked) <= 6
    seen_there.update({r["key"]: r for r in got})
strip_settle = lambda r: {k: v for k, v in r.items() if k not in ("settle", "news")}
assert {k: strip_settle(r) for k, r in by.items()} == seen_there and not any(r.get("settle") for r in seen_there.values())
os.environ["WATCH_HOME"] = "1"
N.relay.ACTIVE = False

# GitHub reads a page before the website has it (the Mac was shut out, then off): quiet. Once it has it: news
N.relay.ACTIVE = True
os.environ.pop("WATCH_HOME")
site.now = dt.datetime(2026, 12, 31, 9, 5, tzinfo=N.IST)
there[0] = {f"site:NCERT|{r['key']}" for r in rows if r["sub"] in N.LISTS[:4]}
got = site.read()
assert {bool(r["settle"]) for r in got if r["sub"] == "Textbooks"} == {True} and {bool(r["settle"]) for r in got if r["sub"] != "Textbooks"} == {False}
there[0] = {f"site:NCERT|{r['key']}" for r in rows if r["key"] != "book:jess1"}
assert not any(r["settle"] for r in site.read())
there[0], os.environ["WATCH_HOME"], N.relay.ACTIVE = None, "1", False
# the Mac's first hand-off lost on the way: the same old list goes quietly again, until it has arrived
site = fresh()
assert all(r["settle"] for r in site.read(arrives=False))
site.wait(hours=30)
got = site.read()
assert all(r["settle"] for r in got) and got.warning == "its first lists have not reached the website since Dec 30"
site.wait(hours=4)
got = site.read()
assert not any(r["settle"] for r in got) and got.warning == ""

# the one place that asks: through the relay when GitHub stands in, otherwise straight, and in both a page is a page
class Answer:
    status_code, headers, content = 200, {"Content-Type": "application/pdf", "Last-Modified": "Wed, 04 Nov 2026 08:00:00 GMT"}, b"%PDF-1"
    __enter__, __exit__, iter_content = (lambda s: s), (lambda s, *_: None), (lambda s, size: iter((b"%PDF", b"-1")))
N.requests.request, N.relay.response = (lambda *a, **k: Answer()), (lambda url: Answer() if url == A + "index.php?ln=hi" else None)
assert WEB(A + "x.pdf").content == b"%PDF-1" and WEB(A + "x.pdf", "HEAD").content == b"" and WEB(A + "x.pdf", "HEAD").headers["last-modified"].startswith("Wed, 04 Nov")
N.relay.ACTIVE = True
assert WEB(A + "index.php?ln=hi").content == b"%PDF-1"
N.relay.ACTIVE = False
# an answer that never ends, or never stops growing, is left behind
class Slow(Answer):
    iter_content = lambda s, size: (time.sleep(0.05) or b"x" for _ in range(200))
N.requests.request = lambda *a, **k: time.sleep(9)
for seconds, limit, answer_ in ((-4.8, 10 ** 8, None), (0.2, 10 ** 8, Slow()), (5, 20, Slow())):
    N.MOST_BYTES = limit
    if answer_:
        N.requests.request = lambda *a, **k: answer_
    begun_at = time.monotonic()
    try:
        WEB(A + "x.pdf", seconds=seconds)
        raise SystemExit("an endless answer was waited for")
    except (OSError, RuntimeError):
        assert time.monotonic() - begun_at < 3

# ---------------------------------------------------------------- the guard, and a page that stays wrong

site = fresh()
site.read()
site.guard = True                                  # every address gives the home page; here even the home page's own is that page
site.wait(minutes=200)
got = site.read()
assert len(site.asked) == 4 and happened(got) == [] and {r["sub"] for r in got} == set(N.LISTS[:4])        # two such answers, and no more this run
site.guard = False
site.pages["syllabus.php?ln=en"] = "<html><body>Service unavailable</body></html>"
site.wait(hours=4)
assert site.read().warning == "" and titles(site.read(), "Syllabus for Pupil") == []
for _ in range(9):
    site.wait(hours=3)
    got = site.read()
assert got.warning == "its syllabus page not read since Dec 30" and len(got) > 40, got.warning
site.pages["syllabus.php?ln=en"] = SYLLABUS
site.wait(hours=3)
assert site.read().warning == ""
site.pages["index.php?ln=en"] = site.pages["index.php?ln=hi"] = "<html><body>Under maintenance</body></html>"
try:
    site.read()
    raise SystemExit("a page without its boxes passed for a good reading")
except RuntimeError:
    pass

# ---------------------------------------------------------------- what changed on the pages: the Mac only, and only when it is so twice

site = fresh()
site.read()
was = "Tentative Change list of Type-I to Type-V quarters from 01.04.2025 to 15.09.2025"
site.pages["index.php?ln=en"] = EN.replace("Public Apology - NCERT Press Release", "PUBLIC  APOLOGY: NCERT press-release")       # spacing, case, commas
site.wait(minutes=15), site.read(), site.wait(minutes=15)
assert happened(site.read()) == []
site.pages["index.php?ln=en"] = EN.replace("(Last date is 25/12/2026)", "(Last date is 15/01/2027)")
site.wait(minutes=15)
assert happened(site.read()) == []
site.wait(minutes=15)
[row] = happened(site.read())
assert row["title"].startswith("NCERT changed an entry: NCERT Doctoral Fellowship 2026") and "15/01/2027" in row["title"]
assert row["detail"].startswith('It said: "NCERT Doctoral Fellowship 2026') and "25/12/2026" in row["detail"] and row["sub"] == "Notices and circulars"
assert row["date"] == dt.date(2026, 12, 30) and not row.get("settle")
site.wait(minutes=15)
assert happened(site.read()) == [row]              # offered again, the same row
site.pages["index.php?ln=en"] = EN.replace("(Last date is 25/12/2026)", "(Last date is 15/01/2027)").replace(was, was + " revised")
site.wait(minutes=15), site.read()
site.pages["index.php?ln=en"] = EN.replace("(Last date is 25/12/2026)", "(Last date is 15/01/2027)")      # gone again by the next reading
site.wait(minutes=15), site.read(), site.wait(minutes=15)
assert happened(site.read()) == [row]
site.wait(days=8)
assert happened(site.read()) == []                 # and let go after a week

# words and a small link in one edit ("Apply Online", "PDF" make no row): still told. A new document is its own row, a language no news
site = fresh()
post = "Recruitment to 90 posts at NCERT <a href='pdf/announcement/vacancies/advt179.pdf'>Advertisement</a>"
page = lambda more: EN.replace('<ul class="list">', f'<ul class="list"><li>{post}{more}</li>', 1)
site.pages["index.php?ln=en"] = page("")
site.read()
told_then = []
for more in (" (<a href='pdf/a.pdf'>English</a> || <a href='pdf/b.pdf'>Hindi</a>)", " || <a href='https://apply.example/179'>Apply Online</a> || On hold until further orders",
             " || <a href='pdf/announcement/res.pdf'>Result</a>"):
    site.pages["index.php?ln=en"] = page(more)
    for _ in range(3):
        site.wait(minutes=15)
        got = site.read()
    told_then.append((titles(happened(got)), titles(got, "Recruitment to 90 posts at NCERT: Result")))
assert told_then[0] == ([], []) and told_then[1] == (["NCERT changed an entry: Recruitment to 90 posts at NCERT Advertisement || Apply Online || On hold until further orders"], [])
assert told_then[2] == (told_then[1][0], ["Recruitment to 90 posts at NCERT: Result"])
# the same notice in the strip and later in its box, in other words: nothing has changed
site = fresh()
box = '<li><a href="pdf/announcement/notices/First.pdf">Press Release from NCERT: an important update on a book</a></li>'
site.pages["index.php?ln=en"] = with_first
site.read(), site.wait(minutes=15), site.read()
site.pages["index.php?ln=en"] = re.sub(r'(<h5>Notice.*?<ul class="list">)', lambda m: m.group(1) + box, with_first, count=1, flags=re.S)
for _ in range(3):
    site.wait(minutes=15)
    assert happened(site.read()) == []
# half a page is no reading, and the Hindi page tells nothing twice while the English one is away
site.pages["index.php?ln=en"] = site.pages["index.php?ln=en"][:len(EN) // 2]
site.wait(minutes=15)
had = {r["key"] for r in rows}
assert {r["key"] for r in site.read()} <= had and happened(site.read()) == []
site.pages["index.php?ln=hi"] = HI.replace("25/12/2026", "15/01/2027")
for _ in range(3):
    site.wait(minutes=15)
    assert happened(site.read()) == []

# a book off the list; the same day, two readings half an hour apart
gone = re.sub(r"\n[^\n]*options\[4\][^\n]*hees2[^\n]*|\n[^\n]*options\[4\]\.text=\"Exploring Society[^\n]*", "", BOOKS)
assert len(N._books(gone)) == 38
site.pages["textbook.php?ln=en"] = gone
site.wait(hours=2)
assert happened(site.read()) == []
site.wait(minutes=15)
site.read()
assert ("GET", "textbook.php?ln=en") not in site.asked
site.wait(minutes=20)
[row] = happened(site.read())
assert row["title"] == 'NCERT took a textbook off its page: Class 8 Social Science, "Exploring Society India and Beyond Part-II" (English)' and row["sub"] == "Textbooks"
# a new book under an old code: the website has the code's row, so it has a row of its own; a title put a little differently is no new book
other = lambda page, code, title: re.sub(rf'text="[^"]*"(;\s*document\.test\.tbook\.options\[\d+\]\.value="textbook\.php\?{code}=)', rf'text="{title}"\1', page)
site.pages["textbook.php?ln=en"] = other(other(gone, "jess1", "Contemporary India-II"), "jhss1", "Bharat Ki Khoj (Hindi)")
site.wait(hours=2)
[new_title] = [r for r in site.read() if r["key"].startswith("book:jhss1:")]
assert new_title["title"] == 'NCERT textbook online: Class 10 Social Science, "Bharat Ki Khoj" (Hindi)' and new_title["detail"].startswith('It stands where "Samkalin Bharat" stood.') and new_title["news"]
assert not [r for r in site.read() if r["key"].startswith("book:jess1:")]
# many off at once: one row; the page cut short: none
drop_all = lambda page, codes: re.sub(r"textbook\.php\?(\w+)=", lambda m: "gone.php?x=" if m.group(1) in codes else m.group(0), page)
many_off = sorted(set(listed) - {"hees2"})[:3]
N.MANY, keep_many = 2, N.MANY
site.pages["textbook.php?ln=en"] = drop_all(gone, set(many_off))
for _ in range(3):
    site.wait(minutes=65)
    got = site.read()
assert [t for t in titles(happened(got)) if "3 textbooks" in t] and len(happened(got)) == 2, titles(happened(got))
N.MANY = keep_many
site.pages["textbook.php?ln=en"] = gone[:-60]
for _ in range(3):
    site.wait(minutes=65)
    assert len(happened(site.read())) == 2
# half the list is not a day's work
site.pages["textbook.php?ln=en"] = BOOKS[:BOOKS.index("Themes in Indian History-III")] + BOOKS[BOOKS.index("Exploring Society"):]
few = len(N._books(site.pages["textbook.php?ln=en"]))
assert few < 0.9 * 35
for _ in range(3):
    site.wait(hours=2)
    assert len(happened(site.read())) == 2
site.pages["textbook.php?ln=en"] = drop_all(gone, set(many_off))
site.wait(hours=2)
assert len(happened(site.read())) == 2

# the syllabus page's own sentences; bold type is none of them
site = fresh()
site.read()
site.pages["syllabus.php?ln=en"] = SYLLABUS.replace("2008-09: Classes V", "2008-09: <strong>Classes</strong> V")
for minutes in (185, 35):
    site.wait(minutes=minutes)
    assert happened(site.read()) == []
site.pages["syllabus.php?ln=en"] = SYLLABUS.replace("Phase three, 2008-09: Classes V and VIII", "Phase three, 2027-28: Classes V and VIII")
site.wait(hours=3)
assert happened(site.read()) == []
site.wait(minutes=30)
[row] = happened(site.read())
assert row["title"] == "NCERT changed what its syllabus page says: Phase three, 2027-28: Classes V and VIII" and row["sub"] == "Syllabus and deleted content"
assert row["detail"] == 'Now says:\n"Phase three, 2027-28: Classes V and VIII"\nNo longer says:\n"Phase three, 2008-09: Classes V and VIII"'

# a dry run leaves no trace; a damaged memory is put aside and nothing is told
kept = (N.FOLDER / "reader.json").read_text()
N.DRY_RUN = True
site.wait(hours=1), site.read()
assert (N.FOLDER / "reader.json").read_text() == kept
N.DRY_RUN = False
(N.FOLDER / "reader.json").write_text(kept[:200])
got = site.read()
assert happened(got) == [] and all(r["settle"] for r in got) and len(list(N.FOLDER.glob("reader.damaged-*"))) == 1
real_print("  the pages: ok")

# ---------------------------------------------------------------- a chapter's text: what counts as a change

WORDS = """The monsoon council met beside the old river gate every spring . Traders from the coast carried salt and copper inland .
A tax on grain was collected twice a year by the village headmen . Weavers sold cloth at the fair near the northern fort .
The assembly refused to raise the levy on salt that winter . Farmers dug new tanks after three years of drought .
Letters from the garrison describe a shortage of horses and fodder . The queen's envoy returned with a promise of peace .
Historians disagree about the size of the army at the ford . Coins found at the site carry the mark of two rulers .
A flood destroyed the lower town within a single generation . The new law gave tenants the right to appeal to a judge .
Schools for girls opened in four districts during the decade . The railway reached the hills only after the second survey .
Newspapers of the time printed long debates on the salt tax . Miners struck work twice before the inquiry was announced .
The court held that the order could not stand without a hearing . Many families moved to the port in search of steady wages .""".replace(" .", ".").replace("\n", " ")
SAID = re.findall(r"[^.]+\.", WORDS)


def chapter(name, number, extra=(), without=(), width=40, per_page=6):
    """A chapter as pypdf gives it: wrapped lines, a running head, page numbers, the reprint line."""
    said = [s.strip() for s in SAID if s.strip() not in without]
    for at, text in extra:
        said.insert(at, text)
    said = said[number:] + said[:number]
    lines, line = [], ""
    for word in " ".join(said).split():
        if len(line) + len(word) > width:
            lines.append(line)
            line = ""
        line += word + " "
    lines.append(line)
    pages, n = [], 1
    for start in range(0, len(lines), per_page):
        head = [f"Chapter {number}", name] if n == 1 else [f"{number} - {name}" if n % 2 else "Our Past and Present", str(n)]
        pages.append("\n".join(head + [x for x in lines[start:start + per_page]] + ["Reprint 2026-27"]))
        n += 1
    return "\f".join(pages)


base = chapter("The Salt Road", 4).split("\f")
assert N._changes(base, chapter("The Salt Road", 4, width=47, per_page=6).split("\f")) == ([], [])       # wrapped and paged another way
assert N._changes(base, [p.replace("garrison", "garri-\nson").replace("Reprint 2026-27", "Reprint 2027-28").replace("tax on", "tax, on") for p in base]) == ([], [])
# a page number is taken off; a year that ends a sentence at the foot of a page is not one
assert [s for s, _ in N._sentences(["The mill was closed by an order of \n1892.\n", "12\nIt opened again a year later in the town."])] == \
    ["The mill was closed by an order of 1892.", "It opened again a year later in the town."]
now = "The Naxal movement was brought to an end in the last of these districts."
old_line = "The assembly refused to raise the levy on salt that winter."
edited = chapter("The Salt Road", 4, extra=[(3, now), (9, "Operation Sindoor is described here for the first time.")], without=[old_line], width=51, per_page=7).split("\f")
added, gone_now = N._changes(base, edited)
assert sorted(s for s, _ in added) == sorted([now, "Operation Sindoor is described here for the first time."]) and [s for s, _ in gone_now] == [old_line], (added, gone_now)
# one line more on a page pushes the next over its end, past the caption at its foot, and past what follows: only the line put in is new
tale = "The council heard the case of the prince who had died / without a natural male heir in the winter of that year. / It ordered the state to be joined to the province / at once and without a hearing of any kind."
cap = "Fig. 4.7. / Troops at the ford before the battle, a painting by an artist of the time."
said = lambda *parts: ["\n".join(x.strip() + " " for x in p.split("/")) for p in parts]
a1, a2, a3, a4 = [x.strip() for x in tale.split("/")]
p1, p2 = said(f"Some words about the garrison and its winter stores of grain. / {a1} / {cap}", f"{a2} / {a3} / {a4}"), said(f"Some words about the garrison and its winter stores of grain. / {a1} / {a2} / {cap}", f"{a3} / {a4}")
assert N._changes(p1, p2) == ([], []) and N._changes(p2, p1) == ([], [])
assert N._changes(p1, [p2[0].replace("Some words", "The Emergency is described here. \nSome words"), p2[1]]) == ([("The Emergency is described here.", 1)], [])
# one small word is a change, and both wordings are shown; so are two that changed places
for before_it in (p1, p2):
    new_words, old_words = N._changes(before_it, [p2[0], p2[1].replace("to be joined", "not to be joined")])
    assert [x for x, _ in new_words] == [f"{a3} {a4}".replace("to be joined", "not to be joined")] and [x for x, _ in old_words] == [f"{a3} {a4}"], (new_words, old_words)
one = "The records say that the Hindu rulers of that time destroyed many old Muslim shrines in the northern plains."
assert [len(x) for x in N._changes(p1 + [one], p1 + [one.replace("Hindu", "@").replace("Muslim", "Hindu").replace("@", "Muslim")])] == [1, 1]
assert N._chapter_name(base, 4, "Our Past and Present") == "The Salt Road" and N._chapter_name(["Some words\nof a page"] * 6, 4) == ""
assert N._now_says(["a b c"] * 3000, ["x y z"] * 10).count("\n") > 200 and len(N._now_says(["a b c"] * 3000, ["d e f"] * 3000)) < 5500
# an AI that makes things up is not repeated
said = ["Operation Sindoor began in May 2025.", "Rainfall is measured in millimetres."]
picks = N._picks([{"n": 1, "score": 9, "topic": "operation  sindoor"}, {"n": 2, "score": 8, "topic": "a secret war"}, {"n": 7, "score": 9}, {"n": 1, "score": 3}, "x", {"n": "two"}, {"n": 1e999}], said)
assert picks == [{"n": 1, "score": 9.0, "topic": "Operation Sindoor"}, {"n": 2, "score": 8.0, "topic": ""}]


def another(about, name, number, n=16):            # a chapter with not one sentence of the others
    said = "coins forts roads tanks fairs taxes laws ports mills farms schools courts towns wells maps songs".split()[:n]
    lines = [f"Section {i} of {about} follows the {w} kept by the old kingdom. " for i, w in enumerate(said, 1)]
    return "\f".join("\n".join([f"{number} - {name}" if i else f"Chapter {number}\n{name}", *lines[i:i + 4], "Reprint 2026-27"]) for i in range(0, n, 4))


def small_pdf(lines, font=b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>", more=()):      # a real one, for the reading itself
    text = "BT /F1 12 Tf 50 750 Td 16 TL " + " ".join(f"({x}) Tj T*" for x in lines) + " ET"
    parts = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
             "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
             f"<</Length {len(text)}>>stream\n{text}\nendstream", font.decode(), *more]
    out, at = b"%PDF-1.4\n", []
    for n, part in enumerate(parts, 1):
        at.append(len(out))
        out += f"{n} 0 obj{part}endobj\n".encode()
    table = len(out)
    return out + (f"xref\n0 {len(at) + 1}\n0000000000 65535 f \n" + "".join(f"{x:010d} 00000 n \n" for x in at)
                  + f"trailer<</Size {len(at) + 1}/Root 1 0 R>>\nstartxref\n{table}\n%%EOF").encode()


assert READ_PDF(small_pdf(["The river gate", "was closed that spring."]))[0].split("\n")[:2] == ["The river gate", "was closed that spring."]
# a font that gives half a character for "A": it is left out, for no file can hold it
cmap = "begincmap 1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfchar <41> <D835> endbfchar 2 beginbfrange <20> <40> <0020> <42> <7A> <0042> endbfrange endcmap"
half = READ_PDF(small_pdf(["The value of A is found."], b"<</Type/Font/Subtype/TrueType/BaseFont/Bad/ToUnicode 6 0 R>>", [f"<</Length {len(cmap)}>>stream\n{cmap}\nendstream"]))[0]
assert half.encode() and half.split() == "The value of is found.".split(), ascii(half)
assert READ_PDF(EN.encode()) == [] and READ_PDF(b"%PDF-1.4 broken") == []
real_print("  the texts: ok")

# ---------------------------------------------------------------- the slow round

asked_ai, answer = [], [lambda prompt: []]
def ask_json(prompt, dead):
    asked_ai.append(prompt)
    got = answer[0](prompt)
    if got is None:
        raise RuntimeError("no model answered")
    return got, set()
judge.ask_json = ask_json
DAY = dt.date(2026, 11, 4)
FEW = {"jess1", "jess2", "hees1", "jhss1", "jhss2", "juss1", "hores1", "hgjes1", "khsk1", "khsk2", "mehc1"}


def only(codes, page=BOOKS):
    """The textbook page with these books alone."""
    lines = page.split("\n")
    drop = {n for i, x in enumerate(lines) for m in [re.search(r"textbook\.php\?(\w+)=", x)] if m and m.group(1) not in codes for n in (i, i - 1)}
    return "\n".join(x for i, x in enumerate(lines) if i not in drop)


road = lambda code: f"The Salt Road of {code[:-1].capitalize()} {('One', 'Two', 'Three', 'Four')[int(code[-1]) - 1]}"


def shelf(site, codes, n=3):
    N.FEWEST_BOOKS = 2
    site.pages["textbook.php?ln=en"] = re.sub(r"=0-\d+\"", f'=0-{n}"', only(codes))
    for code in codes:
        for part in ["ps"] + [f"{i:02d}" for i in range(1, n + 1)]:
            site.files[f"{code}{part}.pdf"] = (DAY, chapter(road(code), int(part) if part != "ps" else 0))
        if code not in ("khsk1", "khsk2"):         # one in five has no whole-book file
            site.files[f"{code}dd.zip"] = (DAY, "x" * 900)


def begun(codes=FEW, n=3):
    """A site whose first round is over."""
    site = fresh()
    shelf(site, codes, n)
    site.read()
    site.step(30)
    return site


def told(site):
    site.read()
    return happened(site.read())


site = fresh()
shelf(site, FEW)
site.step()                                        # before the list has been read
assert site.asked == []
site.read()
site.step()
assert 1 < len(site.asked) <= 20 and all(x >= 2.4 for x in site.slept) and len(site.slept) == len(site.asked) - 1, site.slept
assert sum(m == "GET" for m, _ in site.asked) == N.MOST_CHAPTERS
site.step(14)
s = state()
assert all(s["books"][c]["files"][p].get("read") for c in ("jess1", "jess2", "hees1") for p in ("ps", "01", "02", "03")) and s["books"]["khsk1"]["files"]["dd"]["none"]
assert all(any(f.get("d") for f in s["books"][c]["files"].values()) for c in FEW) and told(site) == [] and asked_ai == [] and not s.get("jobs")
assert (N.FOLDER / "text" / "jess1" / "02.txt").read_text() == chapter("The Salt Road of Jess One", 2) and s["books"]["jess1"]["files"]["02"]["name"] == "The Salt Road of Jess One"

# a new date with the same size is not news; a Hindi book's new file is, once, with the chapters that are new
site = begun()
site.files["jhss2dd.zip"] = (dt.date(2026, 12, 21), "y" * 900)
site.step(12)
assert told(site) == []
site.files["jhss1dd.zip"], site.files["jhss102.pdf"] = (dt.date(2026, 12, 21), "z" * 950), (dt.date(2026, 12, 21), "other words")
site.step(12)
[row] = told(site)
assert row["title"] == 'NCERT replaced the file of its Class 10 textbook "Samkalin Bharat" (Hindi)' and row["sub"] == "Textbooks"
assert row["detail"].startswith("Chapter 2 has a new date. ") and row["detail"].endswith("cannot be told from here.") and row["url"] == A + "textbook.php?jhss1=0-3"
site.step(6)
assert told(site) == [row] and asked_ai == []

# many at once: one row, and one more when it is over
site = begun(set(listed) - {"lehs3"}, 2)
site.step(40)
for code in sorted(set(listed) - {"lehs3"}):
    if not N._compared(code, listed[code]):
        site.files[f"{code}dd.zip"] = (dt.date(2026, 12, 21), "w" * 1000)
site.step(30)
rows = told(site)
assert len([r for r in rows if r["title"].startswith("NCERT is replacing many textbook files: 11 so far")]) == 1 and len(rows) <= 1 + N.MANY, titles(rows)
site.step(100)
[row] = [r for r in told(site) if r["title"].startswith("NCERT replaced the files of ")]
assert re.fullmatch(r"NCERT replaced the files of 28 textbooks (on|between) .*", row["title"]) and "Samkalin Bharat" in row["detail"] and len(row["detail"]) < 5500, row["title"]

# many books away at once (NCERT moves its files): one row, and one when they are back
site = begun(set(listed) - {"lehs3"}, 2)
site.step(40)
gone_too = [c for c in sorted(listed) if not N._compared(c, listed[c])][::2]
away = {f: site.files.pop(f) for f in list(site.files) if f[:-6] in gone_too}
site.step(100)
[row] = told(site)
assert re.fullmatch(r"Many textbooks no longer open on NCERT's website: \d\d so far", row["title"]), row["title"]
site.files.update(away)
site.step(120)
rows = told(site)
assert len(rows) == 2 and rows[1]["title"].endswith("open again"), titles(rows)

# the guard: a good file comes back as a page too, so it rests, and part A with it; nothing is missing
site = begun()
site.guard = True
site.step()
assert len(site.asked) == 2 and "rest_until" in state() and told(site) == []
site.guard = False
site.step(5)
assert site.asked == []
site.wait(minutes=60), site.read()
assert len(site.asked) == 2                        # the home page only
site.wait(hours=5)
site.step()
assert len(site.asked) > 2 and "rest_until" not in state()
site.silent = True                                 # and when nothing answers at all, it stops after three
site.step()
assert len(site.asked) == 3 and "rest_until" not in state()
# the guard up on the very first day, with no good file known yet
site = fresh()
shelf(site, FEW)
site.read()
site.guard = True
site.step()
assert "rest_until" in state() and len(site.asked) <= 6 and not any(f.get("none") for b in state()["books"].values() for f in b.get("files", {}).values())

# files taken down: told after two looks twelve hours apart, once a book
site = begun()
for name in [x for x in site.files if x.startswith("jess2")]:
    site.files.pop(name)
site.step(20)
assert told(site) == []
site.step(60)
[row] = told(site)
assert row["title"] == 'NCERT took down the files of a textbook: Class 10 Social Science, "Understanding Economic Development" (English)'
site.step(30)
assert told(site) == [row]
site = begun()                                     # a page in its place while the known good file gives no answer: nobody can say
for name in [x for x in site.files if x.startswith("jess2")]:
    site.files.pop(name)
site.mute_files = True
site.step(60)
assert told(site) == [] and not any(f.get("miss") for b in state()["books"].values() for f in b["files"].values())
site = begun()
site.files.pop("jhss1dd.zip")                      # the whole-book file alone: its chapters are still there
kept_file = site.files.pop("hees103.pdf")
site.step(80)
[row] = told(site)
assert row["title"] == 'NCERT took down a chapter of its Class 8 Social Science book "Exploring Society India and Beyond Part-I": Chapter 3, The Salt Road of Hees One', row["title"]
site = begun()
site.files.pop("hees103.pdf")                      # away for a few hours only
site.step(10)
site.files["hees103.pdf"] = kept_file
site.step(80)
assert told(site) == []

# a changed chapter of a compared book, the most telling first, in the book's own words
site = begun()
asked_ai.clear()
site.files["hees102.pdf"] = (dt.date(2026, 12, 28), chapter("The Salt Road of Hees One", 2, extra=[(3, now), (7, "Pottery kilns were found on the eastern bank too.")], without=[old_line], width=50))
answer[0] = lambda prompt: [{"n": int(re.search(r"\[(\d+)\] NOW: The Naxal", prompt).group(1)), "score": 9, "topic": "Naxal movement"}]
site.step(20)
[row] = told(site)
assert row["title"] == 'NCERT changed a chapter of its Class 8 Social Science book "Exploring Society India and Beyond Part-I": Chapter 2, The Salt Road of Hees One'
assert row["detail"] == f'Now says:\n"{now}"\n"Pottery kilns were found on the eastern bank too."\nNo longer says:\n"{old_line}"' and row["url"] == A + "textbook/pdf/hees102.pdf"
assert len(asked_ai) == 1 and "QUOTED TEXT" in asked_ai[0] and (N.FOLDER / "text" / "hees1" / "02.before.txt").exists()
site.files["hees101.pdf"] = (dt.date(2026, 12, 29), chapter("The Salt Road of Hees One", 1, width=44) + " ")       # put up again, the same words
site.step(20)
assert told(site) == [row] and len(asked_ai) == 1
# a file that cannot be read does not wipe the text kept: the next one is compared with it
answer[0] = lambda prompt: []
site.files["hees103.pdf"] = (dt.date(2026, 12, 29), "no words")
site.step(20)
site.files["hees103.pdf"] = (dt.date(2026, 12, 30), chapter("The Salt Road of Hees One", 3, extra=[(6, "The dam was finished within the year.")]))
site.step(20)
rows = told(site)
assert len(rows) == 3 and "cannot be read" in rows[1]["detail"] and rows[2]["detail"] == 'Now says:\n"The dam was finished within the year."', rows
s = state()
s["pending"] = [p for p in s["pending"] if p["key"] == row["key"]]
(N.FOLDER / "state.json").write_text(json.dumps(s))
asked_ai[1:] = []
# the AI silent: it waits, asks again, and after a day tells without it
answer[0] = lambda prompt: None
site.files["jess103.pdf"] = (dt.date(2026, 12, 29), chapter("The Salt Road of Jess One", 3, extra=[(5, now)]))
site.step(20)
assert told(site) == [row] and len(asked_ai) > 3 and [j["kind"] for j in state()["jobs"]] == ["changed"]
site.step(90)
rows = told(site)
assert len(rows) == 2 and rows[1]["detail"] == f'Now says:\n"{now}"', rows
# a chapter that was not there before
answer[0] = lambda prompt: []
site.pages["textbook.php?ln=en"] = site.pages["textbook.php?ln=en"].replace("jess2=0-3", "jess2=0-4")
site.files["jess204.pdf"] = (dt.date(2026, 12, 30), another("the canal", "The Salt Road of Jess Two", 4))
site.wait(hours=1), site.read()
site.step(20)
[row] = [r for r in told(site) if "added" in r["title"]]
assert row["title"] == 'NCERT added a chapter to its Class 10 Social Science book "Understanding Economic Development": Chapter 4, The Salt Road of Jess Two'

# the first look at a chapter comes back as a page, once: it is not "not there", and no chapter "added" when it comes
site = fresh()
shelf(site, FEW)
site.read()
site.files.pop("hees102.pdf")
site.step(6)
site.files["hees102.pdf"] = (DAY, another("the mills", "The Mills of Hees One", 2))
site.step(60)
assert told(site) == [] and state()["books"]["hees1"]["files"]["02"]["read"]
# a chapter put in as number 2: the ones after it only moved
site = fresh()
shelf(site, FEW - {"jess2"})
for n, about in enumerate(("forts", "canals", "fairs"), 1):
    site.files[f"jess1{n:02d}.pdf"] = (DAY, another(about, f"The Story of {about.title()}", n))
site.read()
site.step(30)
site.pages["textbook.php?ln=en"] = site.pages["textbook.php?ln=en"].replace("jess1=0-3", "jess1=0-4")
for n, about in ((2, "the Emergency"), (3, "canals"), (4, "fairs")):
    site.files[f"jess1{n:02d}.pdf"] = (dt.date(2026, 12, 31), another(about, f"The Story of {about.title()}", n) + " " * n)
site.wait(hours=1), site.read()
site.step(30)
[row] = told(site)
assert row["title"].endswith(": Chapter 2, The Story of The Emergency") and row["title"].startswith("NCERT added a chapter") and "canals" not in row["detail"], row
# the year's reprint puts one line into every chapter: told once or twice, then counted
site = begun(FEW | {"jess3", "jess4", "hees2"})
for f in [f for f in site.files if f[:5] in ("jess1", "jess2", "jess3", "jess4", "hees1", "hees2")]:
    site.files[f] = (dt.date(2027, 1, 2), "Scan the code to send us your views on this chapter.\n" + site.files[f][1])
site.step(60)
rows = told(site)
assert len(rows) == 3 and rows[-1]["title"] == "NCERT is changing many chapters of its textbooks: 11 so far", titles(rows)
site.step(100)
assert len(told(site)) == 4 and re.match(r"NCERT changed 2\d chapters of its textbooks (on|between) ", told(site)[-1]["title"]), titles(told(site))

# one chapter that breaks the reading does not stop the rest; a run that never ends shows
site = begun()
read_pdf = N._pdf_pages
N._pdf_pages = lambda content: 1 / 0 if b"BAD" in content else read_pdf(content)
site.files["jess101.pdf"] = (dt.date(2026, 12, 29), "BAD" * 9)
site.files["hees102.pdf"] = (dt.date(2026, 12, 29), chapter("The Salt Road of Hees One", 2, extra=[(3, now)]))
site.step(12)
assert titles(told(site)) == ['NCERT changed a chapter of its Class 8 Social Science book "Exploring Society India and Beyond Part-I": Chapter 2, The Salt Road of Hees One']
assert state()["books"]["jess1"]["files"]["01"]["broken"] and "unfinished" not in state()
N._pdf_pages, take_list = read_pdf, N._Round.take_list
N._Round.take_list = lambda *a: 1 / 0
for _ in range(9):
    try:
        N.check_files()
    except ZeroDivisionError:
        pass
    site.wait(minutes=15)
assert site.read().warning.startswith("its textbook files not read since ")
N._Round.take_list = take_list
site.step()
assert site.read().warning == ""

# a new English book: read through, one row
site = begun(FEW - {"jess2"})
asked_ai.clear()
shelf(site, FEW)
sindoor = "Operation Sindoor was launched against terror camps in May 2025."
site.files["jess203.pdf"] = (DAY, chapter("The Salt Road of Jess Two", 3, extra=[(4, sindoor), (8, now)]))
def choose(prompt):
    got = [(int(n), topic, score) for topic, score in (("Operation Sindoor", 9), ("Naxal movement", 8), ("made up words", 7))
           for n in re.findall(r"\[(\d+)\] [^\n]*" + (topic if topic != "made up words" else "queen's envoy"), prompt)]
    return [{"n": n, "score": score, "topic": topic} for n, topic, score in got]
answer[0] = choose
site.wait(hours=1)
online = [r for r in site.read() if r["key"] == "book:jess2"]
assert len(online) == 1 and online[0]["title"].startswith("NCERT textbook online: Class 10") and not online[0].get("settle")
site.step(4)
[row] = told(site)
assert row["title"] == "What NCERT's new Class 10 Social Science textbook says: Operation Sindoor, Naxal movement", row["title"]
lines = row["detail"].split("\n")
assert lines[0].startswith('The book is called "Understanding Economic Development" (English). Its chapters: 1. The Salt Road of Jess Two; 2. ') and len(asked_ai) == 3
assert re.fullmatch(r'Chapter 3, page \d+: "' + re.escape(sindoor) + '"', lines[1]) and now in lines[2] and "envoy" in lines[3], lines
site.step(20)
assert told(site) == [row] and len(asked_ai) == 3
# the same when it comes under an old code, once its files are new; an old book shown again, or a title put right, is not new
site = begun(FEW - {"jess2"})
asked_ai.clear()
page_was = site.pages["textbook.php?ln=en"]
site.pages["textbook.php?ln=en"] = other(other(page_was, "jess1", "Understanding Society"), "hees1", "Exploring Society: India and Beyond, Part I")
site.wait(hours=1), site.read()
site.step(20)
assert told(site) == [] and [j["code"] for j in state()["jobs"]] == ["jess1"] and not asked_ai      # the files are still the old book's
for n in (1, 2, 3):
    site.files[f"jess1{n:02d}.pdf"] = (dt.date(2026, 12, 30), another(f"the Emergency {n}", f"The Story of {n}", n))
site.step(20)
[row] = told(site)
assert row["title"] == 'What is in NCERT\'s new Class 10 Social Science textbook, "Understanding Society"' and len(asked_ai) == 3, row
site = begun(FEW - {"jess2"})
s = state()
s["hidden"] = ["jess2"]
(N.FOLDER / "state.json").write_text(json.dumps(s))
shelf(site, FEW)
site.wait(hours=1), site.read()
site.step(40)
assert told(site) == [] and [j["code"] for j in state()["jobs"]] == ["jess2"]
for _ in range(30):
    site.wait(hours=6)
    site.step(2)
assert told(site) == [] and state()["jobs"] == []
# three chapters of a new book that never come hold up nothing else
site = begun(FEW - {"jess2"})
shelf(site, FEW)
stuck = {f"textbook/pdf/jess2{n}.pdf" for n in ("01", "02", "ps")}
web, N._web = N._web, lambda url, method="GET", seconds=40: web(url, method, seconds) if url[len(A):] not in stuck else (site.asked.append((method, url[len(A):])), 1 / 0)
site.files["hees102.pdf"] = (dt.date(2026, 12, 29), chapter("The Salt Road of Hees One", 2, extra=[(3, now)]))
site.wait(hours=1), site.read()
site.step(20)
assert titles(told(site), "NCERT changed a chapter") and len(told(site)) == 1
site.step(90)
assert len(told(site)) == 2 and titles(told(site), "What NCERT's new") + titles(told(site), "What is in NCERT's new")
# a new Hindi book is only its row on the list; a new English one with no AI has its chapters' names after a day
site = begun(FEW - {"jess2", "jhss2"})
asked_ai.clear()
answer[0] = lambda prompt: None
shelf(site, FEW)
site.wait(hours=1), site.read()
site.step(20)
assert told(site) == [] and asked_ai
site.step(90)
[row] = told(site)
assert row["title"] == "What is in NCERT's new Class 10 Social Science textbook, \"Understanding Economic Development\"" and "Its chapters: 1. The Salt Road of Jess Two; 2." in row["detail"] and "\n" not in row["detail"]

# ---------------------------------------------------------------- its files on the Mac

answer[0] = lambda prompt: []
size = (N.FOLDER / "state.json").read_text()
N.FOLDER.joinpath("books.lock").touch()
site.step()
assert site.asked == [] and N.FOLDER.joinpath("books.lock").exists()
os.utime(N.FOLDER / "books.lock", (1, 1))
site.step()
assert site.asked and not N.FOLDER.joinpath("books.lock").exists()
site.files["hees101.pdf"] = (dt.date(2026, 12, 29), chapter("The Salt Road of Hees One", 1, extra=[(2, now)]))
kept, texts = (N.FOLDER / "state.json").read_text(), {p: p.read_text() for p in (N.FOLDER / "text").rglob("*.txt")}
site.asked = []
N.check_files(dry_run=True)
assert site.asked and (N.FOLDER / "state.json").read_text() == kept and texts == {p: p.read_text() for p in (N.FOLDER / "text").rglob("*.txt")}
(N.FOLDER / "state.json").write_text(kept[:500])
site.step(16)
assert len(list(N.FOLDER.glob("state.damaged-*"))) == 1 and told(site) == [] and asked_ai      # started again, silently
os.environ.pop("WATCH_HOME")
site.step()
assert site.asked == []
os.environ["WATCH_HOME"] = "1"
lines = []
N.print = lambda *words, **_: lines.append(" ".join(map(str, words)))
N.status()
N.print = say
assert any("11 of 11 listed books looked at" in x for x in lines) and any(x.startswith("  not resting; last run") for x in lines), lines
real_print("  the slow round: ok")

# ---------------------------------------------------------------- the hand-off (site_sources.run)

sent, kw = [], {}
S.website.enabled, S.website.send = (lambda: True), (lambda origin, items, **k: (sent.extend(items), kw.update(k), True)[2])
S.relay.configured, S.fill_general, S.print = (lambda: False), (lambda dry: None), say
until = [str(dt.datetime.now(N.IST).date() + dt.timedelta(days=1))]
S.website._cfg = lambda: {"send": True, "more": [{"source": "NCERT", "reader": "ncert", "home_only": True, "settle_before": until[0]}]}
N.FEWEST_BOOKS = 20
site = fresh()
S.run()
assert {i["sub"] for i in sent} == set(N.LISTS) and {i["grp"] for i in sent} == {"watch"} and all(i["quiet"] and i["settle"] for i in sent)
assert {i["id"] for i in sent} == {f"site:NCERT|{k}" for k in by} and set(kw["sources"]) == {("watch", "NCERT", x) for x in N.LISTS} and kw["all_listed"]
assert kw["status"][0][:3] == ("watch", "NCERT", True) and kw["failed"] == []
# what happens on the first day itself is news, whatever settle_before says; the old list is not
site.pages["index.php?ln=en"] = EN.replace("(Last date is 25/12/2026)", "(Last date is 15/01/2027)")
for _ in range(2):
    site.wait(minutes=15), sent.clear()
    S.run()
assert [i["title"][:30] for i in sent if i["title"].startswith("NCERT changed")] == ["NCERT changed an entry: NCERT "] and not [i for i in sent if i["title"].startswith("NCERT changed") and i["quiet"]]
until[0] = "2026-12-30"                            # a day that is over: only what a page showed first is quiet
site.pages["index.php?ln=en"] = EN.replace("<h5>TENDERS</h5><ul class=\"list\">", "<h5>TENDERS</h5><ul class=\"list\"><li><a href=\"pdf/announcement/tender/New one.pdf\">Printing of textbooks</a></li>")
(N.FOLDER / "state.json").write_text(json.dumps({"pending": [{"key": "files:1", "sub": "Textbooks", "title": "NCERT changed a chapter", "detail": "Now says:\n" + "long " * 1100,
                                                               "url": A, "date": "2026-12-30", "until": "2027-01-06T00:00:00+05:30"}]}))
sent.clear(), site.wait(minutes=15)
S.run()
loud = {i["id"]: i for i in sent if not i["quiet"]}
assert loud["site:NCERT|" + A + "pdf/announcement/tender/New%20one.pdf"]["sub"] == "Tenders" and len(loud["site:NCERT|files:1"]["body"]) == 5510 and loud["site:NCERT|files:1"]["issued"] == "Dec 30, 2026"
# a page wrong for a day: the rows go out, the source shows as failing
site.pages["syllabus.php?ln=en"] = "<html></html>"
for _ in range(10):
    site.wait(hours=3), sent.clear()
    S.run()
[st] = kw["status"]
assert st[2] is False and "syllabus page not read since" in st[3] and len(sent) > 40 and kw["failed"] == [], st
real_print("test_ncert: ok")
