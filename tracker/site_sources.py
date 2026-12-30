"""Pages read only for the website (PTI Source Alerts), never mailed. Added 2026-10-11 for
the aviation and corporate-affairs reporter.

    dgca_comments   DGCA: draft rules out for public comment ("Comments invited")
    dgca_traffic    DGCA: monthly domestic air traffic, city pair by city pair
    dgca_schedules  DGCA: airlines' approved domestic schedules (summer and winter)
    dgca_circulars  DGCA: circulars (general; surveillance and enforcement)
    dgca_notices    DGCA: public notices (AI-scored: "ai_pages" in watchlist.yml)
    aaib            AAIB: What's new -- accident and incident investigation reports
    mca_whats_new   MCA: What's new
    mca_updates     MCA: Important updates
    cci_whats_new   CCI: What's new (its antitrust orders and press releases are already
                    in the official stream, read by regulators.py)
    ibbi            IBBI: What's new -- resolution plans, orders, notices
    who_outbreaks   WHO: Disease Outbreak News (the page fills itself from WHO's own data)
    nse_filings     NSE: company announcements, board meetings and IPO documents (its public RSS
                    files; added 2026-11-01). Each new announcement's filing is read before the
                    AI judges it ("doc" on a row, _read_docs)

More pages and feeds, added 2026-10-11, need no code of their own: each is one line under
"site: more:" in watchlist.yml, read by read_more() below --

    {source: GST Council, url: "https://gstcouncil.gov.in/", match: "/sites/default/files/"}
        every link on the page whose address matches "match" (a regular expression) is a row;
        "only" keeps rows whose title matches, "exclude" drops them, "strip" cuts a matching
        part out of the title (BCCI's "Press Releases" label); "within" (a CSS selector)
        reads only part of the page; "min" is the shortest title kept (default 20)
    {source: White House, feed: "https://www.whitehouse.gov/news/feed/", ai: true}
        an RSS or Atom feed; "only" keeps entries whose title matches, "exclude" drops them
    relay: true      read through the mea-relay Worker on Cloudflare (sites refusing GitHub)
    agent: "..."     the reader's name to give the site, in place of the usual browser one
    home_only: true  read by the Mac's copy (run-watch.sh, WATCH_HOME=1), never on GitHub: for
                     sites that refuse GitHub and Cloudflare alike (ECI, Lokpal, NCB...)
    reader: eci      the site gives its list as data, read by a function below (HOME_READERS)
    title: row       a table's rows: the title is the link's row ("Download" says nothing), its
                     cells put together by "cells" ("{3} v {4} ({1})", counting from 0), and the
                     row's own date is kept (added 2026-11-01, for the Delhi High Court)
    title: parent    the title is the text around the link ("Read More" says nothing; NTA)
    doc: true        with "ai: true", each new row's PDF is read before the AI judges it: a
                     judgment's opening and its last lines (_read_docs)
    new_ids: true    with "ai: true", for a source that used to count every row: fresh ids, so
                     its current list goes in quietly under the scored source
    ai: true         a busy page: each NEW row is scored by the AI against "site: newsworthy"
                     and handed over in the official stream with its score, so people's
                     score bar applies (website.known() says which rows are new, so each row
                     is judged once; a page's first list goes in unjudged and quietly)
    group: watch     with "ai: true", the source stays under "watch" on the website (BCCI, IOA, BAI:
                     scored since 2026-12-08 without changing what people follow)
    rubric: sports   with "ai: true", judged against "site: sports" instead of "site: newsworthy"
                     (added 2026-12-08). The bureau desk's own score for such a source stays out of
                     the website (website.send), so the sports desk's is the one that counts there
    apart: true      judged in a request of its own: a news site's story must never make the AI drop a
                     board's own release as "the same story" (ESPNcricinfo and Cricbuzz, 2026-12-08)
    soon: true       with "ai: true", judged on the run that finds it, not at the AI's hourly look: for a
                     source with a few rows a month, any of which may be urgent (added 2026-12-24)
    any_date: true   a new row is news however old the date printed on it: for a source someone wants every
                     entry of, which puts up papers late (NCPCR, added 2026-12-28)
    settle_before: "2026-11-23"
                     rows dated before this day (undated ones only until then) go in quietly, unjudged:
                     for a reader moved to the Mac or re-pointed at a rebuilt page, under a
                     source that is already started, whose first readings are not news
                     (added 2026-11-22: Maharashtra, Madhya Pradesh, UPSC)
    reader: ncert    NCERT's whole site (tracker/ncert.py, added 2026-12-30): its rows carry their own list
                     (row["sub"]), so one line in watchlist.yml gives seven lists people can tick

A reader in HOME_READERS can say more about itself (added 2026-12-30, for NCERT):
    reader.lists     the lists its rows go into, so the website offers them all from the start
    reader.body      how much of a row's detail is kept (1,500 characters otherwise)
    reader.handed_over   called once the website has taken the hand-off its rows were in
    row["news"]      this row is not part of a first list, whatever "settle_before" says
    rows.warning     on what it returns: part of it has been wrong for a day. The rows are handed over all
                     the same, and the source is shown as failing for that reason

Every row each page lists goes to the website on every run, and the website keeps track of
what it has already seen: this step needs no memory, and a page's first reading is noted
there quietly instead of arriving as a flood. Rows dated more than MAX_AGE_DAYS ago are
marked quiet too.

Which pages are read: "site: pages:" in watchlist.yml. MCA refuses any client that is not a
browser, so it is read with curl_cffi, which connects the way Chrome does.

    python -m tracker.site_sources            read and hand over
    python -m tracker.site_sources --dry-run  read and print, hand over nothing
"""

import csv
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import sys
import time
from urllib.parse import quote, unquote, urljoin

import feedparser
import requests
from bs4 import BeautifulSoup

from . import judge, ncert, regulators, relay, tls, website

TIMEOUT = 40
MAX_AGE_DAYS = 21
HEADERS = dict(regulators.BROWSER)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _clean(text) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(text or ""))).split())


def _get(url: str, **kw):
    if relay.routed(url):             # GitHub, standing in for the Mac (relay.py)
        response = relay.response(url, kw.get("params"))
    else:
        # verify: the usual trust store plus tracker/certs, for sites that leave part of their chain out (NCERT)
        response = requests.get(url, **{"headers": HEADERS, "timeout": TIMEOUT, "verify": tls.bundle(), **kw})
    response.raise_for_status()
    # a page that names no character set is read as Latin-1, which garbles "Air India's"
    if (response.encoding or "").lower() in ("", "iso-8859-1"):
        response.encoding = "utf-8"
    return response


def _day(text: str, *formats):
    for fmt in formats:
        try:
            return dt.datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- DGCA

DGCA_SCAN = "https://www.dgca.gov.in/digigov-portal/scan?"
DGCA_PAGE = "https://www.dgca.gov.in/digigov-portal/?baseLocale=en_US?page=4359/4235/servicename"
DGCA_FILES = "https://public-prd-dgca.s3.ap-south-1.amazonaws.com/"   # where the site's own links point


DGCA_KEEP_DAYS = 45      # the page keeps every draft since 2010; only these are still current


def dgca_comments() -> list:
    """The "Comments invited" page fills itself from this request; each draft is a table row.

    Only drafts whose comment deadline is still to come, or passed in the last DGCA_KEEP_DAYS,
    are kept: the page also carries the whole archive, some of it twice."""
    response = requests.post(DGCA_SCAN, headers={**HEADERS, "X-Requested-With": "XMLHttpRequest"}, timeout=TIMEOUT, data={
        "baseLocale": "", "screenId": "10000001", "classification": "", "actionVal": "viewStaticData",
        "requestType": "ApplicationRH", "attachId": "", "langType": "1", "ruleBookId": "4359",
        "contentId": "4235", "serviceName": "fetchRulebookContentDtlsList", "attr": ""})
    response.raise_for_status()
    data = response.json()
    content = data.get("contentText") or ((data.get("ruleBookContentDtlsList") or [{}])[0] or {}).get("contentText") or ""
    rows, keys = [], set()
    since = dt.datetime.now(IST).date() - dt.timedelta(days=DGCA_KEEP_DAYS)
    for tr in BeautifulSoup(content, "html.parser").find_all("tr"):
        link = tr.find("a", attrs={"data-url": True})
        if not link:
            continue
        title = _clean(link.get_text(" "))
        cells = tr.find_all("td")
        by = _day(_clean(cells[1].get_text(" ")) if len(cells) > 1 else "", "%d %B %Y", "%d %b %Y", "%d.%m.%Y", "%d/%m/%Y")
        path = link["data-url"].strip()
        key = f"dgca-comments:{path}|{title[:60]}"
        if not by or by < since or key in keys:
            continue
        keys.add(key)
        rows.append({"key": key, "title": title, "detail": f"Comments invited until {by:%b} {by.day}, {by.year}",
                     "url": DGCA_FILES + quote(path.replace("jsp/dgca/", "", 1)), "date": None})
    if not content:
        raise RuntimeError("DGCA's Comments invited page came back empty (it may have changed)")
    return rows


# DGCA's other lists (added 2026-10-11, the user's choice): monthly air traffic, airlines'
# approved schedules, circulars, and public notices (the last scored by the AI). The site
# fills each list from one request to "scan"; documents sit on S3 or behind "Upload".
DGCA_ATTACH = "https://www.dgca.gov.in/digigov-portal/Upload?flag=iframeAttachView&attachId="
DGCA_NOTICE_DAYS = 60     # the public notices go back years; older ones are no news


def _dgca(**form) -> str:
    data = {"baseLocale": "", "screenId": "10000001", "classification": "", "requestType": "ApplicationRH",
            "attachId": "", "langType": "1", "serviceName": "", "attr": "", **form}
    url = DGCA_SCAN + ("requestType=ApplicationRH&actionVal=viewAllService" if form.get("actionVal") == "viewAllService" else "")
    response = requests.post(url, headers={**HEADERS, "X-Requested-With": "XMLHttpRequest"}, timeout=TIMEOUT, data=data)
    response.raise_for_status()
    if form.get("serviceName"):
        data = response.json()
        return data.get("contentText") or ((data.get("ruleBookContentDtlsList") or [{}])[0] or {}).get("contentText") or ""
    return response.text


def _dgca_json(**form) -> dict:
    data = {"baseLocale": "", "screenId": "10000001", "classification": "", "requestType": "ApplicationRH",
            "attachId": "", "langType": "1", "serviceName": "fetchRulebookContentDtlsList", "attr": "",
            "actionVal": "viewStaticData", **form}
    response = requests.post(DGCA_SCAN, headers={**HEADERS, "X-Requested-With": "XMLHttpRequest"}, timeout=TIMEOUT, data=data)
    response.raise_for_status()
    return response.json()


def _dgca_static(book: str, content: str) -> BeautifulSoup:
    html_ = ""
    for _ in range(3):             # DGCA's servers sometimes answer with a stale, empty copy
        html_ = _dgca(actionVal="viewStaticData", ruleBookId=book, contentId=content, serviceName="fetchRulebookContentDtlsList")
        if html_:
            break
    if not html_:
        raise RuntimeError(f"DGCA's list {book}/{content} came back empty (it may have changed)")
    return BeautifulSoup(html_, "html.parser")


def _dgca_file(path: str) -> str:
    return DGCA_FILES + quote(path.strip().replace("jsp/dgca/", "", 1))


# DGCA's "Domestic City Pair Traffic" table for each year has a number of its own (2026: 9645).
# Its "Monthly statistics" page (259/4184) is unreliable to read whole, so the table is read
# directly, the way the site's own page asks for it ("getParentData"). A newer year's table is
# looked for among the numbers that page links to, above the newest known.
DGCA_CITY_PAIR = 9645


def _dgca_part(content) -> list:
    for _ in range(3):
        try:
            entries = _dgca_json(ruleBookId="259", contentId=str(content), serviceName="getParentData").get("ruleBookContentDtlsList") or []
        except ValueError:
            entries = []
        if entries:
            return entries
    return []


def dgca_traffic() -> list:
    """Data and reports > Monthly statistics: the year's "Domestic City Pair Traffic" table,
    one PDF a month, the newest about three weeks after the month ends. (The "Air traffic" list,
    4264/4206, stopped at July 2023; moved here 2026-10-12.)"""
    tables = [DGCA_CITY_PAIR]
    try:
        main = " ".join(e.get("contentText") or "" for e in _dgca_part(4184))
        tables += sorted({int(n) for n in re.findall(r"/259/(\d+)/html", main) if int(n) > DGCA_CITY_PAIR})[:4]
    except Exception:                                                 # noqa: BLE001
        pass
    rows = []
    for content in tables:
        for entry in _dgca_part(content):
            name = _clean(entry.get("contentName") or entry.get("contentIdentifier"))
            year = re.search(r"(20\d\d)", name)
            if "city pair" not in name.lower() or not year:
                continue
            soup = BeautifulSoup(entry.get("contentText") or "", "html.parser")
            for tr in soup.find_all("tr"):
                cells = tr.find_all("td")
                link = next((a for a in tr.find_all("a", attrs={"data-url": True}) if a["data-url"].lower().endswith(".pdf")), None)
                if not cells or not link:
                    continue
                month = _clean(cells[0].get_text(" ")).title()
                # only recent months: DGCA linking its 2020-2024 tables overnight (2026-10-15)
                # sent 60 old months as news. A month's figures come out about three weeks after it
                try:
                    start = dt.datetime.strptime(f"{month[:3]} {year.group(1)}", "%b %Y").date()
                except ValueError:
                    continue
                if (dt.date.today() - start).days > 120:
                    continue
                rows.append({"key": f"dgca-traffic:{link['data-url'].strip()}",
                             "title": f"Domestic air traffic by city pair: {month} {year.group(1)}",
                             "detail": "DGCA's monthly passenger figures for each domestic route", "url": _dgca_file(link["data-url"]), "date": None})
    if not rows:
        raise RuntimeError(f"DGCA's city pair table ({DGCA_CITY_PAIR}) came back empty (it may have changed)")
    return rows


