"""Watches government pages where every change matters.

This is deliberately NOT the news pipeline. The news tracker reads dozens of
sources, throws most of it away, and asks an AI whether what is left is worth
your attention. These pages are the opposite case: they are hand-picked, they
move rarely, and when they move it is always worth knowing. So nothing here is
scored, nothing is filtered, and no AI request is made -- if a page gained a
row, you get told.

Three kinds of watching, because the pages behave in three ways:

  uploads   A list page that gains rows. Each row is remembered by its own
            identifier, so the same order is never reported twice even though
            it stays on the page for a week.
  gazette   Same idea, but the e-Gazette needs a session opened first and
            lists every ministry together, so rows are filtered by ministry.
  pages     A page whose content is expected to stay identical for weeks.
            Its text is fingerprinted; when the fingerprint moves, the
            actual lines that were added or removed are reported.

Alerts go to their own recipient list (WATCH_MAIL_TO), not to the news list.

    python -m tracker.watch            # normal
    python -m tracker.watch --dry-run  # show what it would send, send nothing
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import os
import hashlib
import html
import json
import pathlib
import re
import sys
import tempfile
import time
from urllib.parse import quote, urljoin
from dataclasses import dataclass, field, replace

import requests
import urllib3
import yaml
from bs4 import BeautifulSoup

from . import email_out, relay, sansad, source_health, tls, website

ROOT = pathlib.Path(__file__).resolve().parent.parent
WATCHLIST = ROOT / "watchlist.yml"
STATE = ROOT / "state.json"

RECIPIENT_ENV = "WATCH_MAIL_TO"

# Some sites refuse hosting networks outright -- they answer a home broadband
# connection and reset the connection from any data centre, in any country.
# DoPT is one of them, proven: an Indian data centre in Mumbai is reset just
# as GitHub's runners are, while the same machine reaches e-Gazette and ED
# normally. Those sources are marked "home_only: true" in the watchlist and
# read by a copy running on a home machine, which sets WATCH_HOME=1.
#
# The two halves never overlap, so they cannot send the same alert twice:
# a run with WATCH_HOME=1 reads ONLY the home-only sources, and a run
# without it reads only the others.
HOME_ENV = "WATCH_HOME"

# The other way to reach a site that only answers consumer connections: send
# the request through one. A residential proxy exits through a real broadband
# or mobile line, so the site sees an ordinary reader. Set WATCH_PROXY to the
# provider's endpoint (http://user:pass@host:port) and the blocked sources
# move back onto the server, checked as often as the server runs.
#
# Only the hosts that actually need it are routed this way -- these services
# charge by the gigabyte, and everything else here is reachable directly.
PROXY_ENV = "WATCH_PROXY"
PROXIED_HOSTS = ("doptcirculars.nic.in", "dopt.gov.in")


def _proxies(url: str) -> dict:
    endpoint = os.environ.get(PROXY_ENV, "").strip()
    if endpoint and any(host in url for host in PROXIED_HOSTS):
        return {"http": endpoint, "https": endpoint}
    return {}

BROWSER = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
TIMEOUT = 30

# These government servers drop connections, return 500s and time out on a
# regular basis, for seconds at a time, with nothing wrong at our end. One
# failed attempt means nothing; three in a row means something.
ATTEMPTS = 3
RETRY_PAUSE = 4

# How long this whole check may spend before it gives up and leaves the rest
# for the next run, fifteen minutes later. Without a budget a gazette server
# that accepts connections and then hangs can hold every retry open until
# GitHub kills the step -- and a killed step saves nothing, so the same work
# is done again from scratch. Timed from when the program starts.
BUDGET = 4 * 60
_STARTED = time.monotonic()


def _out_of_time() -> bool:
    return time.monotonic() - _STARTED > BUDGET

# How many item identifiers to remember. A week of DoPT orders is a couple of
# dozen and the gazette list holds 100, so this is months of headroom.
#
# Parliament raised this. A committee report stays worth reporting for up to
# a month after it is presented, so its identifier has to survive a month of
# gazettes -- and there are thirty to sixty extraordinary gazettes a day.
MEMORY = 5000

# How big one email may get. Parliament made this necessary: a catch-up after
# a few days' outage mid-session can be two hundred items and three quarters
# of a megabyte, and Gmail stops showing a message at about a hundred
# kilobytes -- it hides the rest behind a "view entire message" link, which
# is exactly where the thing you needed would be. So a long list is sent a
# batch at a time. The overflow is NOT written down as sent, so the next run
# picks up where this one stopped, fifteen minutes later.
#
# Measured in characters of the item's own text rather than of the finished
# HTML, because the wrapping is the same for every item; EMAIL_CHROME is what
# one item's worth of that wrapping costs. Sixty thousand lands the finished
# email around eighty kilobytes, comfortably under where Gmail cuts.
EMAIL_BUDGET = 60000
EMAIL_CHROME = 700
MAX_PER_EMAIL = 60


def _one_email(items: list) -> tuple:
    """Splits a list into (what goes now, what waits for the next run)."""
    room, taken = EMAIL_BUDGET, 0
    for item in items:
        weight = (len(item.title) + len(item.detail) + EMAIL_CHROME
                  + sum(len(line) for line in item.lines))
        if taken and (weight > room or taken >= MAX_PER_EMAIL):
            break
        room -= weight
        taken += 1
    return items[:taken], items[taken:]

# Several NIC-hosted sites serve an incomplete certificate chain: the
# certificate itself is fine, but the intermediate is missing, so Python
# cannot build a path to a root it trusts. Browsers hide this by fetching the
# missing link themselves. Nothing is sent to these hosts -- no login, no
# secret, only a plain GET of a public page -- so the check is turned off for
# them by name rather than globally.
UNVERIFIED_HOSTS = ("egazette.gov.in", "egazette.nic.in")      # DoPT is checked since Dec 23 (tls.bundle)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


@dataclass
class Item:
    key: str            # unique and stable, used to avoid repeat alerts
    source: str         # the label you gave this watch
    title: str
    detail: str = ""
    url: str = ""
    lines: list = field(default_factory=list)   # for page changes
    mail_to: str = "WATCH_MAIL_TO"              # which recipient list it goes to


def _verify(url: str) -> bool | str:
    return False if any(host in url for host in UNVERIFIED_HOSTS) else tls.bundle() or True


def _fetch(url: str, session=None, referer: str = "") -> BeautifulSoup:
    if relay.routed(url):             # GitHub, standing in for the Mac (relay.py)
        return BeautifulSoup(relay.fetch(url), "html.parser")
    getter = session or requests
    headers = dict(BROWSER)
    if referer:
        headers["Referer"] = referer
    response = getter.get(url, headers=headers, timeout=TIMEOUT,
                          verify=_verify(url), proxies=_proxies(url) or None)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def _try(label: str, action):
    """Run a source reader, giving a flaky server a couple more chances."""
    last = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return action()
        except Exception as exc:                                  # noqa: BLE001
            last = exc
            if getattr(exc, "already_known", False):
                break                 # another watch has just tried this site
            if _out_of_time():
                print(f"    {label}: out of time, leaving it for the next run")
                break
            if attempt < ATTEMPTS:
                print(f"    {label}: attempt {attempt} failed ({str(exc)[:70]}), retrying")
                time.sleep(RETRY_PAUSE)
    raise last


def _cells(row) -> list:
    return [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]


def _table_with(soup, *headings):
    """The table whose header row mentions all of these words."""
    wanted = [h.lower() for h in headings]
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header = " | ".join(_cells(rows[0])).lower()
        if all(word in header for word in wanted):
            return table
    return None


def _tidy(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


# ----------------------------------------------------------------- uploads

def _dopt(entry: dict) -> list:
    """DoPT EO Division orders: one row per order, with a PDF beside it.

    "choose" picks one of the report's own buttons first ("rb_ExtensionBoth": the Extensions
    report opens on CSS officers only, and "Both" lists everyone). It is the page's own form,
    the one a reader's click sends; the captcha box beside it is only for the search."""
    if entry.get("choose") and relay.routed(entry["url"]):
        soup = BeautifulSoup(relay.dopt(entry["url"], entry["choose"]), "html.parser")
        button = soup.find("input", id=entry["choose"])
        if not button or not button.has_attr("checked"):
            raise RuntimeError(f"could not pick {entry['choose']} on the report")
    elif entry.get("choose"):
        session = requests.Session()
        first = _fetch(entry["url"], session)
        form = {i["name"]: i.get("value", "") for i in first.find_all("input")
                if i.get("name") and (i.get("type") or "").lower() not in ("radio", "checkbox", "submit", "image", "button")}
        for box in first.find_all("select"):
            pick = box.find("option", selected=True) or box.find("option")
            if box.get("name"):
                form[box["name"]] = pick.get("value", "") if pick else ""
        form.update({"__EVENTTARGET": entry["choose"], "__EVENTARGUMENT": "", entry["choose"]: entry["choose"]})
        response = session.post(entry["url"], data=form, timeout=TIMEOUT, verify=_verify(entry["url"]),
                                headers={**BROWSER, "Referer": entry["url"]}, proxies=_proxies(entry["url"]) or None)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        button = soup.find("input", id=entry["choose"])
        if not button or not button.has_attr("checked"):
            raise RuntimeError(f"could not pick {entry['choose']} on the report")
    else:
        soup = _fetch(entry["url"])
    table = _table_with(soup, "order no", "date")
    if table is None:
        # A report with nothing in it simply draws no table -- the promotions
        # report sits empty for weeks at a time. That is an answer, not a
        # fault, so only complain if the page itself never arrived.
        page = soup.get_text(" ", strip=True).lower()
        if "no record exists" in page or "query form for eo division" in page:
            return []
        raise RuntimeError("the orders table was not where it usually is")

    items = []
    for row in table.find_all("tr")[1:]:
        cells = _cells(row)
        if len(cells) < 4:
            continue
        _, order_no, date, officers = cells[0], cells[1], cells[2], cells[3]
        if not order_no:
            continue
        link = row.find("a", href=True)
        items.append(Item(
            # The order number repeats across years, and two orders of one day can
            # share it (36/02/2026 on Dec 8, 2026: the second was never sent), so
            # the order's own PDF is part of its key too (2026-12-14).
            key=f"dopt:{_tidy(order_no)}|{_tidy(date)}|"
                + (link["href"].split("?")[0].rstrip("/").rsplit("/", 1)[-1] if link else _tidy(officers)[:60])
                # a report read for one list alone is keyed as the "also_to" copy of the same
                # order is, so an order on both is sent to that list once (2026-12-15)
                + (f"|{entry['mail_to']}" if entry.get("mail_to") else ""),
            source=entry["name"],
            title=f"{_tidy(order_no)} - {_tidy(date)}",
            detail=_tidy(officers),
            url=link["href"] if link else entry["url"],
            mail_to=entry.get("mail_to") or RECIPIENT_ENV,
        ))
    return items


