"""The robot. Wakes up, checks X, decides, emails, goes back to sleep."""

import argparse
import asyncio
import dataclasses
import datetime as dt
import json
import pathlib
import sys

import yaml

from . import email_out, judge, score_log, source_health, sources, website
from .sources import XUnavailable

ROOT = pathlib.Path(__file__).resolve().parent.parent
WATCHLIST = ROOT / "watchlist.yml"
STATE = ROOT / "state.json"

# How many story identifiers to remember. The sources carry roughly a
# thousand a day between them, and an alert can only ever reach back
# max_age_hours, so this is days of headroom rather than hours.
HANDLED_MEMORY = 6000

# PIB numbers every release in one rising sequence, about 500 a day across
# all ministries. A release more than a day's worth of numbers behind the
# newest one already read for its ministry is old, whatever the memory says:
# PIB's list carries no dates, and shows the whole month on every visit.
PIB_BEHIND = 500


def _old_pib(post, seen: dict) -> bool:
    """A PIB release older than what was already read for that ministry."""
    handle = post.handle.lower()
    if not handle.startswith("pib ") or not post.id.isdigit():
        return False
    return int(post.id) < int(seen.get(handle, 0)) - PIB_BEHIND

# How many runs in a row must fail before we email about it. Stops one blip
# from bothering you, while a genuinely dead session still gets through.
FAILURES_BEFORE_ALARM = 3


def load_state() -> dict:
    if not STATE.exists():
        return {}
    try:
        return json.loads(STATE.read_text())
    except json.JSONDecodeError:
        return {}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


# How long to treat a model as dead after it says it is out of quota.
# Google resets the daily quota once every 24h, but not at UTC midnight --
# it lands somewhere around midday IST, at a time Google does not publish.
# Comparing calendar dates would sometimes call a model "fresh" again just
# hours after it died, and other times leave it marked dead for up to 18
# extra hours after Google already reset it. A rolling cooldown avoids
# both: worst case is one wasted probe a little early, never a half-day of
# needlessly skipping a model that is actually available again.
DEAD_MODEL_COOLDOWN_HOURS = 20
# 2026-12-08: Google says the daily allowance resets at midnight Pacific time (1:30 pm in India,
# 12:30 pm in the US summer). A model that ran out before the last reset is tried again after it;
# the 20 hours alone kept a model that ran out at 10 am unused until 6 the next morning.
# False = the 20 hours alone.
RESET_AT_PACIFIC_MIDNIGHT = True


def _dead_cutoff(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=DEAD_MODEL_COOLDOWN_HOURS)
    if RESET_AT_PACIFIC_MIDNIGHT:
        from zoneinfo import ZoneInfo                                  # noqa: PLC0415
        reset = now.astimezone(ZoneInfo("America/Los_Angeles")).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = max(cutoff, reset.astimezone(dt.timezone.utc))
    return cutoff


def dead_models(state: dict) -> set:
    """Model names still likely out of quota, based on when they last failed."""
    cutoff = _dead_cutoff()
    live = {}
    for name, marked_at in state.get("dead_models", {}).items():
        try:
            when = dt.datetime.fromisoformat(marked_at)
        except ValueError:
            continue
        if when >= cutoff:
            live[name] = marked_at
    return set(live)


def record_dead_models(state: dict, newly_dead: set) -> None:
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    graveyard = state.setdefault("dead_models", {})
    for name in newly_dead:
        graveyard[name] = now
    # when the AI last answered, and last did not: the hourly watchdog emails about a stall
    for kind, when in judge.LAST.items():
        state[f"ai_last_{kind}"] = max(when, state.get(f"ai_last_{kind}", ""))
    # Drop anything old enough that dead_models() would ignore it anyway,
    # so this does not grow forever.
    cutoff = _dead_cutoff()
    for name in list(graveyard):
        try:
            if dt.datetime.fromisoformat(graveyard[name]) < cutoff:
                del graveyard[name]
        except ValueError:
            del graveyard[name]


# Google News items wait and go out together, once an hour, just after the
# hour in Indian time -- so reporters know when to look. Primary sources
# never wait. An hour with nothing waiting sends nothing.
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _queued_post(entry: dict):
    return sources.Post(**entry["post"])