def dgca_schedules() -> list:
    """Each airline's approved domestic schedule (summer "SS" or winter "WS"), one PDF each."""
    rows = []
    for link in _dgca_static("4201", "4200").find_all("a", attrs={"data-url": True}):
        path = link["data-url"].strip()
        if not path.lower().endswith(".pdf"):
            continue
        season = "winter" if re.search(r"_WS_", path) else "summer" if re.search(r"_SS_", path) else ""
        year = (re.findall(r"20\d\d", path) or [""])[-1]
        when = f", {season} schedule {year}".rstrip() if season else f", {year}" if year else ""
        rows.append({"key": f"dgca-schedule:{path}", "title": f"{_clean(link.get_text(' '))}: approved domestic flight schedule{when}",
                     "detail": "", "url": _dgca_file(path), "date": None})
    if not rows:
        raise RuntimeError("no airlines on DGCA's domestic schedule list (it may have changed)")
    return rows


def _dgca_attachments(soup) -> list:
    out = []
    for link in soup.find_all("a", attrs={"data-url": True}):
        ref = link["data-url"].strip()
        if "dynamicPdf/" in ref:
            out.append((link, ref.split("dynamicPdf/", 1)[1].split("&main")[0]))
    return out


def dgca_circulars() -> list:
    """Circulars: the general ones and the surveillance and enforcement ones."""
    rows = []
    for content, attr in (("3328", "circularsRulesGen"), ("3319", "circularsRulesEnforcement")):
        soup = BeautifulSoup(_dgca(actionVal="viewDynamicRuleContLvl2", ruleBookId="7", contentId=content, attr=attr), "html.parser")
        for link, attach in _dgca_attachments(soup):
            title = _clean(link.get_text(" "))
            if title:
                rows.append({"key": f"dgca-circular:{attach}", "title": title, "detail": "", "url": DGCA_ATTACH + attach, "date": None})
    if not rows:
        raise RuntimeError("no circulars on DGCA's lists (they may have changed)")
    return rows


def dgca_notices() -> list:
    """Public notices, with their dates; the last DGCA_NOTICE_DAYS only."""
    soup = BeautifulSoup(_dgca(actionVal="viewAllService", classification="publicNotices"), "html.parser")
    since = dt.datetime.now(IST).date() - dt.timedelta(days=DGCA_NOTICE_DAYS)
    rows, listed = [], 0
    for tr in soup.find_all("tr"):
        found = _dgca_attachments(tr)
        if not found:
            continue
        listed += 1
        link, attach = found[0]
        texts = [_clean(td.get_text(" ")) for td in tr.find_all("td")]
        day = next((d for d in (_day(t, "%d/%m/%Y") for t in texts if t) if d), None)
        title = _clean(link.get_text(" ")) or max(texts, key=len, default="")
        if title and (day is None or day >= since):
            rows.append({"key": f"dgca-notice:{attach}", "title": title, "detail": "", "url": DGCA_ATTACH + attach, "date": day})
    if not listed:
        raise RuntimeError("no public notices on DGCA's list (it may have changed)")
    return rows


# ---------------------------------------------------------------- AAIB

AAIB = "https://aaib.gov.in/"


def aaib() -> list:
    soup = BeautifulSoup(_get(AAIB + "whatsnew.html").text, "html.parser")
    rows = []
    for link in soup.select('a[href*="New Assets/"]'):
        href = link["href"].strip()
        title = _clean(link.get_text(" "))
        if title:
            rows.append({"key": f"aaib:{href}", "title": title, "detail": "",
                         "url": urljoin(AAIB, quote(href, safe="/:")), "date": None})
    if not rows:
        raise RuntimeError("nothing on AAIB's What's new (the page may have changed)")
    return rows


# ---------------------------------------------------------------- MCA

MCA = "https://www.mca.gov.in"
MCA_NEW = MCA + "/content/mca/global/en/notifications-tender/whats-new.html"
MCA_UPDATES = MCA + "/content/mca/global/en/notifications-tender/news-updates/updates.html"


def _mca():
    from curl_cffi import requests as browserlike                      # noqa: PLC0415
    return browserlike.Session(impersonate="chrome")