LOKPAL_API = "https://lokpal.gov.in/api/judgement-order/"


def _lokpal_orders(entry: dict) -> list:
    """One of the Lokpal's lists of orders ("lokpal: final-orders"), from the data its own page
    reads, newest upload first. Old orders are often put up years later, so what is new goes by
    the site's own number for each order, never by the order's date, which the title gives."""
    if relay.routed(LOKPAL_API):
        rows = json.loads(relay.fetch(LOKPAL_API + entry["lokpal"])).get("data") or []
    else:
        response = requests.get(LOKPAL_API + entry["lokpal"], headers=BROWSER, timeout=TIMEOUT, verify=tls.bundle())
        response.raise_for_status()
        rows = response.json().get("data") or []
    if not rows:
        raise RuntimeError("no orders in the Lokpal's list (the site may have changed)")
    items, titles = [], set()
    for row in sorted(rows, key=lambda r: -int(r.get("id") or 0)):
        if not row.get("id"):
            continue
        case = (f"complaint {row['registration_no']}/{row['registration_year']}" if row.get("registration_no")
                else f"diary no. {row.get('diary_no')}/{row.get('diary_year')}")
        try:
            day = dt.date.fromisoformat(str(row.get("order_date"))[:10])
            when = f", dated {day:%b} {day.day}, {day.year}"
        except ValueError:
            when = ""
        title = f"Lokpal {entry['kind']} in {case}{when}"
        if title in titles:                       # two orders in one case on one day stay two
            title += f" (order {row['id']})"
        titles.add(title)
        remark = _tidy(BeautifulSoup(str(row.get("notable_conditional_remark") or ""), "html.parser").get_text(" "))
        items.append(Item(key=f"lokpal:{row['id']}", source=entry["name"], title=title,
                          detail=remark[:1200] if len(remark) > 40 else "",      # not "FINAL", "other order"
                          url=quote(str(row.get("digitally_sign_pdf") or "https://lokpal.gov.in/orders/" + entry["lokpal"]), safe=":/?=&%"),
                          mail_to=entry.get("mail_to") or RECIPIENT_ENV))
    return items


NIA_PAGES = 10    # the whole list is four pages of 25; this is room to grow


def _nia_cases(entry: dict) -> list:
    """NIA cases ("View FIR"): every case the NIA lists, each with its own page holding the FIR.
    The whole list is read -- about a hundred cases -- since it is not strictly newest first.
    The case number is written two ways for two cases ("RC -06" and "RC-06"), so each case is
    known by its own page's address."""
    items = []
    for page in range(NIA_PAGES):
        soup = _fetch(entry["url"] + (f"?page={page}" if page else ""))
        table = _table_with(soup, "case no", "case title")
        if table is None:
            if page:
                break
            raise RuntimeError("the cases table was not where it usually is")
        rows = [row for row in table.find_all("tr")[1:] if len(row.find_all("td")) >= 4]
        for row in rows:
            cells = _cells(row)
            case_no, title = _tidy(cells[2]), _tidy(cells[3])
            group = _tidy(cells[4]) if len(cells) > 4 else ""
            link = row.find("a", href=True)
            url = urljoin(entry["url"], link["href"]) if link else entry["url"]
            if not case_no:
                continue
            items.append(Item(
                key="nia:" + (link["href"].rstrip("/").rsplit("/", 1)[-1] if link else case_no),
                source=entry["name"],
                title=f"NIA case {case_no}",
                detail=(title + (f" (organisation/gang: {group})" if group else ""))[:1200],
                url=url,
                mail_to=entry.get("mail_to") or RECIPIENT_ENV,
            ))
        if not soup.find("a", href=f"?page={page + 1}"):
            break
    if not items:
        raise RuntimeError("no cases in the NIA's list (the site may have changed)")
    return items


# ------------------------------------------ CVC, UPSC and SSC: every new entry (2026-12-22)

def _json(url: str):
    """A public data address one of these pages reads its own list from."""
    if relay.routed(url):
        return json.loads(relay.fetch(url))
    response = requests.get(url, headers=BROWSER, timeout=TIMEOUT, verify=tls.bundle())
    response.raise_for_status()
    return response.json()


def _on(day) -> str:
    return f"{day:%b} {day.day}, {day.year}"