def _is_news(post) -> bool:
    return sources.tier(post.handle) == sources.TIER_NEWS


def hold_news(state: dict, rows: list, unscreened: list) -> None:
    """Park news-report stories until the next digest."""
    queue = state.setdefault("news_queue", [])
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    waiting = {e["post"].get("url") for e in queue}
    for post, value, headline, why in rows:
        if post.url not in waiting:
            queue.append({"post": dataclasses.asdict(post), "score": value,
                          "headline": headline, "why": why, "queued_at": now})
    for post in unscreened:
        if post.url not in waiting:
            queue.append({"post": dataclasses.asdict(post), "score": None,
                          "headline": "", "why": "", "queued_at": now})


def release_superseded(state: dict, primary_rows: list) -> None:
    """A filing or release just went out about a story that was waiting.

    The primary source IS the story; the news report of it would only arrive
    an hour later as a repeat. So it leaves the queue.
    """
    queue = state.get("news_queue") or []
    if not queue or not primary_rows:
        return
    kept = [e for e in queue
            if not any(judge._same_story(_queued_post(e), row[0]) for row in primary_rows)]
    if len(kept) < len(queue):
        print(f"  dropped {len(queue) - len(kept)} waiting news report(s): "
              f"the original source was just sent instead")
    state["news_queue"] = kept


def send_digest(state: dict, dry_run: bool, label: str = "") -> bool:
    """Email everything waiting as one message. Returns whether it went."""
    sent = {e.get("url") for e in state.get("alerted", []) if e.get("url")}
    rows, raw = [], []
    for entry in state.get("news_queue") or []:
        post = _queued_post(entry)
        if post.url in sent:
            continue
        if entry.get("score") is None:
            raw.append(post)
        else:
            rows.append((post, float(entry["score"]), entry.get("headline") or post.text[:100],
                         entry.get("why") or ""))

    # Several outlets may have queued the same story during the hour.
    rows.sort(key=lambda r: -r[1])
    unique = []
    for row in rows:
        if not any(judge._same_story(row[0], kept[0]) for kept in unique):
            unique.append(row)

    if not unique and not raw:
        state["news_queue"] = []
        return False
    subject, body = email_out.build_digest(unique, raw)
    subject = f"{label or 'Hourly'} news digest: {subject}"
    if dry_run:
        print(f"(dry run) the hourly digest would go now: {subject}")
        return False
    email_out.send(subject, body, sender_name=email_out.mail_name("tech_desk"))
    print(f"Emailed the hourly digest: {subject}")
    judge.remember_alerted(state, unique + [(p, 0, p.text[:110], "") for p in raw])
    state["news_queue"] = []
    return True


def hourly_digest(state: dict, dry_run: bool) -> None:
    """Send the news digest if this hour's has not gone yet.

    The first run after the hour turns is the digest run: whatever waited
    through the previous hour goes then, including anything that run itself
    just found. Once an hour's slot is used -- sent, or found empty -- later
    runs in that hour leave the queue alone, so a report found at 3:05 goes
    at 4:00, never at 3:20. A digest that fails to send keeps its slot open
    and is tried again on the next run.
    """
    now = dt.datetime.now(IST)
    slot = now.strftime("%Y-%m-%dT%H")
    if not state.get("last_digest_hour") and not dry_run:
        # The very first run: start the clock rather than sending a digest
        # at whatever odd minute this happens to be. The first one goes on
        # the next hour.
        state["last_digest_hour"] = slot
    if state.get("last_digest_hour") == slot:
        waiting = len(state.get("news_queue") or [])
        if waiting:
            print(f"{waiting} news report(s) waiting for the {(now + dt.timedelta(hours=1)).strftime('%-I %p')} digest")
        return
    if state.get("news_queue"):
        label = now.strftime("%-I %p")
        if not dry_run and email_out.pressure() != "normal":
            # Left unsent and the slot left open: it goes once there is room.
            print(f"  email budget is {email_out.pressure()}: the {label} digest waits")
            return
        try:
            send_digest(state, dry_run, label)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! the {label} news digest could not be sent ({exc}); trying again next run")
            return
    if not dry_run:
        state["last_digest_hour"] = slot