def mca_whats_new() -> list:
    session = _mca()
    page = session.get(MCA_NEW, timeout=TIMEOUT)
    page.raise_for_status()
    found = re.search(r'data-dialog="([^"]+)"', page.text)
    if not found:
        raise RuntimeError("MCA What's new: the list's settings were not on the page")
    dialog = json.dumps(json.loads(html.unescape(found.group(1))), separators=(",", ":"))
    answer = session.get(f"{MCA}/bin/dms/searchDocList", timeout=TIMEOUT, params={
        "page": 1, "perPage": 20, "sortField": "Date", "sortOrder": "D", "searchField": "Title",
        "searchKeyword": "", "startDate": "", "endDate": "", "filter": "", "dialog": dialog},
        headers={"Referer": MCA_NEW, "X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
    answer.raise_for_status()
    docs = json.loads(answer.json().get("documentDetails") or "[]")
    rows = []
    for doc in docs:
        title = _clean(doc.get("column1"))
        if not title:
            continue
        rows.append({"key": f"mca-new:{doc.get('docID')}", "title": title, "detail": "",
                     "url": f"{MCA}/bin/dms/getdocument?mds={doc.get('docID')}&type=open",
                     "date": _day(str(doc.get("column2") or ""), "%d-%m-%Y")})
    if not rows:
        raise RuntimeError("nothing in MCA's What's new (the page may have changed)")
    return rows


def mca_updates() -> list:
    """Important updates: the page reads a spreadsheet, named on the page itself."""
    session = _mca()
    page = session.get(MCA_UPDATES, timeout=TIMEOUT)
    page.raise_for_status()
    found = re.search(r'data-path="([^"]+\.csv)"', page.text)
    if not found:
        raise RuntimeError("MCA Important updates: the spreadsheet was not named on the page")
    sheet = session.get(MCA + found.group(1), timeout=TIMEOUT, headers={"Referer": MCA_UPDATES})
    sheet.raise_for_status()
    rows = []
    for line in csv.DictReader(io.StringIO(sheet.text)):
        text = _clean(line.get("Title"))
        if not text:
            continue
        day = (line.get("Date") or "").strip()
        title, detail = (text, "") if len(text) <= 300 else (text[:300].rsplit(" ", 1)[0] + "…", text[:1200])
        link = (line.get("Link") or "").strip()
        rows.append({"key": "mca-update:" + hashlib.sha1(f"{text}|{day}".encode()).hexdigest()[:16],
                     "title": title, "detail": detail, "url": urljoin(MCA, link) if link else MCA_UPDATES,
                     "date": _day(day, "%d-%m-%Y")})
    if not rows:
        raise RuntimeError("nothing in MCA's Important updates (the spreadsheet may have changed)")
    return rows


# ---------------------------------------------------------------- CCI and IBBI

def cci_whats_new() -> list:
    session = requests.Session()
    session.headers.update(regulators.BROWSER)
    rows = []
    for row in regulators._cci_table(session, "whats-new", ["DT_RowIndex", "title", "file_name"]):
        link = re.search(r'href="([^"]+)"', str(row.get("file_name") or ""))
        rows.append({"key": f"cci-whatsnew:{row.get('id')}", "title": _clean(row.get("title")), "detail": "",
                     "url": html.unescape(link.group(1)) if link else regulators.CCI + "whats-new",
                     "date": _day(_clean(row.get("new_date")), "%d/%m/%Y")})
    return rows


IBBI = "https://ibbi.gov.in/"
_SIZE = re.compile(r"\s*PDF\s*\([\d.]+\s*[KMG]B\)\s*$", re.I)


def ibbi() -> list:
    soup = BeautifulSoup(_get(IBBI + "whats-new").text, "html.parser")
    table = soup.find("table")
    if not table:
        raise RuntimeError("no table on IBBI's What's new (the page may have changed)")
    rows = []
    for tr in table.find_all("tr")[1:]:
        cells = tr.find_all("td")
        if len(cells) < 3:
            continue
        title = _SIZE.sub("", _clean(cells[2].get_text(" ")))
        link = tr.find("a", href=True)
        day = _clean(cells[1].get_text(" "))
        if title:
            rows.append({"key": "ibbi:" + (link["href"] if link else f"{title[:80]}|{day}"), "title": title, "detail": "",
                         "url": urljoin(IBBI, link["href"]) if link else IBBI + "whats-new", "date": _day(day, "%Y-%m-%d")})
    return rows


# ---------------------------------------------------------------- the pages and feeds in "site: more:"

RELAY = "https://mea-relay.ptiinfographics.workers.dev/page"
MORE_ROWS = 60          # the newest this many entries of each feed
PAGE_LINKS = 150        # the first this many matching links on each page (menus come first)
AI_UNTIL = 375          # seconds into this step after which the AI is asked nothing more. GitHub ends the
                        # step at 8 minutes, and what was judged but not yet handed over was lost
AI_PER_RUN = 90         # rows the AI may judge in one run (six requests); the rest wait a run


def _text(entry) -> bytes:
    url = entry.get("url") or entry.get("feed")
    if entry.get("relay"):
        # the relay waits on a slow site itself (the State Department: 10 seconds and more)
        response = requests.get(RELAY, params={"u": url}, headers=HEADERS, timeout=70)
        response.raise_for_status()
        return response.content
    # "agent": a site that answers our browser name with its bot check is asked under our own name
    return _get(url, **({"headers": {"User-Agent": entry["agent"]}} if entry.get("agent") else {})).content


def _when(parsed):
    if not parsed:
        return None
    try:
        return dt.datetime(*parsed[:6], tzinfo=dt.timezone.utc).astimezone(IST).date()
    except (TypeError, ValueError):
        return None


def _feed_rows(entry) -> list:
    parsed = feedparser.parse(_text(entry))
    only = re.compile(entry["only"], re.I) if entry.get("only") else None
    # "exclude" drops titles, as for a page; feeds ignored it until 2026-11-22 (Kerala's tenders)
    exclude = re.compile(entry["exclude"], re.I) if entry.get("exclude") else None
    rows = []
    for item in parsed.entries[:MORE_ROWS]:
        title, link = _clean(item.get("title")), (item.get("link") or "").strip()
        if not title or not link or (only and not only.search(title)) or (exclude and exclude.search(title)):
            continue
        detail = _clean(item.get("summary"))
        rows.append({"key": link, "title": title, "detail": "" if detail == title else detail[:1200], "url": link,
                     "date": _when(item.get("published_parsed") or item.get("updated_parsed"))})
    if not parsed.entries:
        raise RuntimeError("the feed came back empty (it may have moved)")
    return rows


def _row_day(text: str):
    """The first date in a table row: "31 Oct 2026", "31.10.2026", "31-10-2026" or "31/10/2026"."""
    found = re.search(r"\b(\d{1,2})[ .\-/]([A-Za-z]{3}|\d{1,2})[ .\-/,]+(20\d\d)\b", text)
    if not found:
        return None
    return _day(" ".join(found.groups()), "%d %b %Y", "%d %m %Y")


def _slug_title(href: str) -> str:
    """PFRDA cuts its titles short on the page ("Clarification regarding applicability of
    incentive..."); the address carries the whole of it."""
    slug = unquote(href.rstrip("/").rsplit("/", 1)[-1].split("?")[0])
    words = re.sub(r"[-_]+", " ", re.sub(r"\.\w{2,4}$", "", slug)).strip()
    return words[:1].upper() + words[1:]


def _page_rows(entry) -> list:
    base = entry["url"]
    soup = BeautifulSoup(_text(entry), "html.parser")
    scope = soup.select_one(entry["within"]) if entry.get("within") else soup
    if scope is None:
        raise RuntimeError(f"no {entry['within']} on the page (it may have changed)")
    match = re.compile(entry["match"]) if entry.get("match") else None
    exclude = re.compile(entry["exclude"], re.I) if entry.get("exclude") else None
    only = re.compile(entry["only"], re.I) if entry.get("only") else None
    strip = re.compile(entry["strip"], re.I) if entry.get("strip") else None
    shortest = int(entry.get("min", 20))
    rows, seen = [], set()
    for link in scope.find_all("a", href=True):
        href = link["href"].strip()
        if href.startswith(("javascript:", "mailto:", "#")):
            continue
        url = urljoin(base, href.replace(" ", "%20"))
        title = _clean(link.get("title") if entry.get("title") == "attr" else link.get_text(" "))
        day = None
        if entry.get("title") == "parent":                            # "Read More" beside the title (NTA)
            title = _clean(link.parent.get_text(" ").replace(link.get_text(" "), " "))
        if entry.get("title") == "row":
            tr = link.find_parent("tr")
            if tr is None:
                continue
            cells = [_clean(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
            try:
                title = entry["cells"].format(*cells) if entry.get("cells") else " · ".join(
                    c for c in cells if c and not c.isdigit() and c != title)
            except (IndexError, KeyError):
                continue
            day = _row_day(" ".join(cells))
        if entry.get("title") == "slug" or (title.endswith(("...", "…")) and entry.get("title") != "text"):
            title = _slug_title(url) or title
        if len(title) < shortest or url in seen:
            continue
        if (match and not match.search(url)) or (exclude and exclude.search(title)) or (only and not only.search(title)):
            continue
        if strip:
            title = strip.sub("", title).strip()
        seen.add(url)
        rows.append({"key": url, "title": title, "detail": "", "url": url, "date": day,
                     **({"doc": url} if entry.get("doc") else {})})
        if len(rows) >= PAGE_LINKS:
            break
    # "empty_ok: true": a list the site may leave empty (MCD's News tab, empty since Dec 2 2026), so long as the
    # page itself was read and its "within" part is there
    if not rows and not (entry.get("empty_ok") and (not entry.get("within") or soup.select_one(entry["within"]))):
        raise RuntimeError("no rows on the page (it may have changed)")
    return rows


def read_more(entry) -> list:
    if entry.get("reader"):
        rows = HOME_READERS[entry["reader"]]()
        # "only" and "exclude" by title, as for a page (UPSC's big examinations, 2026-11-22)
        only = re.compile(entry["only"], re.I) if entry.get("only") else None
        exclude = re.compile(entry["exclude"], re.I) if entry.get("exclude") else None
        kept = ncert.Rows(r for r in rows if not (only and not only.search(r["title"])) and not (exclude and exclude.search(r["title"])))
        kept.warning = getattr(rows, "warning", "")
        return kept
    return _feed_rows(entry) if entry.get("feed") else _page_rows(entry)


def _settles(entry, row) -> bool:
    """"settle_before" (see the top of this file): a row from before that day; an undated row only
    until that day, so that a reader whose dates stop parsing is never kept quiet for good."""
    until = entry.get("settle_before")
    if not until:
        return False
    try:
        day = until if isinstance(until, dt.date) else dt.date.fromisoformat(str(until)[:10])
    except ValueError:
        return False
    return row["date"] < day if row.get("date") else dt.datetime.now(IST).date() < day


def _more_label(entry) -> str:
    return f"{entry['source']} {entry.get('sub') or ''}".strip()


DOCS_PER_RUN = 40       # filings read before the AI judges them; any beyond are judged on their titles
XBRL_SKIP = {"identifier", "explicitMember", "startDate", "endDate", "instant", "measure", "ISIN", "MSEISymbol", "NSESymbol",
             "BSEScripCode", "ScripCode", "NameOfTheCompany"}


def _fair(rows: list) -> list:
    """One row from each source in turn, so a busy source (NSE's filings) cannot keep the
    others from the AI's per-run share."""
    by: dict = {}
    for it in rows:
        by.setdefault(it["source"], []).append(it)
    return [lst[n] for n in range(max(map(len, by.values()), default=0)) for lst in by.values() if n < len(lst)]


def _xbrl_text(url: str) -> str:
    """An exchange's XBRL filing (an order, a deal, a change in management) as "Field: value"."""
    found = []
    for tag, value in re.findall(r"<(?:[\w-]+:)?(\w+)[^>/]*>([^<]{1,600})</", _get(url, headers=NSE_HEADERS).text):
        value = _clean(value)
        if tag in XBRL_SKIP or re.fullmatch(r"[\d.\-:T+ ]{6,}|true|false|INR|pure|shares|0|NOTLISTED|N\.?A\.?|Not applicable|\w+(Domain\d*|Member)",
                                            value, re.I):
            continue
        if tag.startswith("TypeOfAnnouncement"):                     # "New"
            continue
        # "TypeOfEventAsPerRegulation30ParaBOfPartAOfScheduleIII" reads "Type of event"
        name = re.sub(r"\s*(As Per|Pertaining To) Regulation.*$", "", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tag))
        found.append(f"{name[:1]}{name[1:].lower()}: {value}")
    return "; ".join(found)


PDF_MAX_BYTES = 8_000_000
PDF_PAGES = 12


def mostly_english(text: str) -> bool:
    """A page that is mostly English words (not a Hindi page with an English masthead)."""
    words = text.split()
    return len(words) >= 20 and sum(1 for w in words if re.search(r"[A-Za-z]{2}", w)) >= 0.6 * len(words)


def _pdf_text(url: str) -> str:
    """A document's opening and its last lines: for a judgment, what the case is about (after
    the cover's court, case numbers and counsel) and what the court decided."""
    from pypdf import PdfReader                                       # noqa: PLC0415
    response = _get(url)
    if len(response.content) > PDF_MAX_BYTES:
        return ""
    pages = PdfReader(io.BytesIO(response.content)).pages
    # a bilingual document can put pages of Hindi first: start at its first English page
    texts = [page.extract_text() or "" for page in pages[:PDF_PAGES]]
    start = next((i for i, t in enumerate(texts) if mostly_english(t)), 0)
    lead = texts[start - 1][texts[start - 1].rfind("MINISTRY OF"):] if start and "MINISTRY OF" in texts[start - 1] else ""
    first = " ".join(" ".join([lead] + texts[start:start + 3]).split())
    last = " ".join((pages[-1].extract_text() or "").split()) if len(pages) > 3 else ""
    cover = re.search(r"CORAM.{0,800}?\b(J\s?U\s?D\s?G\s?E?\s?M\s?E\s?N\s?T|O\s?R\s?D\s?E\s?R)\b", first, re.S)
    if cover:
        first = first[cover.end():].strip(" :.-")
    return f"{first[:900]} ... The end: {last[-500:]}" if last else first[:1400]


def _doc_text(url: str) -> str:
    from .sources import _filing_text                                 # noqa: PLC0415
    if "nseindia.com" in url:
        return _xbrl_text(url) if url.lower().endswith(".xml") else _filing_text(url, NSE_HEADERS)
    return _pdf_text(url)


def _read_docs(batch: list) -> None:
    """A row a reader marks "doc" (an exchange filing) says little in its title: the filing's
    first pages are added to it before the AI judges it, and the website keeps them."""
    todo = [it for it in batch if it.get("doc")][:DOCS_PER_RUN]
    if not todo:
        return
    from . import parallel                                            # noqa: PLC0415
    done = 0
    for it, (_, text, _) in zip(todo, parallel.run([(it["id"], lambda u=it["doc"]: _doc_text(u)) for it in todo])):
        if text and len(text) > 120:                                  # a scan with no text layer adds nothing
            it["body"] = f"{it['body']} {'The filing' if 'nseindia.com' in it['doc'] else 'The document'}: {text}".strip()[:1500]
            done += 1
    print(f"  read {done} of {len(todo)} filing(s) for the AI")


def _screen(items: list, dry_run: bool) -> list:
    """The "ai: true" rows: only those the website does not have yet are judged, and only for
    a source whose first list is already in. A row the AI could not get to is held back, to
    be judged next run; one it skipped (a duplicate) goes in unscored, so it is not asked again."""
    if not items:
        return []
    keys = sorted({f"{it['grp']}|{it['source']}" for it in items})
    if dry_run:
        print(f"  (dry run) {len(items)} row(s) from {len(keys)} AI-screened source(s); nothing judged")
        return []
    have = website.known([it["id"] for it in items], keys)
    if have is None:
        return []
    new = [it for it in items if it["id"] not in have["known"]]
    # a source's first list, and rows a reader marks "settle" (a rebuilt site's first readings), go in quietly, unjudged
    first = [it for it in new if f"{it['grp']}|{it['source']}" not in have["started"] or it.get("settle")]
    waiting = [it for it in new if f"{it['grp']}|{it['source']}" in have["started"] and not it.get("settle")]
    for it in first:
        it["quiet"] = True
    hourly = website._cfg().get("ai_hourly", True)
    if waiting and hourly and dt.datetime.now(IST).minute >= 15 and len(waiting) < judge.CHUNK:
        soon = [it for it in waiting if it.get("soon")]
        if len(waiting) > len(soon):
            print(f"  {len(waiting) - len(soon)} new row(s) wait for the AI's hourly look")
        waiting = soon
    if not waiting:
        return first
    batch, later = _fair(waiting)[:AI_PER_RUN], len(waiting) - AI_PER_RUN
    print(f"  the AI is judging {len(batch)} new row(s)" + (f"; {later} wait for the next run" if later > 0 else ""))
    _read_docs(batch)
    from .main import dead_models, load_state, record_dead_models, save_state  # noqa: PLC0415
    from .sources import Post                                         # noqa: PLC0415
    posts = [Post(id=it["id"], handle=it["source"], text=f"{it['source']}: {it['title']}. {it['body']}".strip(),
                  url=it["url"], created_at="", likes=0, reposts=0, is_reply=False, is_repost=False) for it in batch]
    # one request (or more) for each rubric, and for the rows kept apart
    cfg = website._cfg()
    lots: dict = {}
    for it, post in zip(batch, posts):
        lots.setdefault((it.get("rubric") or "newsworthy", bool(it.get("apart"))), []).append(post)
    state = load_state()
    judged, held, dead = [], set(), dead_models(state)
    for (name, _), lot in lots.items():
        try:
            done, unscreened, newly = judge.score(lot, cfg.get(name) or cfg.get("newsworthy") or "", dead_today=dead,
                                                  general=website.general_on())
        except Exception as exc:                                      # noqa: BLE001
            print(f"  ! the AI could not judge {len(lot)} of them ({str(exc)[:160]}); they wait for the next run")
            held |= {p.id for p in lot}
            newly = getattr(exc, "newly_dead", set())
            record_dead_models(state, newly)
            dead = dead | newly
            continue
        judged += done
        held |= {p.id for p in unscreened}
        record_dead_models(state, newly)
        dead = dead | newly
    save_state(state)
    scored = {p.id: (score, headline, why, getattr(p, "general", None), getattr(p, "event", "")) for p, score, headline, why in judged}
    out = list(first)
    for it in batch:
        if it["id"] in held:
            continue
        score, headline, why, general, event = scored.get(it["id"], (None, "", "", None, ""))
        if general is not None and "general_max" in it:
            general = min(general, it["general_max"])
        out.append({**it, "score": None if score is None else float(score), "general": general,
                    "headline": _clean(headline)[:300], "why": _clean(why)[:400], "event": _clean(event or "")[:120]})
    return out


FILL_PER_RUN = 60       # items the general desk's AI may score in one run (four requests)


def fill_general(dry_run: bool) -> None:
    """Switch "site: general_fill": items on the website with no general desk's score yet
    (the watch pages have no AI of their own; rows from the Mac; anything a desk's AI missed)
    are scored for the general desk, so a person's one bar applies alike to every source.
    GitHub only, after every other step has handed over, so this run's rows are in."""
    if dry_run or not website.general_on() or not website._cfg().get("general_fill"):
        return
    waiting = website.unscored(limit=FILL_PER_RUN)
    if not waiting:
        return
    print(f"  the AI is scoring {len(waiting)} item(s) for the general desk")
    from .main import dead_models, load_state, record_dead_models, save_state  # noqa: PLC0415
    state = load_state()
    dead = dead_models(state)
    out = []
    for n in range(0, len(waiting), judge.CHUNK):
        batch = waiting[n:n + judge.CHUNK]
        listing = "\n\n".join(f"[{i}] {it.get('source', '')}{' - ' + it['sub'] if it.get('sub') else ''}: "
                               f"{judge.outside(it.get('title', ''))}. {judge.outside(it.get('body', ''))}"[:judge.MAX_POST_CHARS]
                               for i, it in enumerate(batch))
        try:
            entries, newly_dead = judge.ask_json(judge.GENERAL_PROMPT.format(items=listing), dead)
        except judge.AllModelsExhausted as exc:
            record_dead_models(state, exc.newly_dead)
            print(f"  ! no AI model is available ({str(exc)[:120]}); they wait for the next run")
            break
        except Exception as exc:                                      # noqa: BLE001
            print(f"  ! the AI could not score them ({str(exc)[:160]}); they wait for the next run")
            continue
        record_dead_models(state, newly_dead)
        dead |= newly_dead
        for entry in entries:
            try:
                idx, value = int(entry.get("i", -1)), float(entry.get("general"))
            except (TypeError, ValueError, AttributeError):
                continue
            if not (0 <= idx < len(batch) and 0 <= value <= 10):
                continue
            it = batch[idx]
            out.append({"id": it["id"], "grp": it["grp"], "source": it["source"], "sub": it.get("sub", ""),
                        "title": it["title"], "score": value,
                        "headline": _clean(entry.get("headline"))[:300], "why": _clean(entry.get("why"))[:400],
                        "event": _clean(entry.get("event"))[:120]})
    save_state(state)
    if out:
        # the general desk's view is the national desk's (its head of social media)
        website.send("general", out, view="national")


# ---------------------------------------------------------------- sites only the Mac can read

ECI_API = "https://www.eci.gov.in/eci-backend/public/api/"
# ECI's page encrypts each request parameter with a key in its own script ("4WS8851W824R456Y",
# AES-128, ECB, PKCS7, then base64). The two this step sends never change, so they are kept
# already encrypted: "11" (Press Releases) and "20" (how many).
ECI_PRESS = "Y6fPfuS/XeuZJeu7qk0stw=="
ECI_TWENTY = "qr1Y7/+72uof/ZFDh7O8Kw=="


def eci() -> list:
    """Press releases: the list ECI's "Press Releases" tab shows (category 11)."""
    data = _get(ECI_API + "get-event", params={"categories": ECI_PRESS, "limit": ECI_TWENTY}).json()
    rows = []
    for doc in (data.get("results") or {}).get("data") or []:
        files = doc.get("document_attachments") or []
        when = None
        found = re.search(r"(\d{1,2} \w{3} \d{4})", str(doc.get("date_of_creation") or ""))
        if found:
            when = _day(found.group(1), "%d %b %Y")
        title = _clean(doc.get("document_title"))
        if title.upper() == "PRESS NOTE":
            title = "Press note" + (f" of {when:%b} {when.day}, {when.year}" if when else "")
        if title:
            rows.append({"key": f"eci:{doc.get('id')}", "title": title, "detail": "",
                         "url": files[0].get("record_location") if files else "https://www.eci.gov.in/issue-details-page/press-releases",
                         "date": when})
    if not rows:
        raise RuntimeError("nothing in ECI's press releases (the site may have changed)")
    return rows


def ncb() -> list:
    """NCB's press releases, English ones (its site lists the Hindi versions too). At ncb.mha.gov.in
    since Oct 19 2026: ncb.gov.in now answers with that address's certificate."""
    rows = []
    for doc in _get("https://ncb.mha.gov.in/backend/press-releases", headers={**HEADERS, "Accept": "application/json"}).json():
        if (doc.get("langcode") or "English") != "English" or not doc.get("title"):
            continue
        path = doc.get("field_document") or ""
        rows.append({"key": f"ncb:{path or doc['title'][:80]}", "title": _clean(doc["title"]), "detail": "",
                     "url": urljoin("https://ncb.mha.gov.in/", path) if path else "https://ncb.mha.gov.in/media/press-releases",
                     "date": _day(str(doc.get("field_date") or ""), "%Y-%m-%d")})
    if not rows:
        raise RuntimeError("nothing in NCB's press releases (the site may have changed)")
    return rows[:40]


def lokpal() -> list:
    """Lokpal's circulars and notifications."""
    data = _get("https://lokpal.gov.in/api/admin/website/circulars").json()
    rows = []
    for doc in data.get("data") or []:
        pdf = (doc.get("pdf") or [""])[0]
        title = _clean(doc.get("subject"))
        if title:
            rows.append({"key": f"lokpal:{doc.get('id')}", "title": title, "detail": _clean(doc.get("subject_related_to")),
                         "url": f"https://lokpal.gov.in/api/admin/website/pdf?path={quote(pdf, safe='')}" if pdf
                         else "https://lokpal.gov.in/circulars-notifications",
                         "date": _day(str(doc.get("issued_on_date") or ""), "%Y-%m-%d")})
    if not rows:
        raise RuntimeError("nothing in Lokpal's circulars (the site may have changed)")
    return rows


# ---------------------------------------------------------------- Delhi Police

# Delhi Police (delhipolice.gov.in, added 2026-10-12): standing orders (the protest guidelines of Oct 11),
# circulars, prohibitory orders ("Notifications", BNSS 163), the monthly Delhi Police Gazette, the home page's
# "What's new" box, and the district press releases (busy: AI-scored, a source of their own).
# The site has two layouts and has swapped between them: around Oct 20, 2026 it was rebuilt as plain .html
# pages (each row with its own PDF), and on Nov 12 the older ASP.NET pages (standingorderNew.aspx ...) were
# back and the .html ones answered 404. Each list is therefore read from whichever of its two pages answers.
DP = "https://delhipolice.gov.in/"
# The two layouts date rows differently (a press release of Oct 18 on one is "10 Oct" on the other), so ids
# do not carry over a swap. Until DP_SETTLE_UNTIL every row the pages list goes in quietly, with no alert
# and no AI: what is there now is not news. A row that appears after it is. Move it on after each swap.
DP_SETTLE_UNTIL = dt.datetime(2026, 11, 14, 0, 0, tzinfo=IST)
DP_DATES = ("%m/%d/%Y %I:%M:%S %p", "%d %b, %Y", "%d %b %Y", "%d/%m/%Y", "%Y-%m-%d")


def _dp_numbered(table) -> list:
    """A table's numbered rows as lists of cell text, with the row itself."""
    out = []
    for tr in table.find_all("tr"):
        if tr.find("table"):             # a pager: a table of page numbers inside a row
            continue
        cells = [_clean(td.get_text(" ")) for td in tr.find_all("td", recursive=False)]
        if len(cells) > 1 and cells[0].rstrip(".").isdigit():
            out.append((cells, tr))
    return out


def _dp_table(pages, kind: str, more=None) -> list:
    """One of Delhi Police's lists: a table of numbered rows, each with a title and a date (or a year).
    pages: the list's address in each layout, tried in turn."""
    pages = [pages] if isinstance(pages, str) else list(pages)
    soup, page, problem = None, pages[0], None
    for page in pages:
        try:
            soup = BeautifulSoup(_get(DP + page).text, "html.parser")
            break
        except Exception as e:           # not at this address: the other layout may be up
            problem = e
    if soup is None:
        raise problem
    tables = sorted(soup.find_all("table"), key=lambda t: len(_dp_numbered(t)), reverse=True)
    if not tables:
        raise RuntimeError(f"no list on Delhi Police's {page} (the page may have changed)")
    table = tables[0]
    head = [_clean(th.get_text(" ")).lower() for th in table.find_all("th")]
    title_at = next((i for i, h in enumerate(head) if h in ("title", "notification", "subject")), None)
    date_at = next((i for i, h in enumerate(head) if "date" in h), None)
    settle = dt.datetime.now(IST) < DP_SETTLE_UNTIL
    rows = []
    for cells, tr in _dp_numbered(table):
        at = title_at
        if at is None:                   # no heading says which: the longest cell of the row is its title
            at = max(range(1, len(cells)), key=lambda i: len(cells[i]))
        if len(cells) <= at or not cells[at] or cells[at].isdigit():
            continue
        stamp = cells[date_at] if date_at is not None and date_at < len(cells) else ""
        link = tr.find("a", href=True)
        href = link["href"].strip() if link else ""
        url = urljoin(DP, quote(href, safe="/:%?=&")) if href and not href.lower().startswith("javascript:") else DP + page
        rows.append({"key": f"dp-{kind}:{stamp}|{cells[at][:200]}", "title": cells[at],
                     "detail": more(dict(zip(head, cells))) if more else (f"Dated {stamp}" if stamp else ""),
                     "url": url, "date": _day(stamp, *DP_DATES) if stamp else None, "settle": settle})
    if not rows:
        raise RuntimeError(f"nothing in Delhi Police's {page} (the page may have changed)")
    return rows


def dp_standing() -> list:
    return _dp_table(("standing-orders.html", "standingorderNew.aspx"), "standing",
                     lambda c: f"Standing order dated {c.get('order date') or c.get('date', '')}".strip())


def dp_circulars() -> list:
    return _dp_table(("circulars.html", "circulars.aspx"), "circulars", lambda c: f"Circular, {c['year']}" if c.get("year") else "Circular")


def dp_notifications() -> list:
    return _dp_table(("notifications.html", "notification.aspx"), "notification")


def dp_gazette() -> list:
    return _dp_table(("delhi-police-gazette.html", "Gazette.aspx"), "gazette")


def dp_press() -> list:
    return _dp_table(("press-releases.html", "newpressrelease.aspx"), "press",
                     lambda c: " | ".join(x for x in (c.get("category", ""), f"PS {c['police station']}" if c.get("police station") else "",
                                                      c.get("district", "").title()) if x))


def dp_whatsnew() -> list:
    """The home page's "What's new" box: the documents and pages it points to (the protest guidelines first).
    The older layout has no such box: there, the documents (PDFs) its English home page links."""
    soup = BeautifulSoup(_get(DP).text, "html.parser")
    box = soup.select_one(".news-scroll")
    if box is None:
        try:
            box = BeautifulSoup(_get(DP + "index.aspx").text, "html.parser")
        except Exception:
            box = soup
        links = [a for a in box.find_all("a", href=True)
                 if "whatsnewfile/" in a["href"].lower() or a["href"].lower().split("?")[0].endswith(".pdf")]
    else:
        links = box.find_all("a", href=True)
    settle = dt.datetime.now(IST) < DP_SETTLE_UNTIL
    rows, seen = [], set()
    for link in links:
        href = link["href"].strip()
        title = _clean(link.get_text(" ")).rstrip(".")
        if title and href not in seen and not href.startswith(("#", "mailto:", "tel:", "javascript:")):
            seen.add(href)
            rows.append({"key": f"dp-whatsnew:{href}", "title": title, "detail": "",
                         "url": urljoin(DP, quote(href, safe="/:%?=&")), "date": None, "settle": settle})
    if not rows:
        raise RuntimeError("nothing in Delhi Police's What's new box (the page may have changed)")
    return rows


# ---------------------------------------------------------------- DoT's Documents tabs

DOT_API = "https://www.dot.gov.in/cms/wp-json/wp/v2/"
# the tabs under dot.gov.in/documents -> the category number in DoT's own data (children count)
DOT_TABS = {"dot_reports": 107, "dot_orders": 140, "dot_acts": 136, "dot_publications": 142,
            "dot_press": 144, "dot_gazettes": 146, "dot_guidelines": 147}
DOT_PAGE = {107: "documents", 140: "documents/orders-and-notices", 136: "documents/acts-and-policies",
            142: "documents/publications", 144: "documents/press-release", 146: "documents/gazettes-notifications",
            147: "documents/guidelines"}


def _dot_json(kind: str, **params):
    """DoT's site is a web app that fills its lists from this open data feed. Read directly; if
    DoT refuses GitHub's servers, through the relay (mea-relay, which lists www.dot.gov.in)."""
    url = DOT_API + kind
    try:
        return _get(url, params=params, headers={**HEADERS, "Accept": "application/json"}).json()
    except Exception as first:                                        # noqa: BLE001
        query = "&".join(f"{k}={quote(str(v), safe=',')}" for k, v in params.items())
        try:
            response = requests.get(RELAY, params={"u": f"{url}?{query}"}, headers=HEADERS, timeout=70)
            response.raise_for_status()
            return response.json()
        except Exception:                                             # noqa: BLE001
            raise first


def _dot(category: int) -> list:
    """The newest documents of one tab: each tab is a category (with its sub-categories) of
    DoT's "documents". The row links to the PDF itself when it can be found (document ->
    its file record in central_documents -> the media file), else to the tab. Rows are dated
    by when DoT put them up (the document's own date can be weeks older)."""
    items = _dot_json("documents", documents_category=category, per_page=30, orderby="date", order="desc",
                      _fields="id,date,title,acf")
    if not isinstance(items, list):
        raise RuntimeError("DoT's documents list did not come back as a list (the site may have changed)")
    files = {}
    for it in items:
        for f in (it.get("acf") or {}).get("file") or []:
            for n in f.get("file") or []:
                files.setdefault(it["id"], n)
    pdf = {}
    try:
        if files:
            ids = ",".join(str(n) for n in sorted(set(files.values())))
            recs = _dot_json("central_documents", include=ids, per_page=100, _fields="id,acf")
            media = {r["id"]: (r.get("acf") or {}).get("pdf") for r in recs if isinstance(r, dict)}
            ids = ",".join(str(m) for m in sorted({m for m in media.values() if m}))
            if ids:
                urls = {m["id"]: m["source_url"] for m in _dot_json("media", include=ids, per_page=100, _fields="id,source_url")}
                pdf = {doc: urls.get(media.get(n)) for doc, n in files.items()}
    except Exception:                                                 # noqa: BLE001
        pdf = {}                                                      # the link falls back to the tab
    rows = []
    for it in items:
        title = _clean((it.get("title") or {}).get("rendered"))
        if not title:
            continue
        rows.append({"key": f"dot:{it['id']}", "title": title, "detail": "",
                     "url": pdf.get(it["id"]) or "https://www.dot.gov.in/" + DOT_PAGE[category],
                     "date": _day(str(it.get("date") or "")[:10], "%Y-%m-%d")})
    return rows


def _dot_reader(category: int):
    return lambda: _dot(category)


# ---------------------------------------------------------------- Madhya Pradesh: the government's news service

# mpinfo.org fills its pages from its own web service (added 2026-11-02, the user's choice): the
# top state news, the chief minister's and the departments'. In Hindi; the AI writes the headline.
MP_NEWS = "https://www.mpinfo.org/IndexWebService.asmx/"
MP_LISTS = ("TopNews", "TopCMNews", "TopIMPNews", "TopDepartmentalNews", "Get_Top3LatestNews", "BreakingNews")


def mp_news() -> list:
    rows, seen = [], set()
    for name in MP_LISTS:
        try:
            found = _get(MP_NEWS + name, params={"fontname": "Mangal"}).json()
        except Exception:                                             # noqa: BLE001 -- the other lists still count
            continue
        for item in found if isinstance(found, list) else []:
            title, link = _clean(item.get("fullNewsTitle") or item.get("NewsTitle")), str(item.get("NewsURL") or "")
            news_id = re.search(r"newsid=(\d{8}N\d+)", link)
            if not title or not news_id or news_id.group(1) in seen:
                continue                                              # some lists give the id in an old font's code
            seen.add(news_id.group(1))
            rows.append({"key": f"mp:{news_id.group(1)}", "title": title,
                         "detail": _clean(item.get("NewsSubTitle"))[:1200],
                         "url": urljoin("https://www.mpinfo.org/Home/", link),
                         "date": _day(str(item.get("NewsDate") or "")[:10], "%d/%m/%Y")})
    if not rows:
        raise RuntimeError("nothing from mpinfo.org's news service (it may have changed)")
    return rows


# ---------------------------------------------------------------- UPSC: the rebuilt site

# upsc.gov.in moved to a new site around Nov 19 2026. Its What's new page is drawn by a script
# from a server outside the internet's reach, but the home page carries the same "latest
# updates" (title, date, PDF) as data inside the page, and that is what is read here.
UPSC_HOME = "https://www.upsc.gov.in/home/"


def upsc_updates() -> list:
    page = _get(UPSC_HOME).text
    # the page's data comes in pieces, each a quoted string; joined, they are the page's own JSON
    data = "".join(json.loads(f'"{piece}"') for piece in
                   re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page))
    start = data.find('"latestUpdates":')
    if start < 0:
        raise RuntimeError("no latest updates on UPSC's home page (it may have changed)")
    found, _ = json.JSONDecoder().raw_decode(data, start + len('"latestUpdates":'))
    rows, seen = [], set()
    for item in found if isinstance(found, list) else []:
        title, link, post = _clean(item.get("title")), str(item.get("link") or "").strip(), str(item.get("id") or "")
        # some notices link to a page of UPSC's own ("/latest-updates/exam-documents/28637"): dropped until
        # Dec 22, 2026, the Indian Economic Service's final result among them
        if link.startswith("/"):
            link = urljoin(UPSC_HOME, link)
        # keyed by the notice's own id: a corrected PDF is uploaded under a new name ("-1.pdf")
        if not title or not post or not link.startswith("http") or post in seen:
            continue
        seen.add(post)
        rows.append({"key": f"upsc:{post}", "title": title, "detail": "", "url": link,
                     "date": _day(str(item.get("date") or "")[:10], "%Y-%m-%d")})
    if not rows:
        raise RuntimeError("no notices in UPSC's latest updates (it may have changed)")
    return rows


# ---------------------------------------------------------------- NSE: what listed companies tell the exchange

# NSE's public RSS files, added 2026-11-01 (the user's choice: 239 PTI stories in six days came
# from company filings, and BSE's data has refused us since Oct 11). Plain requests only: the
# exchange's data pages behind its bot check are not read.
NSE_RSS = "https://nsearchives.nseindia.com/content/RSS/"
NSE_BIG = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"
NSE_QUOTE = "https://www.nseindia.com/get-quotes/equity?symbol="
NSE_FILINGS = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
NSE_TOP = "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv"
NSE_GENERAL_MAX = 4    # the general desk's score for a company outside the Nifty 100 (the user, Nov 2)
NSE_MAIN = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"   # the main board; SME companies are not on it
NSE_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PTI-Source-Alerts/1.0)"}
# Filings the law requires that are never news, by the heading NSE files them under, and the
# same said in an update's own words. Dropped here, so the AI's daily budget goes on the rest.
NSE_SKIP = re.compile(r"declaration of nav|newspaper|analyst|esop|esos|trading window|certificate|record date|"
                      r"book closure|shareholders meeting|voting result|scrutini[sz]er|postal ballot|investor complaint|"
                      r"shareholding pattern|corporate governance|annual (disclosure|report)|investor presentation|"
                      r"registered office|insider trading|encumbrance|pledge|\bsast\b", re.I)
NSE_SKIP_SAID = re.compile(r"esg rating|newspaper|loss of share|duplicate share|trading window|(earnings|conference) call|"
                           r"investors? meet|\banalysts?\b|transcript|(audio|video) recording|certificate under", re.I)
NSE_IPO_DOC = {"PROSP": "prospectus", "RHP": "red herring prospectus", "DRHP": "draft red herring prospectus",
               "ADV": "advertisement"}


def _nse_company(name) -> str:
    name = _clean(name)
    if name.isupper():
        name = name.title()
    return re.sub(r"\s+(Limited|Ltd\.?)$", "", name, flags=re.I)


def _nse_norm(name) -> str:
    """"ICICI Bank Ltd." and "ICICI BANK LIMITED" alike: "icicibank" (a filing's file name is not always its symbol)."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(limited|ltd)\b", "", _clean(name).lower()))


def _nse_day(text):
    return _day((text or "")[:11], "%d-%b-%Y")


def _nse_feed(name: str) -> list:
    return feedparser.parse(_get(NSE_RSS + name, headers=NSE_HEADERS).content).entries


# What an NSE filing is about, so an XBRL filing is matched to the company's PDF on the same
# matter ("Change in Directors/KMP/SMP/Auditor/RTA" is the twin of "Change in Director(s)" or
# "Resignation", not of "Board Meeting Intimation"). A subject in none of these is never a twin.
NSE_TOPICS = [
    ("meet", r"analyst|investor meet|con\. call"),
    ("shareholders", r"shareholders"),
    ("board", r"board meeting intimation|intimation of board meeting"),
    ("people", r"change in (director|auditor|company secretary|management|senior)|kmp|appointment|resignation|cessation|outcome of board meeting"),
    ("orders", r"bagging|receiving of (purchase )?orders"),
    ("actions", r"action\(?s?\)? (initiated|taken)|orders passed"),
    ("agreements", r"agreement|mou"),
    ("litigation", r"litigation|dispute"),
    ("capacity", r"capacity"),
    ("deals", r"acquisition|scheme|sale|disposal|amalgamation|merger"),
    ("restructuring", r"restructuring|closure"),
]


# XBRL twins removed from the website by hand on Nov 2, whose PDF twin was in an earlier feed;
# kept out so they do not come back as new
NSE_REMOVED = {
    "https://nsearchives.nseindia.com/corporate/xbrl/PRIOR_INTIMATION_121_WebXMLFile_20261102_145654672.xml",
    "https://nsearchives.nseindia.com/corporate/xbrl/REG30_Restructuring_1852_WebXMLFile_20261102_131308439.xml",
    "https://nsearchives.nseindia.com/corporate/xbrl/CIM_2902_WebXMLFile_20261102_124222411.xml",
    "https://nsearchives.nseindia.com/corporate/xbrl/PRIOR_INTIMATION_233_WebXMLFile_20261102_114122106.xml",
}


def _nse_topic(subject: str) -> str:
    return next((name for name, pattern in NSE_TOPICS if re.search(pattern, subject or "", re.I)), "")


def nse_filings() -> list:
    """The newest online announcements (about 120 at a time), and IPO documents. An announcement's "doc" is the filing itself (a PDF,
    or XBRL for orders, deals and management changes): the AI reads it before judging the row
    (_read_docs)."""
    try:
        listed = list(csv.DictReader(io.StringIO(_get(NSE_BIG, headers=NSE_HEADERS).text)))
        big = {r.get("Symbol", "").strip() for r in listed} | {_nse_norm(r.get("Company Name")) for r in listed}
    except Exception:                                                 # noqa: BLE001 -- only a hint for the AI
        big = set()
    try:
        listed = list(csv.DictReader(io.StringIO(_get(NSE_TOP, headers=NSE_HEADERS).text)))
        top = {r.get("Symbol", "").strip() for r in listed} | {_nse_norm(r.get("Company Name")) for r in listed}
    except Exception:                                                 # noqa: BLE001 -- then no cap
        top = None
    try:
        listed = list(csv.DictReader(io.StringIO(_get(NSE_MAIN, headers=NSE_HEADERS).text)))
        main = {r.get("SYMBOL", "").strip() for r in listed} | {_nse_norm(r.get("NAME OF COMPANY")) for r in listed}
        symbols = {_nse_norm(r.get("NAME OF COMPANY")): r.get("SYMBOL", "").strip() for r in listed}
    except Exception:                                                 # noqa: BLE001
        main, symbols = set(), {}
    rows, seen = [], set()
    entries = _nse_feed("Online_announcements.xml")
    # An XBRL filing is the machine-readable twin of a PDF the company files too, and some
    # companies send it several times (Jyoti Structures' one order came 5 times on Nov 2). It is
    # left out when the company has a PDF on the same matter in the feed (_nse_topic); of the
    # rest, only the newest goes in.
    with_pdf = {(_nse_norm(e.get("title")), _nse_topic(_clean(e.get("summary")).partition("|SUBJECT:")[2]))
                for e in entries if (e.get("link") or "").strip().lower().endswith(".pdf")}
    for item in entries:
        link, company = (item.get("link") or "").strip(), _nse_company(item.get("title"))
        said, _, subject = _clean(item.get("summary")).partition("|SUBJECT:")
        said, subject = said.strip(), subject.strip()
        if not company or not link or NSE_SKIP.search(subject) or NSE_SKIP_SAID.search(said):
            continue
        xbrl = "/xbrl/" in link
        if link in NSE_REMOVED:
            continue
        if xbrl:
            twin = (_nse_norm(item.get("title")), re.sub(r"[\s-]*XBRL$|\s*\(Sub-para.*$", "", subject, flags=re.I).lower())
            if (twin[0], _nse_topic(subject) or "-") in with_pdf or twin in seen:
                continue
            seen.add(twin)
        # 'a press release dated November 01, 2026, titled "Maruti Suzuki sales in October 2026".'
        what = re.search(r"titled\s+[\"“'‘](.+?)[\"”'’]?\.?$", said) or \
            re.search(r"has (?:informed|submitted to) the Exchange,?\s*(?:about|regarding|that)?\s*(.+)$", said, re.I)
        what = re.sub(r"^press release titled\s*", "", what.group(1) if what else said, flags=re.I).strip(" .'\"“”‘’")
        if what.lower() in ("", "updates", "general updates", "press release"):
            what = subject or "Filing"
        name = _nse_norm(item.get("title"))
        symbol = (re.search(r"/corporate/([^/_]+)_\d{8}", link) or [None, ""])[1] or symbols.get(name, "")
        size = ("in the Nifty 100" if top and (symbol in top or name in top) else
                "in the Nifty 500" if symbol in big or name in big else
                "outside the Nifty 500" if not main or symbol in main or name in main else "a small company, outside the main board")
        rows.append({"key": link, "title": f"{company}: {what[:1].upper()}{what[1:]}"[:300],
                     "detail": f"NSE filing by {company} ({symbol or 'NSE'}, {size}), filed as \"{subject}\". {said}"[:1200],
                     # the XBRL file opens as code in a browser: the link goes to the company's NSE page, whose "Announcements XBRL" tab has it
                     "url": (NSE_QUOTE + symbol if symbol else NSE_FILINGS) if xbrl else link,
                     "date": _nse_day(item.get("published")), "doc": link,
                     **({"general_max": NSE_GENERAL_MAX} if top and size != "in the Nifty 100" else {})})
    # Board_Meetings.xml is not read (2026-11-02): each meeting also comes as an announcement, so it arrived twice
    for item in _nse_feed("Offer_Documents.xml"):
        link, company = (item.get("link") or "").strip(), _nse_company(item.get("title"))
        said = _clean(item.get("summary"))
        kind = re.search(r"has fil+ed (\w+) for its IPO", said)
        if not company or not link or not kind:
            continue
        doc = NSE_IPO_DOC.get(kind.group(1).upper().rsplit("_", 1)[-1], kind.group(1))      # "DP_DRHP" is a DRHP
        rows.append({"key": link, "title": f"{company} IPO: {doc} filed with NSE", "detail": f"NSE offer documents: {said}",
                     "url": link, "date": _nse_day(item.get("published"))})
    if not rows:
        raise RuntimeError("nothing in NSE's announcements (the feed may have moved)")
    return rows


# ---------------------------------------------------------------- CBIC, DIPAM, Income Tax, GSTN (Nov 3)

CBIC_UPDATES = "https://taxinformation.cbic.gov.in/api/cbic-notification-msts/fetchUpdatesByTaxId/"
CBIC_PORTAL = "https://taxinformation.cbic.gov.in/"


def _cbic_reader(tax_id: int):
    """CBIC's Tax Information Portal: the newest notifications and circulars for one tax (GST
    1000001, Customs 1000002, Central Excise 1000003), four at a time, as its "updates" box
    lists them. Its documents open only inside the portal, so each row links to the portal."""
    def read() -> list:
        rows = []
        for doc in _get(CBIC_UPDATES + str(tax_id)).json() or []:
            number, name = _clean(doc.get("notificationNo")), _clean(doc.get("notificationName"))
            kind = _clean(doc.get("updateType")) or "Notification"
            if not (doc.get("id") and (number or name)):
                continue
            rows.append({"key": f"cbic:{doc['id']}", "title": f"{kind} {number}: {name}".strip(" :"),
                         "detail": _clean(doc.get("updateCategory")), "url": CBIC_PORTAL,
                         "date": _day(str(doc.get("updatedDate") or ""), "%d-%b-%Y")})
        if not rows:
            raise RuntimeError("nothing in CBIC's updates (the portal may have changed)")
        return rows
    return read


DIPAM_CIRCULARS = "https://dipam.gov.in/circular"


def dipam_circulars() -> list:
    """DIPAM's circulars and office memoranda: each sits in the page as a "View PDF file about ..."
    button and a PDF viewer, not a link."""
    soup = BeautifulSoup(_get(DIPAM_CIRCULARS).text, "html.parser")
    rows = []
    for button in soup.find_all("a", attrs={"aria-label": re.compile(r"^View PDF file about ")}):
        title = _clean(button["aria-label"][len("View PDF file about "):])
        box = soup.select_one(str(button.get("data-target") or "#none"))
        pdf = box.find("object") if box else None
        row = button.find_parent("tr")
        found = re.search(r"(\d{1,2})(?:st|nd|rd|th)? (\w+),? (\d{4})\s*$", _clean(row.get_text(" ")) if row else "")
        when = _day(" ".join(found.groups()), "%d %B %Y", "%d %b %Y") if found else None
        if title and pdf is not None and pdf.get("data"):
            url = urljoin(DIPAM_CIRCULARS, pdf["data"])
            rows.append({"key": f"dipam:{url}", "title": title, "detail": "", "url": url, "date": when})
    if not rows:
        raise RuntimeError("no circulars on DIPAM's page (it may have changed)")
    return rows


INCOME_TAX_NEWS = "https://www.incometax.gov.in/iec/foportal/latest-news"


def income_tax_news() -> list:
    """The Income Tax Department's "Latest News": each entry is a date, a few sentences (a
    notification, a circular, a deadline extended) and a link to its PDF."""
    soup = BeautifulSoup(_get(INCOME_TAX_NEWS).text, "html.parser")
    block = soup.select_one("#block-views-block-latest-news-view-block-2")
    if block is None:
        raise RuntimeError("no Latest News list on the page (it may have changed)")
    rows = []
    for entry in block.select(".views-row"):
        text = _clean(entry.get_text(" "))
        found = re.match(r"(\d{1,2}-\w{3}-\d{4})\s*", text)
        text = re.sub(r"\s*click here\.?\s*$", "", text[found.end():] if found else text, flags=re.I)
        link = next((a["href"] for a in entry.find_all("a", href=True) if not a["href"].startswith("#")), "")
        if not text:
            continue
        url = urljoin(INCOME_TAX_NEWS, link) if link else INCOME_TAX_NEWS
        title = text if len(text) <= 300 else text[:text.rfind(" ", 0, 300)] + "…"
        rows.append({"key": f"incometax:{url if link else text[:120]}", "title": title, "detail": text if len(text) > 300 else "",
                     "url": url, "date": _day(found.group(1), "%d-%b-%Y") if found else None})
    if not rows:
        raise RuntimeError("nothing in the Income Tax Department's Latest News (the page may have changed)")
    return rows


GST_NEWS = "https://www.gst.gov.in/fomessage/newsupdates"


def gst_advisories() -> list:
    """The GST Network's advisories and news ("News and Updates"), the list its advisories page
    reads; about twenty, newest first."""
    data = _get(GST_NEWS, headers={**HEADERS, "Accept": "application/json"}).json().get("data") or []
    rows = []
    for doc in data:
        title = _clean(doc.get("title"))
        if not (doc.get("id") and title):
            continue
        link = str(doc.get("linkURl") or "").strip()
        url = link if link.startswith("http") else f"https://www.gst.gov.in/newsandupdates/read/{doc['id']}"
        body = _clean(BeautifulSoup(str(doc.get("content") or ""), "html.parser").get_text(" "))
        rows.append({"key": f"gstn:{doc['id']}", "title": title, "detail": body[:1200], "url": url,
                     "date": _day(str(doc.get("date") or ""), "%d/%m/%Y")})
    if not rows:
        raise RuntimeError("nothing in the GST portal's News and Updates (it may have changed)")
    return rows


OFAC_LIST = "https://ofac.treasury.gov/recent-actions/index.json"


def ofac_actions() -> list:
    """The US Treasury's sanctions actions. Since about Dec 19 2026 its page fills its list by script,
    from this file (every action since 2002); the newest PAGE_LINKS are kept. The key is the action's
    address, as it was when the page itself was read."""
    rows, seen = [], set()
    for doc in sorted(_get(OFAC_LIST).json(), key=lambda d: str(d.get("date") or ""), reverse=True):
        title, path = _clean(doc.get("title")), str(doc.get("url") or "").rstrip("/")
        if not title or not re.match(r"/recent-actions/\d{8}", path):
            continue
        url = urljoin(OFAC_LIST, path)
        if url in seen:
            continue
        seen.add(url)
        rows.append({"key": url, "title": title, "detail": "", "url": url, "date": _day(str(doc.get("date") or "")[:10], "%Y-%m-%d")})
        if len(rows) >= PAGE_LINKS:
            break
    if not rows:
        raise RuntimeError("nothing in OFAC's list of recent actions (it may have changed)")
    return rows


# ---------------------------------------------------------------- Delhi-NCR (added 2026-11-18, the user's choice)

CAQM_API = "https://caqm.nic.in/website/api/Home/"
CAQM_PAGE = "https://caqm.nic.in/landingpage/pages/whats-new/latest-updates"


def caqm() -> list:
    """The Commission for Air Quality Management: its news and "Latest updates" (GRAP stages
    invoked and revoked, directions, orders), which its website reads as data. The site opens
    its PDFs by script only, so each row links to the Latest updates page."""
    rows, seen = [], set()
    for name, id_field, title_field, day_field in (("GetAllNews", "newsId", "newsTitleEnglish", "newsPublicationDateString"),
                                                     ("GetAllWhatsNewData", "whatsNewId", "titleenglish", "createdOn")):
        data = _get(CAQM_API + name, headers={**HEADERS, "Accept": "application/json"}).json().get("data") or []
        for doc in data:
            title = _clean(doc.get(title_field))
            if not (doc.get(id_field) and title) or doc[id_field] in seen:
                continue
            seen.add(doc[id_field])
            day = str(doc.get(day_field) or doc.get("lastUpdatedDatetimeString") or "")[:10]
            rows.append({"key": f"caqm:{doc[id_field]}", "title": title, "detail": "", "url": CAQM_PAGE,
                         "date": _day(day, "%d/%m/%Y")})
    if not rows:
        raise RuntimeError("nothing in CAQM's news (the site may have changed)")
    return rows


DELHI_TRAFFIC = "https://traffic.delhipolice.gov.in/"
_PICTURES = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]+")


def delhi_traffic() -> list:
    """Delhi Traffic Police: the advisories and alerts on its home page (road closures, diversions,
    breakdowns), each a headline, a line and a date, linked to its Facebook post."""
    soup = BeautifulSoup(_get(DELHI_TRAFFIC).text, "html.parser")
    rows = []
    for block, label in (("#news-advisory-block", "Advisory"), ("#news-alerts-block", "Alert")):
        for item in soup.select(f"{block} a"):
            head = item.select_one(".news-main-title")
            if head is None:
                continue
            title = _clean(_PICTURES.sub(" ", head.get_text(" ")))
            line = item.select_one(".subline-content")
            when = item.select_one(".news-date")
            if not title:
                continue
            day = _day(when.get_text(" ").strip(), "%d-%b-%Y") if when else None
            # with its date: the same advisory given again on a later day is a new row
            rows.append({"key": f"traffic:{day or ''}:{title[:150]}", "title": f"{label}: {title}",
                         "detail": _clean(_PICTURES.sub(" ", line.get_text(" "))) if line else "",
                         "url": (item.get("href") or "").strip() or DELHI_TRAFFIC, "date": day,
                         # rows first handed over under the key without the date (Nov 18) go in quietly
                         **({"settle": True} if day and day <= dt.date(2026, 11, 18) else {})})
    if not rows:
        raise RuntimeError("no advisories on the Delhi Traffic Police page (it may have changed)")
    return rows


EDUDEL = "https://edudel.nic.in/mis/misadmin/frmCircular.aspx"
EDUDEL_SKIP = re.compile(r"^(Memorandum|Corrigendum)\b|Offer of Appointment|Appointment Order|Posting ID|"
                         r"Transfer|Promotion|Seniority|Pay Fixation|Vigilance clearance|Tender", re.I)


def edudel_circulars() -> list:
    """The Delhi government's Directorate of Education: its circulars (school closures, GRAP
    measures in schools, exams). The links carry a code that changes on every visit, so each
    circular is known by its title; appointment and transfer orders are left out."""
    soup = BeautifulSoup(_get(EDUDEL).text, "html.parser")
    rows, seen = [], set()
    for link in soup.find_all("a", href=re.compile(r"frmCircular_pdf_File\.aspx")):
        text = _clean(link.get_text(" "))
        found = re.search(r"\s*\(File Type[^)]*?Upload Date\s*-\s*(\d{1,2}-\d{1,2}-\d{4})\)?\s*$", text)
        title = text[:found.start()] if found else text
        if len(title) < 15 or title in seen or EDUDEL_SKIP.search(title):
            continue
        seen.add(title)
        rows.append({"key": f"edudel:{title[:200]}", "title": title, "detail": "", "url": urljoin(EDUDEL, link["href"]),
                     "date": _day(found.group(1), "%d-%m-%Y") if found else None})
    if not rows:
        raise RuntimeError("no circulars on the Directorate of Education's page (it may have changed)")
    return rows


NDMC_NOTICES = "https://www.ndmc.gov.in/public_notices_new.aspx"


def ndmc_notices() -> list:
    """The New Delhi Municipal Council's public notices: department, notice number, date and
    subject. The page opens each notice by script only, so rows link to the list."""
    soup = BeautifulSoup(_get(NDMC_NOTICES).text, "html.parser")
    rows, seen = [], set()
    for tr in soup.find_all("tr"):
        cells = [_clean(td.get_text(" ")) for td in tr.find_all("td")]
        if len(cells) < 4 or not cells[3]:
            continue
        department, number, day, subject = cells[:4]
        key = f"ndmc:{number}:{subject[:120]}"
        if key in seen:                         # the same notice is listed twice at times
            continue
        seen.add(key)
        rows.append({"key": key, "title": f"{subject[:1].upper()}{subject[1:].lower()} ({department.title()})",
                     "detail": f"Notice {number}", "url": NDMC_NOTICES, "date": _day(day, "%d-%b-%Y")})
    if not rows:
        raise RuntimeError("no notices on NDMC's page (it may have changed)")
    return rows


# ---------------------------------------------------------------- Kerala and CPCB (rebuilt sites, Dec 6 2026)

# Kerala's PRD moved its press releases to pressrelease.kerala.gov.in (its old RSS feed is gone). Each release's
# link is encrypted afresh on every visit, so a release is known by its press note number ("PNX 5114/2026") or,
# without one, by its date and words.
KERALA_PR = "https://pressrelease.kerala.gov.in/statewide"
ML_MONTHS = {"ജനുവരി": 1, "ഫെബ്രുവരി": 2, "മാർച്ച്": 3, "ഏപ്രിൽ": 4, "മേയ്": 5, "മെയ്": 5, "ജൂൺ": 6, "ജൂലൈ": 7,
             "ഓഗസ്റ്റ്": 8, "ആഗസ്റ്റ്": 8, "സെപ്റ്റംബർ": 9, "ഒക്ടോബർ": 10, "നവംബർ": 11, "ഡിസംബർ": 12}


def kerala_prd() -> list:
    rows, seen = [], set()
    for page in (1, 2):
        url = KERALA_PR + (f"?page={page}" if page > 1 else "")
        try:
            html = _get(url, timeout=20).text
        except requests.RequestException:
            # the site often doesn't answer GitHub's machines in time (Dec 6): the relay reads it instead
            response = requests.get(RELAY, params={"u": url}, headers=HEADERS, timeout=70)
            response.raise_for_status()
            html = response.text
        soup = BeautifulSoup(html, "html.parser")
        for card in soup.select("div.card-body"):
            link = card.find("a", href=re.compile(r"/samsthnathalalist/"))
            head = card.find("h2")
            if not link or not head:
                continue
            title = _clean(head.get_text(" "))
            text = _clean(card.find("p").get_text(" ")) if card.find("p") else ""
            bits = [_clean(x.get_text(" ")) for x in card.select("div.col-auto span, div.col-auto small")]
            when = None
            if len(bits) >= 3 and bits[0].isdigit() and bits[1] in ML_MONTHS and bits[2].isdigit():
                try:
                    when = dt.date(int(bits[2]), ML_MONTHS[bits[1]], int(bits[0]))
                except ValueError:
                    when = None
            number = re.search(r"\d{3,6}\s*/\s*20\d\d", text)
            key = "kerala:" + (re.sub(r"\s", "", number.group(0)) if number else
                               hashlib.sha1(f"{when}|{title}|{text[:120]}".encode()).hexdigest()[:16])
            if not title or key in seen:
                continue
            seen.add(key)
            badge = card.select_one("span.badge")
            rows.append({"key": key, "title": title, "detail": " | ".join(x for x in (_clean(badge.get_text(" ")) if badge else "", text) if x)[:1200],
                         "url": urljoin(KERALA_PR, link["href"]), "date": when})
    if not rows:
        raise RuntimeError("no releases on pressrelease.kerala.gov.in (the site may have changed)")
    return rows


# Two cricket news sites, for one reporter only (the website's ONLY_FOR; added 2026-12-08). Each story
# is known by its number: both sites change a story's headline, and with it the address.
CRICINFO_FEED = "https://www.espncricinfo.com/rss/content/story/feeds/0.xml"
CRICBUZZ_NEWS = "https://www.cricbuzz.com/cricket-news"


ICC_NEWS = ("https://news.google.com/rss/search?q=site%3Aicc-cricket.com%2Fmedia-releases+when%3A30d"
            "&hl=en-IN&gl=IN&ceid=IN%3Aen")


def icc_releases() -> list:
    """ICC's media releases, from Google News's list of them: ICC's own site refuses our reader
    since 2026-12-08, and is left alone. The key is the title, since Google's links are long codes."""
    rows = []
    for item in feedparser.parse(_get(ICC_NEWS).content).entries:
        title = re.sub(r"\s+-\s+ICC$", "", _clean(item.get("title")))
        key = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        if len(key) < 15 or not item.get("link"):
            continue
        rows.append({"key": f"release|{key}"[:250], "title": title, "detail": "", "url": item["link"],
                     "date": _when(item.get("published_parsed"))})
    if not rows:
        raise RuntimeError("Google News lists no ICC releases")
    return rows