def _day_of(value):
    """The day in "2026-12-22 18:08:09", "2026-12-22" or '{"$date": "2025-05-21T09:38:46.668Z"}'; None if none."""
    found = re.search(r"20\d\d-\d\d-\d\d|19\d\d-\d\d-\d\d", str(value or ""))
    try:
        return dt.date.fromisoformat(found.group()) if found else None
    except ValueError:
        return None


CVC_SITE = "https://cvc.gov.in/"
# The lists the CVC's What's New page is put together from (its own script asks for these), and what each holds
CVC_LISTS = {
    "appellate": "RTI, appellate authorities", "booklets": "Booklets", "cvcact": "CVC Act",
    "cvoappointment": "Appointment of chief vigilance officers", "datareports": "Data reports",
    "iem": "Independent external monitors", "iemlist": "List of independent external monitors",
    "rti-information": "RTI", "inquirymatters": "Inquiry matters", "masterclass-circular": "Master circulars",
    "pidpi": "PIDPI (whistleblower complaints)", "preventive-vigilance-initiatives": "Preventive vigilance",
    "publicpro": "Public procurement", "psus": "Public sector undertakings", "pbs": "Public sector banks",
    "TraningReletedCircular": "Training circulars", "tenders": "Tenders", "vacancies": "Vacancies",
    "vaw": "Vigilance Awareness Week", "vigilenceclearence": "Vigilance clearance",
    "vigilence": "Vigilance administration", "vigeyevani": "Vigeye Vani (newsletter)",
}
CVC_DAYS = 60      # the page itself drops an entry dated more than 60 days back


def _cvc_whats_new(entry: dict) -> list:
    """The CVC's What's New (cvc.gov.in/whatsnew): the page is drawn from 22 lists, read here the same way.
    An entry counts by its own date or, for one with no date or put up late under an old date, by the day
    it was put up. A list that does not answer fails the whole reading, so that nothing goes missing
    unnoticed: the next run, fifteen minutes later, picks everything up."""
    since = dt.date.today() - dt.timedelta(days=CVC_DAYS)
    items = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        lists = list(pool.map(lambda name: _json(f"{CVC_SITE}api/get-all-{name}").get("data"), CVC_LISTS))
    for (name, label), rows in zip(CVC_LISTS.items(), lists):
        if not isinstance(rows, list):
            raise RuntimeError(f"the CVC's list '{name}' was not where it usually is")
        for row in rows:
            # the site writes its numbers three ways: abc, "abc" and {"$oid": "abc"}
            number = re.search(r"[0-9a-f]{8}-[0-9a-f-]{27}|[0-9a-f]{24}", str(row.get("_id") or ""))
            title, path = _tidy(row.get("title")), str(row.get("filePath") or "").strip().lstrip("/")
            if not number or not title or not path:
                continue
            dated, put_up = _day_of(row.get("date")), _day_of(row.get("createdAt"))
            if (dated or put_up) and max(d for d in (dated, put_up) if d) < since:
                continue
            last = _day_of(row.get("expiryDate"))
            items.append((put_up or dated or dt.date.min, Item(
                key=f"cvc:{number.group()}", source=entry["name"], title=title,
                detail=". ".join(x for x in (label, f"Dated {_on(dated)}" if dated else f"Put up on {_on(put_up)}" if put_up else "",
                                             f"Last date {_on(last)}" if last else "",
                                             f"No. {_tidy(row['file_number'])}" if row.get("file_number") else "") if x),
                url=CVC_SITE + quote(path, safe="/%"), mail_to=entry.get("mail_to") or RECIPIENT_ENV)))
    if not items:
        raise RuntimeError("nothing in the CVC's lists (the site may have changed)")
    return [item for _, item in sorted(items, key=lambda x: x[0], reverse=True)]


def upsc_listed(page: str) -> list:
    """The "latest updates" (What's New and Highlights) that UPSC's home page carries as data."""
    # it comes in pieces, each a quoted string; joined, they are the page's own JSON
    data = "".join(json.loads(f'"{piece}"') for piece in
                   re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page))
    start = data.find('"latestUpdates":')
    if start < 0:
        raise RuntimeError("no latest updates on UPSC's home page (it may have changed)")
    found, _ = json.JSONDecoder().raw_decode(data, start + len('"latestUpdates":'))
    return [x for x in found if isinstance(x, dict)] if isinstance(found, list) else []


def _upsc_whats_new(entry: dict) -> list:
    """Every entry in the What's New and Highlights boxes on UPSC's home page. Some link to a page of
    UPSC's own, not a PDF. An entry's number can pass to another entry when one before it is taken down
    ("flagged-vac-5771-4" is the post's fifth paper), so the title is part of the key."""
    if relay.routed(entry["url"]):
        page = relay.fetch(entry["url"])
    else:
        response = requests.get(entry["url"], headers=BROWSER, timeout=TIMEOUT, verify=tls.bundle())
        response.raise_for_status()
        response.encoding = "utf-8"
        page = response.text
    items = []
    for row in upsc_listed(page):
        number, title, link = str(row.get("id") or ""), _tidy(html.unescape(str(row.get("title") or ""))), str(row.get("link") or "")
        if not number or not title:
            continue
        day = _day_of(row.get("date"))
        items.append(Item(
            key=f"upscall:{number}|{hashlib.sha256(title.lower().encode()).hexdigest()[:10]}",
            source=entry["name"], title=title,
            detail=". ".join(x for x in ("Highlights" if "highlights" in (row.get("category") or []) else "",
                                         f"Put up on {_on(day)}" if day else "") if x),
            url=urljoin(entry["url"], quote(link, safe=":/?=&%#")) if re.match(r"https?://|/", link) else entry["url"],
            mail_to=entry.get("mail_to") or RECIPIENT_ENV))
    if not items:
        raise RuntimeError("no entries in UPSC's latest updates (it may have changed)")
    return items


SSC_API = ("https://ssc.gov.in/api/general-website/portal/records?page={page}&limit=10&contentType=notice-boards"
           "&key=createdAt&order=DESC&pageType=filter&isAttachment=true"
           "&attributes=id,headline,examId,contentType,redirectUrl,startDate,endDate,language,createdAt"
           # as the notice board itself asks; without the rest, a page is sometimes the whole board
           "&queryKey=startDate,endDate&queryValue=undefined,undefined&customKey=createdAt&exams=false&date=false&language=english")
SSC_PAGES = 5      # ten a page, whatever "limit" asks; its busiest day so far had nine


def _ssc_notices(entry: dict) -> list:
    """SSC's notice board, every examination together: the newest 50 (about two months), in English;
    the Hindi list repeats the same notices."""
    items, met = [], set()
    rows = []
    for page in range(1, SSC_PAGES + 1):
        part = _json(SSC_API.format(page=page)).get("data") or []
        if not part:
            if page <= 2:       # 753 notices on Dec 22, 2026: an empty first page or two is a fault, not the end
                raise RuntimeError("no notices on SSC's notice board (the site may have changed)")
            break
        rows += part
        if len(part) > 10:      # the whole board (753) in one go
            break
    for row in sorted(rows, key=lambda r: str(r.get("createdAt") or ""), reverse=True):
        if len(items) == SSC_PAGES * 10:
            break
        title = _tidy(html.unescape(str(row.get("headline") or "")))
        if not row.get("id") or not title or row["id"] in met:
            continue
        met.add(row["id"])
        paths = [str(a.get("path") or "").replace("\\", "/") for a in row.get("attachments") or []]
        link = str(row.get("redirectUrl") or "")
        try:       # the site's clock is UTC
            put_up = dt.datetime.fromisoformat(str(row.get("createdAt")).replace("Z", "+00:00")) + dt.timedelta(hours=5, minutes=30)
        except ValueError:
            put_up = None
        items.append(Item(key=f"ssc:{row['id']}", source=entry["name"], title=title,
                          detail=f"Put up on {_on(put_up)}" if put_up else "",
                          url=("https://ssc.gov.in/api/attachment/" + quote(paths[0], safe="/") if paths and paths[0]
                               else link if link.startswith("http") else entry["url"]),
                          mail_to=entry.get("mail_to") or RECIPIENT_ENV))
    if not items:
        raise RuntimeError("no notices on SSC's notice board (the site may have changed)")
    return items