def report_breakage(state: dict, reason: str) -> None:
    """Something is broken. Nag once, not every run."""
    state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
    count = state["consecutive_failures"]
    print(f"FAILURE {count}: {reason}")

    if count == FAILURES_BEFORE_ALARM:
        try:
            email_out.send(
                "News tracker has stopped working",
                f"""<div style="max-width:600px;margin:0 auto;padding:24px;
                     font:400 15px/1.6 -apple-system,Segoe UI,sans-serif;color:#222;">
                  <p><strong>Your news tracker has failed three runs in a row.</strong></p>
                  <p>{reason}</p>
                  <p>Check the Actions tab on GitHub and open the most recent red run --
                  the log names whichever source or step is failing. A single source
                  going down does not cause this; it takes all of them, or the AI
                  scoring step, to fail repeatedly.</p>
                  <p style="color:#888;font-size:13px;">You won't be emailed about
                  this again until it recovers and breaks a second time.</p>
                </div>""",
                recipient_env=email_out.ADMIN_ENV,
                sender_name=email_out.mail_name("maintenance"),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  ! could not send the breakage email either: {exc}")


async def run(dry_run: bool) -> int:
    cfg = yaml.safe_load(WATCHLIST.read_text())
    rubric = (cfg.get("newsworthy") or "").strip()
    threshold = float(cfg.get("threshold", 7))
    # Whether Google News stories wait for the hourly digest.
    hourly = bool(cfg.get("news_digest_hourly", True))
    feeds = sources.labels(cfg)

    if not feeds or not rubric:
        print("watchlist.yml is missing sources or the newsworthy description.")
        return 1

    state = load_state()
    seen: dict = state.setdefault("seen", {})

    print(f"Checking {len(feeds)} sources...")
    try:
        posts, failed = await asyncio.to_thread(
            sources.collect, cfg, state.setdefault("page_links", {}))
    except XUnavailable as exc:
        report_breakage(state, str(exc))
        if hourly:
            hourly_digest(state, dry_run)
        save_state(state)
        return 2

    if failed:
        print(f"  ! sources that failed this run: {', '.join(failed)}")
    source_health.check(
        state.setdefault("source_health", {}), "Tech Desk", failed,
        where="The reason is in the log of any recent run on GitHub (Actions tab, "
              "step \"Check the news sources and send any alerts\").",
        dry_run=dry_run)
    # The website's "last read" line beside each newsroom, every run (website.py)
    tech_names = website.tech_sources(cfg)
    website.send("tech", [], sources=tech_names, dry_run=dry_run,
                 status=[(g, name, name not in failed, "could not be read this run" if name in failed else "")
                         for g, name in tech_names])

    # Work out what is genuinely new, per account. The new high-water marks
    # are held back until the whole run succeeds -- if scoring or email fails
    # we must NOT record these posts as seen, or they would be lost for good.
    by_handle: dict[str, list] = {}
    for post in posts:
        by_handle.setdefault(post.handle.lower(), []).append(post)

    new_marks: dict[str, int] = {}
    for handle, group in by_handle.items():
        newest = max(int(p.id) for p in group)
        new_marks[handle] = max(newest, int(seen.get(handle, 0)))

    # What counts as new is the story's own identifier, not "anything newer
    # than the newest thing seen so far". Google News hands back a whole
    # day's stories in relevance order and keeps changing which ones it
    # surfaces, so a story often appears AFTER something published later --
    # and a newest-first bookmark then drops it unseen. That is how the
    # Gemini breakout story was lost on 19 September 2026, along with about
    # 150 others in the same six hours.
    #
    # Nothing old comes back: max_age_hours still decides how far back an
    # alert may reach, and a story already emailed is dropped further down.
    handled = state.get("handled")
    starting_clean = handled is None
    handled_ids = set(handled or [])

    fresh = []
    for post in posts:
        if post.id in handled_ids:
            continue
        if _old_pib(post, seen):
            continue
        if starting_clean or post.handle.lower() not in seen:
            # The first run under this scheme, or a source never read before:
            # note where things stand and stay quiet, so a backlog cannot
            # arrive as one unreadable email.
            continue
        fresh.append(post)
    if starting_clean:
        print(f"First run remembering stories by identifier: noting {len(posts)} "
              f"item(s) now on the sources, sending nothing from them.")

    candidates = judge.prefilter(fresh, cfg)
    # Stories already emailed do not need scoring or sending a second time.
    screened = candidates
    candidates = judge.drop_already_alerted(candidates, state)
    # ...by email. A company's own post about one still goes to the website, scored like any
    # other and never emailed (site: keep_emailed_newsroom, added 2026-10-11): someone who
    # follows only that company would otherwise never see it.
    site_only = []
    if website.enabled() and website._cfg().get("keep_emailed_newsroom", True) is not False:
        kept_ids = {p.id for p in candidates}
        site_only = [p for p in screened if p.id not in kept_ids and website.tech_item(p, None)]
        if site_only:
            print(f"  {len(site_only)} newsroom post(s) about stories already emailed: for the website only")
    site_ids = {p.id for p in site_only}
    candidates = candidates + site_only
    # A news report of a story already waiting for the digest adds nothing.
    # Only reports are checked: a filing about it must still go straight out.
    waiting = [_queued_post(e) for e in state.get("news_queue") or []]
    if hourly and waiting:
        before = len(candidates)
        candidates = [p for p in candidates
                      if not (_is_news(p) and any(judge._same_story(p, w) for w in waiting))]
        if before > len(candidates):
            print(f"  skipped {before - len(candidates)} report(s) of stories already waiting for the digest")
    print(f"{len(fresh)} new posts, {len(candidates)} survived the cheap filters")

    # Read the actual filings before judging them. A headline of "Enclosed"
    # says nothing; the PDF behind it is the announcement.
    if candidates and cfg.get("read_filings", True):
        await asyncio.to_thread(sources.read_filings, candidates)
    # Blogs, reports and newsroom posts: the news is in the body.
    if candidates and cfg.get("read_articles", True):
        candidates = await asyncio.to_thread(sources.read_articles, candidates)

    # Whether the AI was actually asked to do its job this run, and whether
    # it came through. A run with nothing to score proves nothing either
    # way, so it must not be allowed to quietly disarm the alarm below.
    scoring_attempted = bool(candidates)

    newsworthy, unscreened = [], []
    if candidates:
        try:
            judged, unscreened, newly_dead = judge.score(
                candidates, rubric, dead_models(state), judge.recent_headlines(state),
                general=website.general_on())
        except judge.AllModelsExhausted as exc:
            # Even a total failure teaches us which models are dead today --
            # keep that lesson so the next run (ten minutes from now) does
            # not waste a request re-probing them from scratch.
            record_dead_models(state, exc.newly_dead)
            report_breakage(state, f"The AI scoring step failed: {exc}")
            if hourly:
                hourly_digest(state, dry_run)
            save_state(state)
            return 2
        except Exception as exc:  # noqa: BLE001
            # Records the failure but does NOT advance what we have seen, so
            # these posts get another chance on the next run.
            report_breakage(state, f"The AI scoring step failed: {exc}")
            if hourly:
                hourly_digest(state, dry_run)
            save_state(state)
            return 2
        record_dead_models(state, newly_dead)
        # Primary sources first, best score within each.
        newsworthy = sorted((r for r in judged if r[1] >= threshold and r[0].id not in site_ids),
                            key=lambda r: (sources.tier(r[0].handle), -r[1]))
        unscreened = [p for p in unscreened if p.id not in site_ids]
        for post, value, headline, _ in judged:
            mark = "site" if post.id in site_ids else "SEND" if value >= threshold else "skip"
            print(f"  [{mark}] {value:.0f}/10 {post.handle}: {headline}")
        score_log.note_rows("tech", [r for r in judged if r[0].id not in site_ids], threshold)
        for post, value, headline, why in judged:
            if post.id in site_ids:
                score_log.note("tech", post, "website only", value, headline, why)
        # The website: every newsroom post judged, sent or not (website.py drops news reports)
        website.send("tech", [i for i in (website.tech_item(*r) for r in judged) if i], view="tech",
                     sources=website.tech_sources(cfg), dry_run=dry_run,
                     failed=[f for f in failed if ("tech", f) in website.tech_sources(cfg)])
        # and its scores for the regulators' documents, beside the national desk's
        website.send("tech", [i for i in (website.regulator_item(*r) for r in judged) if i], view="tech",
                     dry_run=dry_run)

    # Original sources go out now. Google News reports wait for the digest.
    held, held_raw = [], []
    if hourly:
        held = [r for r in newsworthy if _is_news(r[0])]
        held_raw = [p for p in unscreened if _is_news(p)]
        newsworthy = [r for r in newsworthy if not _is_news(r[0])]
        unscreened = [p for p in unscreened if not _is_news(p)]

    # The last word on PIB: the release's own page says when it was posted.
    newsworthy = [r for r in newsworthy if not sources.old_pib(r[0])]
    unscreened = [p for p in unscreened if not sources.old_pib(p)]

    # Close to Gmail's daily limit, only MAJOR stories go out.
    if (newsworthy or unscreened) and not dry_run and email_out.pressure() == "tight":
        before = len(newsworthy) + len(unscreened)
        newsworthy = [r for r in newsworthy if r[1] >= 9]
        unscreened = []
        print(f"  email budget is tight: sending only MAJOR stories, "
              f"{before - len(newsworthy)} lesser one(s) left out")

    if newsworthy or unscreened:
        subject, body = email_out.build_digest(newsworthy, unscreened)
        if dry_run:
            print(f"\n(dry run) would have emailed: {subject}")
        else:
            try:
                email_out.send(subject, body, sender_name=email_out.mail_name("tech_desk"))
            except Exception as exc:  # noqa: BLE001
                report_breakage(state, f"Sending the alert email failed: {exc}")
                if hourly:
                    hourly_digest(state, dry_run)
                save_state(state)
                return 2
            print(f"\nEmailed: {subject}")
            judge.remember_alerted(state, newsworthy)
            release_superseded(state, newsworthy)
    else:
        print("\nNo original-source alert this run.")

    if held or held_raw:
        hold_news(state, held, held_raw)
        print(f"Holding {len(held) + len(held_raw)} news report(s) for the hourly digest "
              f"({len(state['news_queue'])} waiting in all)")


    if hourly:
        hourly_digest(state, dry_run)

    if not dry_run:
        # Every identifier seen this run is now handled, whether it was
        # judged, filtered out cheaply or held for the digest. Everything
        # still on a source goes to the end of the list, so trimming only
        # ever forgets what has already scrolled off -- the identifiers are
        # not all timestamps (a PIB release is numbered in the thousands),
        # so the order they were seen in is the only safe measure of age.
        score_log.save()
        current = {p.id for p in posts}
        kept = [i for i in (handled or []) if i not in current]
        state["handled"] = (kept + sorted(current))[-HANDLED_MEMORY:]
        seen.update(new_marks)
        # Forget accounts that are no longer watched, so state.json stays a
        # readable picture of the current watchlist instead of a junk drawer.
        watched = {f.lower() for f in feeds}
        for gone in [h for h in seen if h not in watched]:
            del seen[gone]
        state["last_success"] = dt.datetime.now(dt.timezone.utc).isoformat()
        # Only clear the alarm when the AI was actually asked to do its job
        # and came through. A run with nothing new to score proves nothing
        # either way -- if it were allowed to reset the counter, a single
        # quiet ten-minute gap after a real failure would silently disarm
        # the alarm for the rest of a day-long quota outage.
        if scoring_attempted:
            state["consecutive_failures"] = 0
        save_state(state)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="do everything except send email or save progress")
    parser.add_argument("--test-email", action="store_true",
                        help="send one test email and stop")
    args = parser.parse_args()

    if args.test_email:
        email_out.send(
            f"{email_out.mail_name('tech_desk')}: test email",
            """<div style="max-width:600px;margin:0 auto;padding:24px;
                 font:400 15px/1.6 -apple-system,Segoe UI,sans-serif;">
              <p>If you are reading this, email is working correctly.</p>
            </div>""",
        )
        print("Sent. Check the inbox, and the spam folder.")
        return 0

    return asyncio.run(run(dry_run=args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
