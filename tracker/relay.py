"""The India relay (2026-12-15): how the sources only the Mac can read still arrive when it is off.

The Mac reads DoPT, the Lokpal, NIA and CBI while it is on. Those sites refuse GitHub, but answer a
small Cloudflare Worker that runs in Mumbai (india-relay). The relay also keeps the one shared record
of every order and case seen, and the time the Mac last ran:

  * the Mac, each run: records what is new to it, sends only what nobody has sent, says "I ran"
  * GitHub, each run: if the Mac has not run for STALE_MINUTES, reads those sources through the
    relay and sends only what the shared record has never seen

If the relay cannot be reached, the Mac carries on exactly as before and GitHub stays silent: the
fallback can only ever add alerts, never stop the Mac's.

Set RELAY_URL and RELAY_TOKEN (in ~/.watch-env on the Mac, and as GitHub secrets).
"""
import json
import os
import time
from urllib.parse import urlparse

import requests

STALE_MINUTES = 40          # the Mac runs every 15 minutes; two missed runs and a bit
HOSTS = ("doptcirculars.nic.in", "lokpal.gov.in", "nia.mha.gov.in", "cbi.gov.in", "cvc.gov.in", "ssc.gov.in",
         # the website-only pages the Mac reads (site_sources.py); the relay allows these too
         "mahasamvad.in", "pressrelease.kerala.gov.in", "cm.karnataka.gov.in", "cmogujarat.gov.in",
         "ceouttarpradesh.nic.in", "upsc.gov.in", "www.upsc.gov.in", "ncdc.mohfw.gov.in", "cisce.org",
         "ceodelhi.gov.in", "www.du.ac.in", "www.eci.gov.in", "www.epfindia.gov.in", "www.epfo.gov.in", "www.aicte.gov.in",
         "ncert.nic.in", "ndma.gov.in", "news.un.org")
# Read through the relay in every run, Mac on or off (2026-12-22): these stopped answering GitHub (IRDAI
# on Dec 21, Uttar Pradesh about Dec 15) but answer Mumbai. Without the relay's address they are read directly
ALWAYS = ("irdai.gov.in", "information.up.gov.in")
# Website-only pages left to the Mac even when it is off: these refused Mumbai too (2026-12-15)
MAC_ONLY_READERS = ("mp_news", "ncb")
TIMEOUT = 60
ACTIVE = False              # True while GitHub is reading the Mac's sources through the relay


def configured() -> bool:
    return bool(os.environ.get("RELAY_URL", "").strip() and os.environ.get("RELAY_TOKEN", "").strip())


def _call(method: str, path: str, **kwargs) -> requests.Response:
    base = os.environ["RELAY_URL"].strip().rstrip("/")
    for attempt in (1, 2):
        response = requests.request(method, base + path, timeout=TIMEOUT,
                                    headers={"x-relay-token": os.environ["RELAY_TOKEN"].strip()}, **kwargs)
        # a government site that did not answer Mumbai in time (522, 524) usually does a moment
        # later; a refusal (403) can come when Cloudflare ran the relay outside Mumbai that once,
        # or the site was briefly cross (Maharashtra and CISCE, 2026-12-15, fine a minute later)
        outside = path in ("/fetch", "/dopt") and not response.headers.get("cf-placement", "").startswith("remote-BOM")
        if attempt == 1 and (response.status_code in (522, 524) or (response.status_code == 403 and path != "/beat")
                             or (outside and not response.ok)):
            time.sleep(5)
            continue
        break
    response.raise_for_status()
    return response


def routed(url: str) -> bool:
    """Whether this page is read through the relay in this run."""
    return ACTIVE and (urlparse(url).hostname or "") in HOSTS


def always(url: str) -> bool:
    """Whether this page is read through the relay whether or not the Mac is on (sources.py)."""
    return (urlparse(url).hostname or "") in ALWAYS and configured()


def fetch(url: str) -> str:
    return _call("GET", "/fetch", params={"u": url}).text


def response(url: str, params=None) -> requests.Response:
    """The page as a response, as requests.get gives it (site_sources.py)."""
    if params:
        url = requests.Request("GET", url, params=params).prepare().url
    answer = _call("GET", "/fetch", params={"u": url})
    answer.url = url
    return answer


def dopt(url: str, choose: str) -> str:
    return _call("GET", "/dopt", params={"u": url, "choose": choose}).text


def mac_is_quiet() -> tuple:
    """(quiet, why). Quiet only if the relay answered from Mumbai and the Mac last ran long ago."""
    response = _call("GET", "/beat")
    placed = response.headers.get("cf-placement", "")
    if not placed.startswith("remote-BOM"):
        return False, f"relay not running in Mumbai this time ({placed or 'no placement'})"
    beat = response.json()
    minutes = (beat["now"] - beat["mac"]) / 60000
    if beat["mac"] and minutes < STALE_MINUTES:
        return False, f"the Mac ran {minutes:.0f} minutes ago"
    return True, ("the Mac has never reported" if not beat["mac"] else f"the Mac last ran {minutes:.0f} minutes ago")


def beat() -> None:
    _call("POST", "/beat")


def claim(items: list, dry_run: bool = False) -> tuple:
    """Record these items' keys. Returns (keys nobody had seen, {source: keys it held before}).
    A dry run only asks which are new, and records nothing."""
    fresh, before = set(), {}
    for start in range(0, len(items), 2000):
        part = [{"key": i.key, "source": i.source} for i in items[start:start + 2000]]
        answer = _call("POST", "/claim" + ("?dry=1" if dry_run else ""), data=json.dumps({"items": part})).json()
        fresh |= set(answer["fresh"])
        for source, count in answer["before"].items():
            before.setdefault(source, count)
        time.sleep(0.2)
    return fresh, before


def release(keys) -> None:
    keys = list(keys)
    if keys:
        _call("POST", "/release", data=json.dumps({"keys": keys}))