CBI_ROWS = 50    # newest first; a busy week is about twenty FIRs


def _cbi_fir(entry: dict) -> list:
    """CBI FIRs: one row per case, newest first, with the FIR as a PDF.

    The page lists every FIR back to the start -- over a thousand rows --
    so only the newest CBI_ROWS are read. Each cell also carries a hidden
    label for phones ("Location Of Registration"), which is removed.
    """
    soup = _fetch(entry["url"])
    table = _table_with(soup, "regular case no", "date of registration")
    if table is None:
        raise RuntimeError("the FIR table was not where it usually is")
    for label in table.select(".visible-xs"):
        label.decompose()

    items = []
    for row in table.find_all("tr")[1:CBI_ROWS + 1]:
        cells = _cells(row)
        if len(cells) < 5:
            continue
        place, case_no, date = _tidy(cells[1]), _tidy(cells[2]), _tidy(cells[4])
        if not case_no:
            continue
        link = row.find("a", href=True)
        items.append(Item(
            key=f"cbi:{case_no}",
            source=entry.get("label") or entry["name"],
            title=f"FIR {case_no} - {place}",
            detail=f"Registered {date}" if date else "",
            url=link["href"] if link else entry["url"],
            mail_to=entry.get("mail_to") or RECIPIENT_ENV,
        ))
    return items


def _next_page(session, url: str, soup: BeautifulSoup, grid: str, page: int):
    """Click a page number on an ASP.NET grid, which is a form post."""
    form = {i.get("name"): (i.get("value") or "")
            for i in soup.find_all("input") if i.get("name")}
    # The per-row download buttons are image inputs; including one would be
    # read as a click on it and return a PDF instead of the next page.
    for name in [n for n in form if "imgbtndownload" in n]:
        form.pop(name)
    form["__EVENTTARGET"], form["__EVENTARGUMENT"] = grid, f"Page${page}"
    response = tls.get(session, "POST", url, data=form, timeout=TIMEOUT,
                       headers={**BROWSER, "Referer": url})
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def _gazette_rows(table) -> tuple:
    header = _cells(table.find_all("tr")[0])
    index = {name.lower(): i for i, name in enumerate(header)}

    def col(cells, name, default=""):
        position = index.get(name.lower())
        return cells[position] if position is not None and position < len(cells) else default

    rows = [_cells(row) for row in table.find_all("tr")[1:]]
    # The last row is the page-number strip, not a gazette.
    return [cells for cells in rows if len(cells) >= len(header) - 1], col


def _gazette_pdf(gazette_id: str) -> str:
    """The gazette's own PDF, worked out from its ID.

    An ID like CG-DL-E-16092026-276236 carries the publication date and the
    file number, and the site stores every gazette at
    WriteReadData/<year>/<number>.pdf -- checked against real MHA gazettes,
    which open as the right document. Any ID not in that shape falls back to
    the site's front page, because the list page itself cannot be linked to:
    it turns away anyone arriving without the session it hands out.
    """
    match = re.search(r"-\d{4}(\d{4})-(\d+)$", gazette_id)
    if not match:
        return "https://egazette.gov.in/"
    year, number = match.groups()
    return f"https://egazette.gov.in/WriteReadData/{year}/{number}.pdf"


# The gazette site is slow, and several watches can want the same list --
# Home Affairs for one person, five ministries for another. The list is read
# once per run and each watch filters that one copy.
_GAZETTE_LISTS: dict = {}
# And when the site will not answer, that is remembered too: three watches
# each retrying a dead server three times is nine long waits for one fact
# already known. The first watch finds out; the others are told at once.
_GAZETTE_ERRORS: dict = {}

# The gazette list is also wanted by the national desk, which runs as a
# separate step minutes later -- and the site turns away a second visit
# from the same address inside one run, which is what stopped every 18
# September gazette reaching that desk. So a successful read is left in a
# file beside the run, and the next step of the same run uses that copy
# instead of asking again. It is deliberately NOT part of state.json: it
# is a few minutes' scratch, not memory.
GAZETTE_CACHE = (pathlib.Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
                 / "gazette_listing.json")
CACHE_MINUTES = 12


def cached_gazette_listing(category: int) -> list | None:
    """The list another step of this run has already read, if it is fresh."""
    try:
        cache = json.loads(GAZETTE_CACHE.read_text())
        age = time.time() - float(cache["at"])
        rows = cache["categories"][str(category)]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return rows if age <= CACHE_MINUTES * 60 and rows else None


def _cache_gazette_listing(category: int, rows: list) -> None:
    try:
        cache = json.loads(GAZETTE_CACHE.read_text())
        if time.time() - float(cache["at"]) > CACHE_MINUTES * 60:
            raise ValueError("stale")
    except (OSError, ValueError, KeyError, TypeError):
        cache = {"at": time.time(), "categories": {}}
    cache["categories"][str(category)] = rows
    try:
        GAZETTE_CACHE.write_text(json.dumps(cache))
    except OSError as exc:
        print(f"    (could not leave the gazette list for the next step: {exc})")


def _gazette_listing(category: int, scanned: set, max_pages: int = 5) -> list:
    """Every extraordinary gazette on the recent-uploads list, as dicts.

    Two awkward things about this site. RecentUploads.aspx refuses to open on
    its own -- it hands out a session in the URL path and bounces anything
    that did not come through the front door -- so the front page is opened
    first and its session reused. And the newest 100 gazettes are spread over
    five pages of twenty, with the ministry column mixed together, so one
    ministry's notification is frequently not on page one.

    Pages are walked newest-first and the walk stops at the first page where
    every gazette has been looked at before -- which is why the record of
    what has been looked at covers all ministries, not just the ones being
    watched. In the steady state that stops after page one; it only goes
    deeper when the list has moved a long way since the last look.
    """
    if category in _GAZETTE_LISTS:
        return _GAZETTE_LISTS[category]
    if category in _GAZETTE_ERRORS:
        raise _GAZETTE_ERRORS[category]

    shared = cached_gazette_listing(category)
    if shared:
        print(f"    ({len(shared)} gazettes, from the copy this run already read)")
        scanned.update(row["id"] for row in shared if row.get("id"))
        _GAZETTE_LISTS[category] = shared
        return shared

    try:
        # The retries for this site belong here, once per run, rather than
        # once per watch: three watches asking a dead server three times each
        # is nine long waits to learn one thing.
        return _try("the gazette list",
                    lambda: _read_gazette_listing(category, scanned, max_pages))
    except Exception as exc:                                      # noqa: BLE001
        exc.already_known = True      # tells _try not to wait and try again
        _GAZETTE_ERRORS[category] = exc
        raise