def cricinfo() -> list:
    rows, parsed = [], feedparser.parse(_get(CRICINFO_FEED).content)
    for item in parsed.entries[:MORE_ROWS]:
        number, title = re.search(r"/story/(?:[\w-]*-)?(\d{5,})", item.get("link") or ""), _clean(item.get("title"))
        if number and title:
            rows.append({"key": f"cricinfo:{number.group(1)}", "title": title, "detail": _clean(item.get("summary"))[:600],
                         "url": item["link"].split("?")[0], "date": _when(item.get("published_parsed"))})
    if not rows:
        raise RuntimeError("no stories in ESPNcricinfo's feed (it may have moved)")
    return rows


def cricbuzz() -> list:
    """The list as the page shows it: the headline's link, the line of what it is ("News • Farewell")
    above it and the intro below. The page gives no date, only "6h ago"."""
    rows, seen, links = [], set(), []
    for page in (CRICBUZZ_NEWS, CRICBUZZ_NEWS + "/latest-news"):      # ten stories each; the second has no match reports
        links += BeautifulSoup(_get(page).text, "html.parser").find_all("a", href=re.compile(r"^/cricket-news/\d+/"))
    for link in links:
        title, number = _clean(link.get_text(" ")), link["href"].split("/")[2]
        if not title or number in seen:
            continue                                                  # the picture's link comes first, with no text
        seen.add(number)
        kind, intro = link.find_previous_sibling("span"), link.find_next_sibling("p")
        rows.append({"key": f"cricbuzz:{number}", "title": title, "url": urljoin(CRICBUZZ_NEWS, link["href"]), "date": None,
                     "detail": ". ".join(x for x in (_clean(intro.get_text(" ")) if intro else "",
                                                     _clean(kind.get_text(" ")) if kind else "") if x)[:600]})
    if not rows:
        raise RuntimeError("no stories on cricbuzz.com/cricket-news (the page may have changed)")
    return rows


