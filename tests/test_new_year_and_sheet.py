"""CERT-In in January, and the X sheet's errors in our own words; without the network.

    python -m tests.test_new_year_and_sheet
"""
import contextlib
import datetime as dt
import io
import os
import traceback

import requests

from tracker import regulators as R, xaudit, xdesk, xfeed, xfollows

checks = 0


def ok(value, what):
    global checks
    checks += 1
    assert value, what


# ---- CERT-In
class Day(dt.datetime):
    today_ = None

    @classmethod
    def now(cls, tz=None):
        return cls.today_.astimezone(tz) if tz else cls.today_


def reply(status, body=""):
    r = requests.Response()
    r.status_code, r._content, r.url = status, body.encode(), "https://x.test/"
    return r


def advisory(year, n, when):
    return f"<p>CERT-In Advisory CIAD-{year}-{n:04d} ({when}) Something in a product</p>"


def certin(day, pages):
    asked = []

    class Session:
        headers = {}

        def request(self, method, url, **kw):
            year = int((kw.get("params") or {}).get("u", url)[-4:])
            asked.append(year)
            got = pages[year]
            if isinstance(got, Exception):
                raise got
            return got
    Day.today_ = dt.datetime(*day, 12, tzinfo=dt.timezone.utc)
    R.dt.datetime, was = Day, R.dt.datetime
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                return [x["key"] for x in R.certin(Session())], asked
            except Exception as exc:            # noqa: BLE001
                return type(exc).__name__, asked
    finally:
        R.dt.datetime = was


R.RETRY_PAUSE = 0
new, old = reply(200, advisory(2027, 1, "January 05, 2027")), reply(200, advisory(2026, 60, "December 30, 2026"))
N, O = "certin:CIAD-2027-0001", "certin:CIAD-2026-0060"
for where in ("", "true"):                      # on the Mac, and on GitHub through the relay
    os.environ["GITHUB_ACTIONS"] = where
    ok(certin((2027, 1, 2), {2027: reply(500), 2026: old})[0] == [O], "no list for the new year yet: last year's is read")
    for bad in (reply(404), reply(403), reply(429), reply(502), reply(503), reply(524), reply(500, "<h1>Fault</h1>")):
        ok(certin((2027, 1, 25), {2027: bad, 2026: old})[0] == "HTTPError", f"any other fault is a failure ({bad.status_code})")
    ok(certin((2027, 1, 6), {2027: new, 2026: old})[0] == [N, O], "both once the new list is there")
    ok(certin((2027, 1, 2), {2027: reply(500), 2026: reply(500)})[0] == "HTTPError", "neither list: a failure")
    ok(certin((2027, 1, 2), {2027: reply(500), 2026: reply(200, "moved")})[0] == "HTTPError", "no list, and last year's reads as nothing: a failure")
    ok(certin((2027, 1, 2), {2027: requests.ReadTimeout("slow"), 2026: old})[0] == "ReadTimeout", "a silent site is still a failure")
    ok(certin((2027, 2, 1), {2027: reply(500), 2026: old}) == ("HTTPError", [2027] * R.ATTEMPTS), "from February a missing list is a failure, and only this year's is asked for")
    ok(certin((2027, 3, 1), {2027: new})[0] == [N], "the rest of the year as before")
os.environ.pop("GITHUB_ACTIONS")

# ---- an error from the X sheet is in our own words
SECRET = "AKfycbMADEUPmadeupMADEUPmadeup123"
os.environ["X_FEED_URL"] = f"https://script.google.com/macros/s/{SECRET}/exec"
MOVED = "https://script.googleusercontent.com/macros/echo?user_content_key=" + SECRET


def fails(how):
    def get(url, **kw):
        if how == "answer":
            r = reply(200, "<html>sign in</html>")
        elif isinstance(how, int):
            r = reply(how)
        elif how == "list":
            r = reply(200, "[1]")
        else:
            raise how(f"HTTPSConnectionPool(host='script.google.com', port=443): Max retries exceeded with url: /macros/s/{SECRET}/exec?hours=12, {url}")
        r.url = MOVED
        return r
    return get


real = requests.get
os.environ["X_TEST_MAIL_TO"] = "nobody@example.test"
for how in (requests.ConnectionError, requests.ConnectTimeout, requests.ReadTimeout, requests.TooManyRedirects, requests.exceptions.InvalidURL,
            requests.exceptions.ChunkedEncodingError, UnicodeError, 302, 401, 404, 429, 500, "answer", "list"):
    for name, job in (("xdesk", lambda: xdesk.run(True)), ("xaudit", xaudit.main), ("xfollows", xfollows.main), ("posts", xfeed.posts)):
        xfeed._FEED.clear()
        requests.get, out, code = fails(how), io.StringIO(), None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = job()
            except Exception:                   # noqa: BLE001 -- what Python would print for it
                traceback.print_exc()
                code = 1
        requests.get, text = real, out.getvalue()
        ok(code == 1, f"{name}, {how}: still counts as a failed run")
        ok("Google Sheet" in text.split("Reading X posts from the Google Sheet...")[-1], f"{name}, {how}: says what went wrong")
        ok(SECRET not in text and "macros/" not in text, f"{name}, {how}: the address is not printed")

# ---- and a good answer is read as before
now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
asked = []
requests.get = lambda url, **kw: asked.append(kw) or reply(200, '{"last_ok": "%s", "posts": [{"id": "1", "at": "%s", "handle": "PTI_News", "name": "PTI", "text": "A post"}]}' % (now, now))
xfeed._FEED.clear()
ok([p.id for p in xfeed.posts()] == ["1"] and xfeed.posts() and len(asked) == 1, "the posts are read, and the sheet is asked once")
ok(asked[0]["params"] == {"hours": xfeed.HOURS} and asked[0]["timeout"] == xfeed.sources.TIMEOUT, "with the same question and the same patience")
ok(len(xfeed.ask(240, 9)["posts"]) == 1 and asked[-1] == {"params": {"hours": 240}, "timeout": 9}, "the longer question too")
requests.get = real
print(f"new year and sheet: {checks} checks passed")