def _read_gazette_listing(category: int, scanned: set, max_pages: int) -> list:
    session = requests.Session()
    session.headers.update(BROWSER)
    home = tls.get(session, "GET", "https://egazette.gov.in/", timeout=TIMEOUT)
    home.raise_for_status()
    base = home.url.rsplit("/", 1)[0]        # carries the (S(...)) session part
    url = f"{base}/RecentUploads.aspx?Category={category}"

    soup = _fetch(url, session=session, referer=home.url)
    listing = []
    for page in range(1, max_pages + 1):
        table = _table_with(soup, "ministry", "gazette id")
        if table is None:
            if page == 1:
                raise RuntimeError("the gazette list did not load (session refused?)")
            break

        rows, col = _gazette_rows(table)
        anything_new = False
        for cells in rows:
            gazette_id = _tidy(col(cells, "gazette id"))
            if not gazette_id:
                continue
            if gazette_id not in scanned:
                anything_new = True
                scanned.add(gazette_id)
            listing.append({
                "id": gazette_id,
                "ministry": _tidy(col(cells, "ministry / organization")),
                "department": col(cells, "department"),
                "office": col(cells, "office"),
                "subject": _tidy(col(cells, "subject")),
                "part": col(cells, "part & section"),
                "issued": col(cells, "issue date"),
                "published": col(cells, "publish date"),
            })

        if not anything_new or page == max_pages:
            break
        if _out_of_time():
            # The newest gazettes are on page one, so what has been read is
            # the part that matters; the rest is caught next run.
            print(f"    (out of time after page {page}; the older pages wait)")
            break
        soup = _next_page(session, url, soup, "gvGazetteList", page + 1)

    print(f"    ({len(listing)} gazettes read across all ministries, {len(scanned)} known)")
    _GAZETTE_LISTS[category] = listing
    _cache_gazette_listing(category, listing)
    return listing


def _egazette(entry: dict, scanned: set) -> list:
    """Extraordinary gazettes from the ministries this watch cares about.

    "ministry" names one, "ministries" a list; neither means all of them.
    Matching is on part of the name as the gazette prints it, with spacing
    tidied -- the site writes "Ministry of Law  and Justice" with two spaces.
    """
    wanted = entry.get("ministries") or ([entry["ministry"]] if entry.get("ministry") else [])
    wanted = [_tidy(name).lower() for name in wanted if _tidy(name)]
    recipient = entry.get("mail_to") or RECIPIENT_ENV

    items = []
    for row in _gazette_listing(int(entry.get("category", 6)), scanned,
                                int(entry.get("max_pages", 5))):
        ministry = row["ministry"].lower()
        if wanted and not any(name in ministry for name in wanted):
            continue
        parts = (row["department"], row["office"])
        if len(wanted) != 1:
            # Several ministries in one email, so say whose gazette this is.
            parts = (row["ministry"],) + parts
        where = " / ".join(x for x in parts if x and x.lower() != "not applicable")
        items.append(Item(
            # The original watch keeps its original keys, so nothing it has
            # already sent comes back. Any other recipient's copy of the same
            # gazette is remembered separately -- both people get it.
            key=f"gazette:{row['id']}" + ("" if recipient == RECIPIENT_ENV else f"|{recipient}"),
            # "label" is what the email shows; "name" stays the watch's
            # identity, so shortening the label never re-introduces it.
            source=entry.get("label") or entry["name"],
            title=row["subject"] or row["id"],
            detail=_tidy(" | ".join(x for x in (
                where,
                row["part"],
                f"issued {row['issued']}, published {row['published']}",
                row["id"],
            ) if x)),
            url=_gazette_pdf(row["id"]),
            mail_to=recipient,
        ))
    return items


# ---------------------------------------------------------------- parliament

def _sansad(entry: dict, memory: dict) -> list:
    """Parliament's own website, through the APIs its pages use.

    The reading lives in its own module because sansad.in is nineteen
    separate lists rather than one page -- see tracker/sansad.py. This only
    turns what comes back into the rows the email is built from, and passes
    the run's time budget along so a slow back end cannot eat the run.
    """
    recipient = entry.get("mail_to") or RECIPIENT_ENV
    return [Item(key=row["key"],
                 source=entry.get("label") or entry["name"],
                 title=row["title"],
                 detail=row.get("detail", ""),
                 url=row.get("url") or "https://sansad.in/",
                 lines=[_tidy(line)[:400] for line in (row.get("lines") or [])],
                 mail_to=recipient)
            for row in sansad.read(entry, memory, _out_of_time)]


# ------------------------------------------------------------ page changes

def _page_lines(soup) -> list:
    """The part of a page worth comparing, as a list of lines.

    Menus, scripts and the accessibility bar are stripped. Where the page is
    built of tables -- which is what these statistics pages are -- only the
    table rows are compared, so a change is always a change to the numbers.
    """
    for junk in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        junk.decompose()

    tables = soup.find_all("table")
    if tables:
        lines = []
        for table in tables:
            for row in table.find_all("tr"):
                text = _tidy(" | ".join(_cells(row)))
                if text:
                    lines.append(text)
        if lines:
            return lines

    body = soup.find("main") or soup.find("article") or soup.body or soup
    return [_tidy(line) for line in body.get_text("\n", strip=True).split("\n")
            if _tidy(line)]


def _page_change(entry: dict, remembered: dict) -> tuple:
    """Returns (item_or_None, new_snapshot)."""
    soup = _fetch(entry["url"])
    lines = _page_lines(soup)
    if not lines:
        raise RuntimeError("the page came back empty")

    fingerprint = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    snapshot = {"hash": fingerprint, "lines": lines,
                "checked": dt.datetime.now(dt.timezone.utc).isoformat()}

    before = remembered.get(entry["url"]) or {}
    if not before.get("hash"):
        return None, snapshot                      # first sighting: just record
    if before["hash"] == fingerprint:
        return None, {**before, "checked": snapshot["checked"]}

    old, new = before.get("lines") or [], lines
    added = [line for line in new if line not in old]
    removed = [line for line in old if line not in new]
    summary = []
    if added:
        summary.append(f"{len(added)} line(s) added")
    if removed:
        summary.append(f"{len(removed)} line(s) removed")

    item = Item(
        # Keyed on the new content, so the same change is never reported
        # twice, but a further change always is.
        key=f"page:{entry['url']}|{fingerprint[:16]}",
        source=entry["name"],
        title=f"This page changed - {', '.join(summary) or 'content edited'}",
        detail="",
        url=entry["url"],
        lines=[f"+ {line}" for line in added[:12]] + [f"- {line}" for line in removed[:12]],
    )
    return item, snapshot


# ------------------------------------------------------------------ email

BADGE = {"dopt": ("#1d4ed8", "DoPT ORDER"),
         "gazette": ("#7c2d12", "e-GAZETTE"),
         "page": ("#166534", "PAGE CHANGED"),
         # Parliament. Each kind of parliamentary paper gets its own label,
         # because a List of Business and a committee report are read for
         # completely different reasons.
         "lob": ("#4c1d95", "LIST OF BUSINESS"),
         "bulletin": ("#5b21b6", "BULLETIN"),
         "synopsis": ("#6d28d9", "SYNOPSIS"),
         "papers": ("#7e22ce", "PAPERS LAID"),
         "bill": ("#9d174d", "BILL"),
         "report": ("#0f766e", "COMMITTEE REPORT"),
         "meeting": ("#0e7490", "COMMITTEE MEETING"),
         "pr": ("#a16207", "PRESS RELEASE"),
         "notice": ("#b45309", "NOTICE"),
         "cbi": ("#7f1d1d", "CBI FIR"),
         "lokpal": ("#7c2d12", "LOKPAL ORDER"),
         "nia": ("#7f1d1d", "NIA CASE"),
         "cvc": ("#7c2d12", "CVC"),
         "upscall": ("#1e3a8a", "UPSC"),
         "ssc": ("#0f766e", "SSC")}


CBI_LIST = "https://cbi.gov.in/view-fir"