# CPCB's site was rebuilt around Dec 2 2026 (no more openpdffile links): its "Latest@CPCB" list comes from the site's
# own data, each item's file named by a stable code.
CPCB_LATEST = "https://cpcb.gov.in/backend/api/latest-cpcb/fetch"
CPCB_FILE = "https://cpcb.gov.in/backend/api/public-files?code="


def cpcb_latest() -> list:
    rows = []
    for item in (_get(CPCB_LATEST, params={"limit": 30}).json().get("data") or []):
        code = item.get("file_path_en") or item.get("file_path_hi")
        title = _clean(item.get("title") or item.get("title_hi"))
        if not title:
            continue
        division = _clean((item.get("division") or {}).get("title"))
        rows.append({"key": "cpcb:" + (code or hashlib.sha1(title.encode()).hexdigest()[:16]), "title": title,
                     "detail": division, "url": (CPCB_FILE + code) if code else "https://cpcb.gov.in/",
                     "date": _day(str(item.get("publish_date") or "")[:10], "%Y-%m-%d")})
    if not rows:
        raise RuntimeError("nothing in CPCB's Latest list (the site may have changed)")
    return rows


# ---------------------------------------------------------------- Starlink (added 2026-12-04)
#
# The user, Dec 4: a reporter found a story in Starlink's Help Centre FAQ, so its changes are
# watched, with its Updates page. Both pages are built in the browser; what they show comes from
#   starlink_faq      the Help Centre's own data (content-tree): every article with its text, for
#                     the US, the UK and India together (India's list is a part of the others).
#                     Each article's sentences are kept in state.json ("starlink_faq"), so a row
#                     says what an answer now says and no longer says. A new or removed article
#                     is a row too. A change is handed over again for a day, in case a hand-off fails.
#   starlink_updates  the Updates page's own code: each update's headline, date and text.