def _links(item) -> str:
    """The links under an item. A CBI FIR's PDF only downloads -- it does
    not open in the browser -- so the FIR list itself is linked as well."""
    style = ("font:500 13px/1 -apple-system,Segoe UI,sans-serif;"
             "color:#1d4ed8;text-decoration:none;")
    if item.key.startswith("cbi:"):
        return (f'<a href="{html.escape(item.url)}" style="{style}">Download the FIR (PDF) &darr;</a>'
                f'<span style="color:#d1d5db;margin:0 10px;">|</span>'
                f'<a href="{CBI_LIST}" style="{style}">All CBI FIRs &rarr;</a>')
    return f'<a href="{html.escape(item.url)}" style="{style}">Open the source &rarr;</a>'


def build_email(items: list, gap_note: str = "", name: str = "") -> tuple:
    kinds = {item.key.split(":", 1)[0] for item in items}
    if len(items) == 1:
        subject = f"{items[0].source}: {items[0].title}"[:120]
    else:
        names = {"dopt": "DoPT", "gazette": "gazette",
                 "page": "page change",
                 "lob": "agenda", "bulletin": "bulletin",
                 "synopsis": "synopsis", "papers": "papers laid",
                 "bill": "bills", "report": "committee reports",
                 "meeting": "committee meetings", "pr": "press releases",
                 "notice": "notices", "cbi": "CBI FIRs", "lokpal": "Lokpal orders",
                 "nia": "NIA cases", "cvc": "CVC", "upscall": "UPSC", "ssc": "SSC"}
        subject = (f"{len(items)} government updates: "
                   + ", ".join(sorted(names.get(k, k) for k in kinds)))

    blocks = []
    for item in items:
        colour, label = BADGE.get(item.key.split(":", 1)[0], ("#374151", "UPDATE"))
        extra = ""
        if item.lines:
            rows = "".join(
                f'<div style="font:400 13px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;'
                f'color:{"#166534" if line.startswith("+") else "#b91c1c"};'
                f'padding:1px 0;">{html.escape(line)}</div>'
                for line in item.lines)
            extra = (f'<div style="background:#f6f7f9;border-radius:4px;'
                     f'padding:10px 12px;margin-top:10px;overflow-x:auto;">{rows}</div>')
        blocks.append(f"""
        <div style="border:1px solid #e5e7eb;border-radius:6px;padding:16px 18px;margin-bottom:14px;">
          <div style="margin-bottom:8px;">
            <span style="background:{colour};color:#fff;font:600 10px/1 -apple-system,Segoe UI,sans-serif;
                         letter-spacing:.08em;padding:4px 7px;border-radius:3px;">{label}</span>
            <span style="color:#6b7280;font:400 12px/1 -apple-system,Segoe UI,sans-serif;
                         margin-left:8px;">{html.escape(item.source)}</span>
          </div>
          <div style="font:600 16px/1.4 -apple-system,Segoe UI,sans-serif;color:#111827;">
            {html.escape(item.title)}</div>
          {f'<div style="font:400 14px/1.55 -apple-system,Segoe UI,sans-serif;color:#4b5563;margin-top:6px;">{html.escape(item.detail)}</div>' if item.detail else ''}
          {extra}
          <div style="margin-top:12px;">{_links(item)}</div>
        </div>""")

    body = f"""<div style="max-width:640px;margin:0 auto;padding:24px 20px;background:#fff;">
      <div style="font:600 11px/1 -apple-system,Segoe UI,sans-serif;letter-spacing:.12em;
                  color:#6b7280;text-transform:uppercase;margin-bottom:16px;">{html.escape(name or email_out.mail_name("government_watch"))}</div>
      {''.join(blocks)}
      <div style="color:#9ca3af;font:400 12px/1.5 -apple-system,Segoe UI,sans-serif;
                  margin-top:20px;border-top:1px solid #e5e7eb;padding-top:12px;">
        Every change to these pages is reported. Nothing here is filtered or scored.
        {gap_note}
      </div>
    </div>"""
    return subject, body


# -------------------------------------------------------------------- run

def _load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _due(entry: dict, remembered: dict, every_minutes: int) -> bool:
    """Pages that change once a month do not need looking at every 15 minutes."""
    if every_minutes <= 0:
        return True
    last = (remembered.get(entry["url"]) or {}).get("checked")
    if not last:
        return True
    try:
        when = dt.datetime.fromisoformat(last)
    except ValueError:
        return True
    age = dt.datetime.now(dt.timezone.utc) - when
    return age >= dt.timedelta(minutes=every_minutes)