STARLINK_TREE = "https://starlink.com/api/support/v1/content-tree"
STARLINK_SITE = "https://starlink.com"
STATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state.json")
STARLINK_RETRY_H = 24
DRY_RUN = False             # set by run(): a dry run reads but never writes state.json


def _starlink_articles() -> dict:
    found = {}

    def walk(nodes, path):
        for node in nodes or []:
            name = _clean(node.get("name"))
            if node.get("type") == 1 and node.get("referenceId"):
                found.setdefault(str(node["referenceId"]), {"q": name, "in": " > ".join(path), "body": node.get("body") or ""})
            walk(node.get("children"), path + [name])

    # India first: where an article's Indian text differs, that is the one watched (Dec 4)
    for country in ("IN", "US", "GB"):
        data = _get(STARLINK_TREE, params={"useCache": "true", "includeArticleBody": "true", "countryCode": country}).json()
        walk(data.get("content"), [])
    if len(found) < 100:
        raise RuntimeError(f"only {len(found)} Help Centre articles (the feed may have changed)")
    return found


def _sentences(body: str) -> list:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", body or "")          # pictures
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)             # a link: its words
    out = []
    for line in re.split(r"\n+", text):
        line = _clean(re.sub(r"[*_`|]+", " ", re.sub(r"^[#>*\-+\s]+", "", line)))
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“'(])", line):
            part = part.strip()
            if len(part) > 2 and part not in out:
                out.append(part)
    return out