def run(dry_run: bool) -> int:
    cfg = (yaml.safe_load(WATCHLIST.read_text()) or {}).get("watch") or {}
    if not cfg:
        print("No 'watch:' section in watchlist.yml -- nothing to do.")
        return 0

    at_home = os.environ.get(HOME_ENV, "").strip() == "1"
    via_proxy = bool(os.environ.get(PROXY_ENV, "").strip())
    # GitHub stands in for the Mac when the Mac has gone quiet (relay.py): it then reads the Mac's
    # sources through the relay in Mumbai, and the relay's shared record decides what is new.
    standing_in = False
    if not at_home and not via_proxy and relay.configured():
        try:
            standing_in, why = relay.mac_is_quiet()
            print(f"Mac's sources: {'read here through the relay' if standing_in else 'left to the Mac'} ({why}).")
        except Exception as exc:                                  # noqa: BLE001
            print(f"Mac's sources: left to the Mac (relay not reachable: {str(exc)[:80]})")
    if dry_run and not at_home and os.environ.get("RELAY_STAND_IN_TEST") == "1":
        standing_in = True        # a trial of the stand-in, whatever the Mac is doing
        print("Mac's sources: read here through the relay (trial)")
    relay.ACTIVE = standing_in
    # Whether THIS run can see the sites that refuse hosting networks.
    direct = at_home or via_proxy or standing_in
    scope = "home" if at_home else "server"
    print("Reading the sources that need a consumer connection"
          + (" (through the proxy)." if via_proxy and not at_home else ".")
          if direct else "Reading the sources any server can reach.")

    state = _load_state()
    memory = state.setdefault("watch", {})
    seen = memory.setdefault("seen", [])
    pages = memory.setdefault("pages", {})
    # Every gazette identifier ever looked at, whatever the ministry.
    # Without this the walk through the list could never stop early.
    scanned = set(memory.get("scanned") or [])
    first_ever = not seen and not pages

    # How long since this half last ran. The home half lives on a machine
    # that sleeps, so a gap is normal -- but a gap worth knowing about is
    # worth saying out loud rather than leaving you to assume it ran.
    now = dt.datetime.now(dt.timezone.utc)
    previous = memory.get(f"last_{scope}_run") or ""
    gap_note = ""
    try:
        hours = (now - dt.datetime.fromisoformat(previous)).total_seconds() / 3600
        if hours >= 6:
            gap_note = (f"This watch had not run for {hours:.0f} hours before now. "
                        f"The DoPT reports being read list a rolling thirty days, "
                        f"so every order published during the gap is still picked up.")
            print(f"  (first check in {hours:.0f} hours)")
    except ValueError:
        pass

    found, failed, worked = [], [], []
    mac_items = []          # rows from the sources only the Mac can read (relay.py)

    # Watches that have run before. One added later is introduced quietly:
    # its first run notes what is already listed rather than emailing a new
    # recipient the whole backlog. A memory from before this list existed
    # already covers every watch that sends to the original recipient.
    uploads = cfg.get("uploads") or []
    catch_up = set()
    if "introduced" not in memory:
        memory["introduced"] = [e["name"] for e in uploads
                                if (e.get("mail_to") or RECIPIENT_ENV) == RECIPIENT_ENV]
        # Saving used to drop this list, so a watch for another recipient was
        # introduced again on every run: its gazettes were noted, never sent.
        # Its keys in memory are therefore all unsent. Forget them once, so
        # everything still listed goes out now, and count it as introduced.
        for entry in uploads:
            recipient = entry.get("mail_to") or RECIPIENT_ENV
            suffix = f"|{recipient}"
            if recipient != RECIPIENT_ENV and any(k.endswith(suffix) for k in seen):
                seen[:] = [k for k in seen if not k.endswith(suffix)]
                memory["introduced"].append(entry["name"])
                catch_up.add(recipient)
    introduced = set(memory["introduced"])
    quiet = set()
    copies, quiet_keys, met = set(), set(), set()      # "also_to", below

    already = set(seen)
    for entry in uploads:
        if bool(entry.get("home_only")) and not direct:
            continue
        if not entry.get("home_only") and at_home:
            continue
        recipient = entry.get("mail_to") or RECIPIENT_ENV
        if recipient != RECIPIENT_ENV and not email_out.recipient_setting(recipient):
            print(f"  {entry['name']}: no addresses for {recipient} yet, skipping")
            continue
        # standing in, the relay's record is the memory for these (below), not "introduced"
        if entry["name"] not in introduced and not first_ever and not (standing_in and entry.get("home_only")):
            quiet.add(entry["name"])
        try:
            items = _try(entry["name"],
                         lambda: _sansad(entry, memory) if entry.get("sansad")
                         else _egazette(entry, scanned) if entry.get("category")
                         else _cbi_fir(entry) if entry.get("cbi")
                         else _lokpal_orders(entry) if entry.get("lokpal")
                         else _nia_cases(entry) if entry.get("nia")
                         else _cvc_whats_new(entry) if entry.get("cvc")
                         else _upsc_whats_new(entry) if entry.get("upsc")
                         else _ssc_notices(entry) if entry.get("ssc")
                         else _dopt(entry))
            print(f"  {entry['name']}: {len(items)} row(s) on the page")
            if entry.get("home_only"):
                mac_items.extend(items)
            found.extend(items)
            worked.append(entry["name"])
            # "also_to": the same rows to a second list, each remembered apart (so one list's
            # failed email never repeats the other's) and never handed to the website twice.
            # A list added later starts from now: what is already on the page is only noted.
            for extra in entry.get("also_to") or []:
                if not email_out.recipient_setting(extra):
                    continue
                again = [replace(i, key=f"{i.key}|{extra}", mail_to=extra) for i in items]
                tag = f"{entry['name']}|{extra}"
                if entry.get("home_only"):
                    mac_items.extend(again)
                if tag not in introduced and not standing_in:
                    quiet_keys |= {i.key for i in again}
                met.add(tag)
                copies |= {i.key for i in again}
                found.extend(again)
        except Exception as exc:                                  # noqa: BLE001
            print(f"  ! {entry['name']} failed: {exc}")
            failed.append(entry["name"])

    mac_names = {e["name"] for e in uploads if e.get("home_only")}
    page_cfg = cfg.get("pages") or {}
    every = int(page_cfg.get("every_minutes", 120))
    for entry in page_cfg.get("urls") or []:
        if bool(entry.get("home_only")) and not direct:
            continue
        if not entry.get("home_only") and at_home:
            continue
        if not _due(entry, pages, every):
            print(f"  {entry['name']}: checked recently, skipping")
            continue
        if _out_of_time():
            print(f"  {entry['name']}: out of time, left for the next run")
            continue
        try:
            item, snapshot = _try(entry["name"], lambda: _page_change(entry, pages))
            pages[entry["url"]] = snapshot
            print(f"  {entry['name']}: {'CHANGED' if item else 'unchanged'}")
            worked.append(entry["name"])
            if item:
                found.append(item)
        except Exception as exc:                                  # noqa: BLE001
            print(f"  ! {entry['name']} failed: {exc}")
            failed.append(entry["name"])

    # A source skipped this run (checked recently, out of time) is neither:
    # only one actually read counts as recovered. The Mac and GitHub each
    # keep their own record, since each reads different sources.
    source_health.check(
        memory.setdefault(f"health_{scope}", {}), "Government watch",
        *([[n for n in failed if n not in mac_names], [n for n in worked if n not in mac_names]]
          if standing_in else [failed, worked]),
        where=("The reason is in the Mac's log: Library/Logs/gov-watch.log in your "
               "home folder." if scope == "home" else
               "The reason is in the log of any recent run on GitHub (Actions tab, "
               "step \"Check the watched government pages\")."),
        dry_run=dry_run)

    # Once only: orders remembered by number and date, before the PDF joined the key, are not new.
    listed = [i for i in found if i.key.startswith("dopt:") and i.key not in copies]
    if listed and not memory.get("dopt_by_pdf"):
        for item in listed:
            if "|".join(item.key.split("|")[:2]) in already and item.key not in already:
                already.add(item.key)
                seen.append(item.key)
        if not any(name.startswith("DoPT") for name in failed):
            memory["dopt_by_pdf"] = True

    # "already" is the memory as it stood before this run started.
    #
    # The DoPT reports deliberately overlap -- today's order also sits on the
    # thirty-day list -- so the same order arrives more than once in a single
    # run. Because an order is keyed by its number and date, the second copy
    # is recognised as the same order and dropped here rather than emailed.
    fresh, counted = [], set(already)
    for item in found:
        if item.key in counted:
            continue
        counted.add(item.key)
        fresh.append(item)

    if first_ever:
        # Everything on these pages is "new" the first time they are read.
        # Record where they stand and stay quiet, exactly as the news tracker
        # does, so the first run cannot arrive as one unreadable email.
        print(f"First run: noting {len(fresh)} existing item(s), sending nothing.")
        fresh = []
    elif quiet:
        noted = [item for item in fresh if item.source in quiet]
        print(f"New watch(es) {', '.join(sorted(quiet))}: noting {len(noted)} "
              f"item(s) already listed, sending nothing.")
        fresh = [item for item in fresh if item.source not in quiet]
    if quiet_keys:
        noted = len(fresh)
        fresh = [item for item in fresh if item.key not in quiet_keys]
        print(f"New list for a watch: noting {noted - len(fresh)} item(s) already listed, sending nothing.")
    # a watch that could not be read on its first run is still new next time
    quiet -= set(failed)

    # The shared record (relay.py). The Mac records every row new to it -- every row, the first
    # time a source is recorded -- and sends only what the record had never seen, which is what
    # GitHub did not already send while it was off. GitHub, standing in, records every row and
    # sends only the never-seen, and nothing at all from a source the Mac never recorded.
    mac_keys = {i.key for i in mac_items}
    # Standing in, the DoPT orders go to the Mac's own list for them (MAC_WATCH_MAIL_TO, a copy
    # of the Mac's WATCH_MAIL_TO), whatever GitHub's WATCH_MAIL_TO holds for its gazettes.
    if standing_in and os.environ.get("MAC_WATCH_MAIL_TO", "").strip():
        for item in mac_items:
            if item.mail_to == RECIPIENT_ENV:
                item.mail_to = "MAC_WATCH_MAIL_TO"
    claimed = set()
    if mac_items and relay.configured() and (at_home or standing_in):
        recorded = set(memory.get("relay_recorded") or [])
        pending = [i for i in mac_items if i.key in set(memory.get("relay_pending") or [])]
        if at_home:
            ask = [i for i in mac_items if i.key not in already or i.source not in recorded] + pending
        else:
            ask = mac_items
        try:
            new, before = relay.claim(ask, dry_run=dry_run)
            claimed = set() if dry_run else new
            if at_home and not dry_run:
                memory["relay_recorded"] = sorted(recorded | ({i.source for i in mac_items} - set(failed)))
                memory["relay_pending"] = []
            if at_home:
                fresh = [i for i in fresh if i.key not in mac_keys or i.key in new]
            else:
                fresh = [i for i in fresh if i.key not in mac_keys or (i.key in new and before.get(i.source, 0) > 0)]
                held = {i.source for i in mac_items if not before.get(i.source)}
                if held:
                    print(f"  never recorded by the Mac, so noted and not sent: {', '.join(sorted(held))}")
        except Exception as exc:                                  # noqa: BLE001
            print(f"  ! the relay's record could not be reached ({str(exc)[:80]})")
            if at_home and not dry_run:
                # sent from the Mac's own memory as before; recorded next time
                memory["relay_pending"] = sorted({i.key for i in mac_items if i.key not in already}
                                                 | set(memory.get("relay_pending") or []))[-3000:]
            else:
                fresh = [i for i in fresh if i.key not in mac_keys]

    # The website gets every new row too, whoever its email goes to (website.py)
    # pages read every two hours or so, so the website does not count them late in between
    slow = {website.watch_source(e["name"])[0]: every for e in page_cfg.get("urls") or []}
    website.send("watch", website.watch_items([i for i in fresh if i.key not in copies]), dry_run=dry_run,
                 sources=website.watch_sources(worked + failed), failed=failed,
                 status=[(*st, slow.get(st[1], 0)) for st in website.status("watch", [(n, None) for n in worked] +
                                                     [(n, RuntimeError("could not be read this run")) for n in failed],
                                                     lambda n: "" if website._gazette_watch(name=n) else website.watch_source(n)[0])])

    # One email per recipient list, each under its own name: a watch can set
    # "mail_name"; otherwise the government watch's name from mail_names.
    names = {(e.get("mail_to") or RECIPIENT_ENV): e["mail_name"]
             for e in uploads if e.get("mail_name")}
    by_recipient: dict = {}
    for item in fresh:
        by_recipient.setdefault(item.mail_to, []).append(item)
    unsent = set()
    for recipient, queue in by_recipient.items():
        items, waiting = _one_email(queue)
        if waiting:
            # Left for the next run by simply not remembering them.
            unsent |= {item.key for item in waiting}
            print(f"  ({len(waiting)} more for {recipient} than fits in one "
                  f"email; they go out next run)")
        name = names.get(recipient) or email_out.mail_name("government_watch")
        # The DoPT gap note means nothing to someone who only gets gazettes.
        note = gap_note if any(i.key.startswith("dopt:") for i in items) else ""
        if recipient in catch_up:
            note = ("A fault stopped these gazettes being sent when they were "
                    "published. It is fixed; new gazettes will arrive as usual.")
        if waiting:
            note = (note + f" {len(waiting)} further item(s) were found and "
                    f"will arrive in the next email.").strip()
        subject, body = build_email(items, note, name)
        if dry_run:
            print(f"\n(dry run) would have emailed {recipient}: {subject}")
            for item in items:
                print(f"    - [{item.source}] {item.title}")
            continue
        try:
            email_out.send(subject, body, recipient_env=recipient, sender_name=name)
            print(f"\nEmailed {recipient}: {subject}")
        except Exception as exc:                                  # noqa: BLE001
            # Not remembered, so it goes out on the next run instead.
            print(f"\n! could not email {recipient} ({exc}); trying again next run")
            unsent |= {item.key for item in items}
    if not fresh:
        print("\nNothing new on the watched pages.")

    if claimed & unsent:
        try:
            relay.release(claimed & unsent)
        except Exception as exc:                                  # noqa: BLE001
            print(f"  ! could not hand unsent rows back to the relay's record ({str(exc)[:80]})")
    if at_home and not dry_run and relay.configured():
        try:
            relay.beat()
        except Exception as exc:                                  # noqa: BLE001
            print(f"  ! could not tell the relay the Mac ran ({str(exc)[:80]})")

    if not dry_run:
        # Remember every identifier seen this run, not just the new ones, so
        # a row that scrolls off a page and comes back is not re-reported.
        # Standing in, the Mac's rows live in the relay's record, not in GitHub's memory.
        for item in found:
            if standing_in and item.key in mac_keys:
                continue
            if item.key not in already and item.key not in unsent:
                already.add(item.key)
                seen.append(item.key)
        memory["introduced"] = sorted(introduced | quiet | met)
        memory["seen"] = seen[-MEMORY:]
        memory["pages"] = pages
        memory["scanned"] = sorted(scanned)[-MEMORY:]
        memory[f"last_{scope}_run"] = now.isoformat()
        STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")

    # A source being down is normal for these sites and is NOT a failure of
    # this program: it is named in the log and the run stays green. Exiting
    # non-zero here turned every transient government 500 into a red run and
    # an email from GitHub, which is noise about something nobody can fix.
    if failed:
        print(f"\nsources unavailable this run (will retry next time): {', '.join(failed)}")
    return 0