def starlink_faq() -> list:
    now = dt.datetime.now(IST)
    articles = _starlink_articles()
    with open(STATE_PATH) as handle:
        state = json.load(handle)
    memory = state.get("starlink_faq") or {}
    before = memory.get("articles")
    pending = [p for p in memory.get("pending") or [] if p.get("until", "") > now.isoformat()]
    link = lambda ref: f"{STARLINK_SITE}/support/article/{ref}"
    quote = lambda lines: " ".join(f"“{x}”" for x in lines)
    fresh, kept = [], {}
    missing = {k: v for k, v in (memory.get("missing") or {}).items() if before and k in before}
    if before is not None:
        for ref, art in articles.items():
            said, old = _sentences(art["body"]), before.get(ref)
            where = f"In {art['in']}. " if art["in"] else ""
            if old is None:
                fresh.append((ref, f"New Starlink Help Centre article: {art['q']}", where + " ".join(said), link(ref)))
                continue
            added = [x for x in said if x not in old["s"]]
            gone = [x for x in old["s"] if x not in said]
            if added or gone:
                detail = " | ".join(x for x in (added and "Now says: " + quote(added), gone and "No longer says: " + quote(gone)) if x)
                fresh.append((ref, f"Starlink changed a Help Centre answer: {art['q']}", where + detail, link(ref)))
            elif old.get("q") != art["q"]:
                fresh.append((ref, f"Starlink renamed a Help Centre article: {art['q']}", f"Was: “{old.get('q')}”", link(ref)))
        # an article missing from one reading only is not reported: it must be gone two runs running
        for ref, old in before.items():
            if ref not in articles:
                if missing.get(ref, 0) + 1 >= 2:
                    fresh.append((ref, f"Starlink took down a Help Centre article: {old.get('q')}", "It said: " + quote(old["s"]), f"{STARLINK_SITE}/support"))
                    missing.pop(ref, None)
                else:
                    missing[ref] = missing.get(ref, 0) + 1
                    kept[ref] = old
    until = (now + dt.timedelta(hours=STARLINK_RETRY_H)).isoformat()
    for ref, title, detail, url in fresh:
        key = "starlink-faq:" + hashlib.sha1(f"{ref}|{title}|{detail}".encode()).hexdigest()[:16]
        pending.append({"key": key, "title": title, "detail": detail[:1500], "url": url, "date": now.date().isoformat(), "until": until})
    if not DRY_RUN:
        remembered = {ref: {"q": a["q"], "s": _sentences(a["body"])} for ref, a in articles.items()}
        state["starlink_faq"] = {"articles": {**kept, **remembered}, "missing": {k: v for k, v in missing.items() if k in kept},
                                 "pending": pending, "at": now.isoformat()}
        with open(STATE_PATH, "w") as handle:
            handle.write(json.dumps(state, indent=2, sort_keys=True) + "\n")
    # The first row says what is watched: the website takes a source's first list quietly, and a
    # run with no change still lists something.
    rows = [{"key": "starlink-faq:watching", "title": f"Starlink Help Centre: {len(articles)} articles watched for changes",
             "detail": "", "url": f"{STARLINK_SITE}/support", "date": None}]
    rows += [{**{k: p[k] for k in ("key", "title", "detail", "url")}, "date": dt.date.fromisoformat(p["date"])} for p in pending]
    return rows


def starlink_updates() -> list:
    page = _get(f"{STARLINK_SITE}/updates").text
    found = re.search(r"/assets-new/manifest-[\w-]+\.js", page)
    if not found:
        raise RuntimeError("the Updates page names no route list (the site may have changed)")
    routes = _get(STARLINK_SITE + found.group(0)).text
    found = re.search(r'"\.\./src/app/\(marketing\)/updates/page":\{[^}]*?"module":"([^"]+)"', routes)
    if not found:
        raise RuntimeError("the Updates page's code is not in the route list (the site may have changed)")
    code = _get(STARLINK_SITE + found.group(1)).text
    rows = []
    for m in re.finditer(r"marketing\.updates\.(update\d+)\.headline`,`((?:[^`\\]|\\.)*)`", code):
        end = code.find(".headline`", m.end())
        block = code[m.end():end if end > 0 else m.end() + 8000]
        when = re.search(r"`([A-Z][a-z]+ \d{1,2}, \d{4})`", block[:500])
        text = " ".join(_clean(x) for x in re.findall(r"`([^`$]{60,})`", block))
        rows.append({"key": f"starlink-update:{m.group(1)}", "title": _clean(m.group(2).replace("\\'", "'")), "detail": text[:1200],
                     "url": f"{STARLINK_SITE}/updates", "date": _day(when.group(1), "%B %d, %Y") if when else None})
    if not rows:
        raise RuntimeError("no updates found in the Updates page's code (the site may have changed)")
    return rows


# Civis (added 2026-12-14): draft bills, rules and papers the central government, regulators and the
# states have put out for suggestions, in one list. Read from the data the site's own pages use; robots.txt allows it.
CIVIS_API = "https://api.civis.vote/graphql"
CIVIS_QUERY = """{consultationList(perPage: 100, page: 1, statusFilter: "published", sort: response_deadline, sortDirection: desc)
  {data {id title responseDeadline publishedAt url department {name level}}}}"""
# the site files some central bodies under the states (the National Medical Commission, CAQM, the DG Shipping)
CIVIS_CENTRAL = re.compile(r"\b(?:Ministry|National|Central|Lok ?Sabha|Rajya ?Sabha|Directorate General|Commission for Air Quality)\b|\bof India\b", re.I)
CIVIS_STATE = re.compile(r"\bGovernment of (?!India\b)|\bState\b|\bUnion Territory\b|\bUT\b|Municipal", re.I)


def _civis(central: bool):
    def read() -> list:
        answer = requests.post(CIVIS_API, json={"query": CIVIS_QUERY}, headers=HEADERS, timeout=40)
        answer.raise_for_status()
        data = ((answer.json().get("data") or {}).get("consultationList") or {}).get("data") or []
        if not data:
            raise RuntimeError("no open consultations in Civis's list (the site may have changed)")
        rows = []
        for doc in data:
            title, dept = _clean(doc.get("title")), doc.get("department") or {}
            body = _clean(dept.get("name")) or "not named"
            is_central = not CIVIS_STATE.search(body) and (dept.get("level") == "national" or bool(CIVIS_CENTRAL.search(body)))
            if not (doc.get("id") and title) or is_central != central:
                continue
            stamp = lambda v: dt.datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(IST).date() if v else None
            out, end = stamp(doc.get("publishedAt")), stamp(doc.get("responseDeadline"))
            detail = f"{'CENTRAL' if central else 'STATE OR LOCAL'} draft, open for public suggestions. Issued by: {body}."
            if end:
                detail += f" Suggestions until {end:%b} {end.day}, {end.year}."
            rows.append({"key": f"civis:{doc['id']}", "title": title, "detail": detail, "date": out,
                         "url": f"https://www.civis.vote/consultations/{doc['id']}/read",
                         **({"doc": doc["url"]} if str(doc.get("url") or "").lower().split("?")[0].endswith(".pdf") else {})})
        return rows
    return read


# The Supreme Court's own press releases (added 2026-12-24, the user's choice). They are listed twice:
# on their own page, and in a box on the home page. Both are read, because the two do not always agree:
# on Dec 24 2026 a release put up that day left the page while the home page still had it, and an older
# one moved up in its place. So each release the website does not have yet is opened once, for its date
# (an old one goes in quietly, run()) and its text (read by the AI, and shown under the title).
SCI = "https://www.sci.gov.in/"
SCI_PRESS = "Supreme Court press releases"          # the source's name in watchlist.yml


def _sci_release(url: str) -> tuple:
    """(date, text) from a release's own page; the text is empty when the release is only a scan."""
    soup = BeautifulSoup(_get(url).text, "html.parser")
    page = soup.select_one("#row-content")
    if page is None:
        raise RuntimeError("no release on its page (the site may have changed)")
    when = re.search(r"Publish Date:\s*([A-Z][a-z]+ \d{1,2}, \d{4})", _clean(page.get_text(" ")))
    for part in page.select("h1, .meta-info, script, style, a.btn"):
        part.decompose()
    text = re.sub(r"^(?:SUPREME COURT OF INDIA\s*)?(?:PRESS RELEASE\s*)?", "", _clean(page.get_text(" ")), flags=re.I)
    return (_day(when.group(1), "%B %d, %Y") if when else None), text[:1500]


def sci_press() -> list:
    rows, seen, failed = [], set(), []
    for where, links in ((SCI, lambda s: [a for more in s.select('.gen-list a[href$="/press-release/"]')
                                          for a in more.find_parent(class_="gen-list").select("li a[href]")]),
                         (SCI + "press-release/", lambda s: s.select(".news-style-1 .awardContent h2 a[href]"))):
        try:
            found = links(BeautifulSoup(_get(where).text, "html.parser"))
        except Exception as exc:                                      # noqa: BLE001
            failed.append(str(exc)[:100])
            continue
        if not found:
            failed.append(f"no releases on {where}")
        for place, link in enumerate(found):
            url = urljoin(SCI, link["href"].strip())
            title = _clean(link.get_text(" "))
            short = re.sub(r"^Press Release\s*[:\u2013-]\s*", "", title, flags=re.I)
            if not title or url in seen or not url.startswith(SCI):
                continue
            seen.add(url)
            rows.append({"key": url, "title": short if len(short) >= 20 else title, "detail": "", "url": url,
                         "date": None, "place": place})
    if not rows:
        raise RuntimeError("; ".join(failed) or "no press releases (the site may have changed)")
    ids = {f"site:{SCI_PRESS}|{r['key']}"[:300]: r for r in rows}
    have = (website.known(list(ids), []) or {}).get("known") or set()
    for key, row in ids.items():
        if key in have:
            continue
        try:
            row["date"], row["detail"] = _sci_release(row["url"])
        except Exception as exc:                                      # noqa: BLE001
            print(f"  ! {row['title'][:60]}: could not open it ({str(exc)[:80]})")
        for lead in (row["title"], _clean(row["title"]).upper()):       # the release opens with its own headline
            if row["detail"].startswith(lead):
                row["detail"] = row["detail"][len(lead):].strip()
        # no date to go by: only the top of a list can be new, anything lower has moved up from the next page
        if row["date"] is None and row["place"] >= 3:
            row["settle"] = True
    return rows