def test_email() -> int:
    """Send one harmless email, to prove the settings work.

    Without this the first proof that email is working correctly is the
    first real order, which may be days away -- and a wrong password fails
    silently until then.
    """
    item = Item(
        key="dopt:TEST/2026-EO(SM-I)|01/01/2026",
        source="Settings test",
        title="This is a test - the government watch can send email",
        detail=("If this has arrived, the sending account, the app password "
                "and the recipient list are all correct. Nothing was read "
                "from any government site to produce it."),
        url="https://doptcirculars.nic.in/Report.aspx",
    )
    subject, body = build_email([item])
    email_out.send(subject, body, recipient_env=RECIPIENT_ENV,
                   sender_name=email_out.mail_name("government_watch"))
    print("Sent. Check the inbox -- every address on the list should have it.")
    return 0


def test_list(recipient: str) -> int:
    """One test email to ONE list (a "mail_to" name), for a list that has just been added.

    It names whose gazettes the list gets and shows up to three that are on the site now, so the
    person sees what a real alert looks like. Nothing is remembered.
    """
    uploads = [e for e in (yaml.safe_load(WATCHLIST.read_text()) or {}).get("watch", {}).get("uploads") or []
               if e.get("mail_to") == recipient and e.get("category")]
    if not uploads or recipient == RECIPIENT_ENV:
        print(f"No gazette list goes to {recipient}.")
        return 1
    names = [n for e in uploads for n in (e.get("ministries") or [e.get("ministry")]) if n]
    examples = []
    try:
        for entry in uploads:
            matched = _egazette(entry, set())
            print(f"  {entry['name']}: {len(matched)} on the site now ({', '.join(i.key.split('|')[0][8:] for i in matched)})")
            examples.extend(matched)
    except Exception as exc:                                      # noqa: BLE001
        print(f"  (the gazette site did not answer, so no examples: {str(exc)[:80]})")
    examples = examples[:3]
    item = Item(
        key="gazette:TEST",
        source="Test",
        title="This is a test mail. Gazette alerts to this address are working.",
        detail=("New extraordinary gazettes from these will come here as they are published: "
                + "; ".join(names) + "."
                + (" Recent ones are shown below as examples." if examples else "")),
        url="https://egazette.gov.in/",
        mail_to=recipient,
    )
    name = next((e["mail_name"] for e in uploads if e.get("mail_name")), "Gazette Alerts")
    _, body = build_email([item] + examples, name=name)
    email_out.send(f"Test: {name}", body, recipient_env=recipient, sender_name=name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be sent, send nothing, remember nothing")
    parser.add_argument("--test-email", action="store_true",
                        help="send one test email and stop, to check the settings")
    parser.add_argument("--test-list", metavar="NAME",
                        help="send one test email to this gazette list only and stop")
    args = parser.parse_args()
    if args.test_list:
        return test_list(args.test_list)
    if args.test_email:
        return test_email()
    return run(dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