# NCPCR, the child rights commission: everything under What's New (added 2026-12-28, the user's choice).
# One table: title, date, link. Titles repeat (the same vacancy again), links repeat (several entries lead
# to its suggestions page) and the order is loose, so an entry is told by its date and title together.
NCPCR = "https://www.ncpcr.gov.in/public/whats-new"


def ncpcr_whats_new() -> list:
    soup = BeautifulSoup(_get(NCPCR).text, "html.parser")
    rows, met = [], {}
    for tr in soup.select("table tr"):
        cells = tr.find_all("td")
        link = cells[1].find("a", href=True) if len(cells) >= 3 else None
        if link is None:
            continue
        for part in link.select(".sr-only"):
            part.decompose()
        title, day = _clean(link.get_text(" ")), _day(_clean(cells[2].get_text(" ")), "%d-%m-%Y")
        if not title:
            continue
        size = re.search(r"\d[\d.]* ?[KM]B", _clean(cells[3].get_text(" "))) if len(cells) > 3 else None
        url = quote(urljoin(NCPCR, link["href"].strip()), safe=":/?=&%#+,;@()'!*~")
        # the same title on the same day with another link is another entry; with the same link, the same one listed twice
        links = met.setdefault((day, title.lower()), [])
        if url in links:
            continue
        links.append(url)
        name = hashlib.sha1(title.lower().encode()).hexdigest()[:16]
        rows.append({"key": f"ncpcr:{day or ''}:{name}" + (f":{len(links)}" if len(links) > 1 else ""), "title": title,
                     "detail": ". ".join(x for x in (f"Dated {day:%b} {day.day}, {day.year}" if day else "",
                                                     f"PDF, {size.group(0)}" if size else "") if x),
                     "url": url, "date": day})
    if not rows:
        raise RuntimeError("nothing in NCPCR's What's New (the site may have changed)")
    return rows


HOME_READERS = {"ofac_actions": ofac_actions, "civis_central": _civis(True), "civis_states": _civis(False), "eci": eci, "ncb": ncb, "lokpal": lokpal, "nse_filings": nse_filings, "mp_news": mp_news, "upsc": upsc_updates, "dgca_traffic": dgca_traffic, "dp_standing": dp_standing, "dp_circulars": dp_circulars,
                "dp_notifications": dp_notifications, "dp_gazette": dp_gazette, "dp_press": dp_press, "dp_whatsnew": dp_whatsnew,
                "cbic_gst": _cbic_reader(1000001), "cbic_customs": _cbic_reader(1000002), "cbic_excise": _cbic_reader(1000003),
                "dipam_circulars": dipam_circulars, "starlink_faq": starlink_faq, "kerala_prd": kerala_prd, "cpcb_latest": cpcb_latest, "starlink_updates": starlink_updates, "income_tax_news": income_tax_news, "gst_advisories": gst_advisories,
                "icc_releases": icc_releases,
                "sci_press": sci_press,
                "ncpcr_whats_new": ncpcr_whats_new,
                "ncert": ncert.ncert,            # tracker/ncert.py: the whole site, not one page
    "cricinfo": cricinfo, "cricbuzz": cricbuzz,
                "caqm": caqm, "delhi_traffic": delhi_traffic, "edudel_circulars": edudel_circulars, "ndmc_notices": ndmc_notices,
                **{name: _dot_reader(cat) for name, cat in DOT_TABS.items()}}


# ---------------------------------------------------------------- WHO

WHO_DON = "https://www.who.int/api/news/diseaseoutbreaknews"


def who_outbreaks() -> list:
    data = _get(WHO_DON, params={"$top": 20, "$orderby": "PublicationDate desc"}).json()
    rows = []
    for item in data.get("value") or []:
        title = _clean(item.get("OverrideTitle") if item.get("UseOverrideTitle") else item.get("Title"))
        name = item.get("UrlName") or ""
        if not title or not name:
            continue
        rows.append({"key": f"who-don:{name}", "title": title, "detail": _clean(item.get("Summary"))[:1200],
                     "url": f"https://www.who.int/emergencies/disease-outbreak-news/item/{name}",
                     "date": _day(str(item.get("PublicationDate") or "")[:10], "%Y-%m-%d")})
    if not rows:
        raise RuntimeError("nothing in WHO's Disease Outbreak News (the address may have changed)")
    return rows


# ---------------------------------------------------------------- the step

# name in watchlist.yml -> (reader, source on the website, list within it)
READERS = {
    "dgca_comments": (dgca_comments, "DGCA", "Draft rules for comment"),
    "dgca_traffic": (dgca_traffic, "DGCA", "Air traffic by city pair"),   # new name 2026-10-12: its first list goes in quietly
    "dgca_schedules": (dgca_schedules, "DGCA", "Airline schedules"),
    "dgca_circulars": (dgca_circulars, "DGCA", "Circulars"),
    "dgca_notices": (dgca_notices, "DGCA", "Public notices"),
    "aaib": (aaib, "AAIB", "What's new"),
    "mca_whats_new": (mca_whats_new, "MCA", "What's new"),
    "mca_updates": (mca_updates, "MCA", "Important updates"),
    "cci_whats_new": (cci_whats_new, "CCI What's new", ""),
    "ibbi": (ibbi, "IBBI", "What's new"),
    "who_outbreaks": (who_outbreaks, "WHO outbreak news", ""),
}


def run(dry_run: bool = False) -> int:
    global DRY_RUN
    DRY_RUN = ncert.DRY_RUN = dry_run
    judge.STOP_AT = time.monotonic() + AI_UNTIL
    home = os.environ.get("WATCH_HOME") == "1"          # the Mac's copy (run-watch.sh)
    names = [] if home else website._cfg().get("pages") or []
    # GitHub stands in for the Mac when it has gone quiet (relay.py): the Mac's pages are read
    # through the relay in Mumbai. The website already knows which rows it has, so nothing is
    # handed over or judged twice.
    standing_in = False
    if not home and relay.configured():
        try:
            standing_in, why = relay.mac_is_quiet()
            print(f"The Mac's pages: {'read here through the relay' if standing_in else 'left to the Mac'} ({why}).")
        except Exception as exc:                                      # noqa: BLE001
            print(f"The Mac's pages: left to the Mac (relay not reachable: {str(exc)[:80]})")
    if dry_run and not home and os.environ.get("RELAY_STAND_IN_TEST") == "1":
        standing_in = True
        print("The Mac's pages: read here through the relay (trial)")
    relay.ACTIVE = standing_in
    more = [m for m in website._cfg().get("more") or []
            if m.get("source") and (m.get("url") or m.get("feed") or m.get("reader"))
            and (bool(m.get("home_only")) == home
                 or (standing_in and m.get("home_only") and m.get("reader") not in relay.MAC_ONLY_READERS))]
    if not website.enabled() or not (names or more):
        print("No website-only pages to read (\"site:\" in watchlist.yml).")
        return 0
    print("Reading the pages kept for the website only...")
    old = dt.datetime.now(IST).date() - dt.timedelta(days=MAX_AGE_DAYS)
    items, failed, catalogue, status = [], [], set(), []
    # "site: ai_pages": named pages whose rows the AI scores, like "ai: true" below (MCA and
    # IBBI, the user's choice 2026-10-11); remove a name to have every row count again
    ai_pages = set(website._cfg().get("ai_pages") or [])
    screened = []
    for name in names:
        if name not in READERS:
            print(f"  ! {name}: not a page this step knows")
            continue
        read, source, sub = READERS[name]
        label = f"{source} {sub}".strip()
        grp = "official" if name in ai_pages else "watch"
        catalogue.add((grp, source, sub) if sub else (grp, source))
        try:
            rows = read()
        except Exception as exc:                                      # noqa: BLE001
            print(f"  ! {label} failed: {str(exc)[:160]}")
            failed.append(label)
            status.append((label, source, exc, grp))
            continue
        status.append((label, source, None, grp))
        print(f"  {label}: {len(rows)} row(s)" + ("  [AI]" if grp == "official" else ""))
        for row in rows:
            # a scored page gets ids of its own, so its first list goes in (quietly) at once
            (screened if grp == "official" else items).append({"id": f"site:{'ai:' if grp == 'official' else ''}{row['key']}"[:300], "grp": grp, "source": source, "sub": sub,
                          "title": row["title"][:500], "body": row.get("detail", "")[:1500], "url": row.get("url", ""),
                          "issued": f"{row['date']:%b} {row['date'].day}, {row['date'].year}" if row.get("date") else "",
                          "date": row["date"].isoformat() if row.get("date") else "",
                          "quiet": bool(row.get("settle") or (row.get("date") and row["date"] < old)),
                          **({"settle": True} if row.get("settle") else {})})
        if dry_run:
            for row in rows[:3]:
                print(f"      {row.get('date') or ''} {row['title'][:90]}  {row.get('url', '')[:80]}")
    # "site: more:" -- read several at once, as the desks do
    from . import parallel                                            # noqa: PLC0415
    jobs = [(_more_label(m), lambda m=m: read_more(m)) for m in more]
    for m, (label, found, exc) in zip(more, parallel.run(jobs)):
        grp = m.get("group") or ("official" if m.get("ai") else "watch")
        reader = HOME_READERS.get(m.get("reader"))
        for name in getattr(reader, "lists", None) or [m.get("sub")]:
            catalogue.add((grp, m["source"], name) if name else (grp, m["source"]))
        status.append((label, m["source"], exc or (RuntimeError(found.warning) if getattr(found, "warning", "") else None), grp))
        if exc is not None:
            print(f"  ! {label} failed: {str(exc)[:160]}")
            failed.append(label)
            continue
        print(f"  {label}: {len(found)} row(s)" + ("  [AI]" if m.get("ai") else ""))
        if getattr(found, "warning", ""):
            print(f"  ! {label}: {found.warning}")
        for row in found:
            if not row.get("news") and _settles(m, row):        # "news": the reader knows that the website has the older ones
                row["settle"] = True
            # "new_ids": a source moved from every-row to AI scoring takes ids of its own, so its
            # list goes in afresh (quietly) under the scored source
            item = {"id": f"site:{'ai:' if m.get('new_ids') else ''}{m['source']}|{row['key']}"[:300], "grp": grp, "source": m["source"], "sub": row.get("sub") or m.get("sub") or "",
                    "title": row["title"][:500], "body": row.get("detail", "")[:getattr(reader, "body", 1500)], "url": row.get("url", ""),
                    "issued": f"{row['date']:%b} {row['date'].day}, {row['date'].year}" if row.get("date") else "",
                    "date": row["date"].isoformat() if row.get("date") else "",
                    "quiet": bool(row.get("settle") or (row.get("date") and row["date"] < old and not m.get("any_date"))),
                    **({"settle": True} if row.get("settle") else {}), **({"doc": row["doc"]} if row.get("doc") else {}),
                    **({k: m[k] for k in ("rubric", "apart", "soon") if m.get(k)}),
                    **({"general_max": row["general_max"]} if "general_max" in row else {})}
            (screened if m.get("ai") else items).append(item)
        if dry_run:
            for row in found[:3]:
                print(f"      {row.get('date') or ''} {row['title'][:90]}  {row.get('url', '')[:80]}")
    # each source's reading, for the "last read" line beside it on the website
    by_group: dict = {}
    for entry in status:
        label, source, exc, grp = entry if len(entry) == 4 else (*entry, "watch")
        by_group.setdefault(grp, []).append((source, exc))
    report = [st for grp, results in by_group.items() for st in website.status(grp, results, lambda n: n)]
    if website.send("site", items, sources=sorted(catalogue), failed=failed, all_listed=True, dry_run=dry_run,
                    status=report):
        for m in more:
            getattr(HOME_READERS.get(m.get("reader")), "handed_over", lambda: None)()
    judged = _screen(screened, dry_run)
    if judged:
        # the national bureau's view: "for a beat reporter"
        website.send("site", judged, view="bureau", all_listed=True, dry_run=dry_run)
    if not home:
        fill_general(dry_run)
    return 0


def try_sites(names: str) -> int:
    """Reads the named "site: more:" sources once and prints what came back; nothing is handed
    over. For new sources, to see whether a site answers GitHub's servers (rescore.yml)."""
    ncert.DRY_RUN = True            # its memory is only for readings that are handed over
    wanted = {n.strip().lower() for n in names.split(",") if n.strip()}
    found = [m for m in website._cfg().get("more") or [] if m["source"].lower() in wanted or _more_label(m).lower() in wanted]
    for m in found:
        try:
            rows = read_more(m)
            print(f"{_more_label(m)}: {len(rows)} row(s)")
            for row in rows[:3]:
                print(f"    {row.get('date') or ''} {row['title'][:90]}  {row.get('url', '')[:80]}")
        except Exception as exc:                                      # noqa: BLE001
            print(f"{_more_label(m)}: FAILED {type(exc).__name__}: {str(exc)[:200]}")
    return 0


def main() -> int:
    if "--try" in sys.argv:
        return try_sites(sys.argv[sys.argv.index("--try") + 1])
    return run(dry_run="--dry-run" in sys.argv)


if __name__ == "__main__":
    sys.exit(main())
