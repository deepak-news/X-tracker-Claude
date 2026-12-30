"""X alerts, on trial: one email, to Deepak only -- and, from 2026-11-02, every judged post to
the website (PTI Source Alerts) under "X", where each person's own bar applies (to_site).

Posts come from the Google Sheet that reads X (xfeed.py): every account
@DeepakatPTI follows with the bell on, so following a new account is all it
takes to add it. Each post is judged the way a desk would judge it if X were
added there later:
  - every post            -- by the Tweets desk's rubric and threshold
  - the "accounts:" list  -- ALSO by the Tech Desk's, so a story that matters
                             to the beat but not to the general public still
                             gets through
A post is sent if it clears either bar. Neither desk's own emails, memory or
score log is touched; everything goes to X_TEST_MAIL_TO, and nobody else.

One announcement is usually posted by several accounts -- the PMO, the
minister, PIB and the ministry, often over an hour or so. So before the AI
sees anything, a post telling the same story as another one in this run, or
as anything already emailed in the last 48 hours (by this trial or by the
Tech Desk), is dropped. The AI is then shown those headlines too and asked to
mark repeats; what is left is one alert per story.

What no AI scored (repeats, very short posts) stops here, unless "site: x_every" in watchlist.yml
is true: then the website has those posts too, for people who asked there for every post of an
account (rest_to_site, 2026-12-30).

    python -m tracker.xdesk              check, score, email
    python -m tracker.xdesk --dry-run    score and print, send nothing, save nothing

Does nothing until both X_FEED_URL and X_TEST_MAIL_TO exist.
"""

import argparse
import datetime as dt
import html
import os
import pathlib
import sys

import yaml

from . import email_out, judge, national, website, xfeed
from .main import dead_models, load_state, record_dead_models, save_state

WATCHLIST = pathlib.Path(__file__).resolve().parent.parent / "watchlist.yml"

RECIPIENT = "X_TEST_MAIL_TO"
SENDER_NAME = "X Alerts (test)"
MEMORY = 3000       # post ids remembered: several days at the current pace
SENT_HOURS = 48     # how long a story counts as already sent, as on the desks
MIN_LENGTH = 25
# A long post still cut off when its turn comes is judged at once on its first part (the user,
# Nov 18: "scored and alerted as soon as possible"). Under RETRY_BELOW, its whole text is
# looked for again on each run for RETRY_MINUTES; it is sent again only if the score goes up.
RETRY_BELOW = 6
RETRY_MINUTES = 60
CUT_NOTE = (" [X gave only the start of this post; the rest could not be read. Do not score it low"
            " just because it opens with thanks or a greeting: judge what the account's own post"
            " could be announcing.]")


def _tag(post):
    """A post labelled by its account, under this trial's identifier scheme."""
    post.id, post.handle = f"x:{post.id}", f"{post.origin} on X"
    return post


def _words(post) -> set:
    """What the post says, without the label put in front of it."""
    return judge._fingerprint(post.text.split(" on X: ", 1)[-1][:300])


def _alike(a: set, b: set) -> bool:
    return bool(a and b) and len(a & b) / min(len(a), len(b)) >= judge.SAME_STORY


def _sent_before(state: dict, memory: dict) -> list:
    """Every story emailed in the last two days: this trial's and the Tech Desk's."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=SENT_HOURS)).isoformat()
    entries = (state.get("alerted") or []) + (memory.get("alerted") or [])
    return [e for e in entries if e.get("at", "") >= cutoff]


def fold(posts: list, sent: list) -> tuple:
    """(posts to judge, posts dropped as a story already in hand)."""
    earlier = [set(e.get("words") or []) for e in sent]
    urls = {e.get("url") for e in sent if e.get("url")}
    kept, dropped, kept_words = [], [], []
    for post in sorted(posts, key=lambda p: p.created_at):      # the first to post it wins
        words = _words(post)
        if post.url in urls or any(_alike(words, w) for w in earlier + kept_words):
            dropped.append(post)
            continue
        kept.append(post)
        kept_words.append(words)
    return kept, dropped


def build_email(rows: list) -> tuple:
    """rows: (post, score, headline, desk), best first."""
    font = "-apple-system,Segoe UI,Helvetica,Arial,sans-serif"
    cards = []
    for post, value, headline, desk in rows:
        original = post.text.split(" on X: ", 1)[-1]
        cards.append(f"""
        <div style="border:1px solid #e5e7eb;border-radius:6px;padding:16px 18px;margin-bottom:14px;">
          <div style="color:#6b7280;font:600 11px/1 {font};letter-spacing:.06em;margin-bottom:10px;">
            {html.escape(post.origin)} &middot; {desk.upper()} &middot; {value:g}/10</div>
          <div style="font:600 17px/1.35 {font};color:#111827;">{html.escape(headline or original[:160])}</div>
          <div style="font:400 13px/1.5 {font};color:#6b7280;margin-top:8px;">
            As posted: {html.escape(original[:400])}</div>
          <div style="margin-top:12px;"><a href="{html.escape(post.url)}"
             style="font:500 13px/1 {font};color:#1d4ed8;text-decoration:none;">Open on X &rarr;</a></div>
        </div>""")
    lead = rows[0][2] or rows[0][0].origin
    subject = lead if len(rows) == 1 else f"{len(rows)} X posts: {lead}"
    body = f"""<div style="max-width:640px;margin:0 auto;padding:24px 20px;background:#fff;">
      <div style="font:600 11px/1 {font};letter-spacing:.12em;color:#6b7280;
                  text-transform:uppercase;margin-bottom:16px;">X alerts &middot; on trial, to you only</div>
      {''.join(cards)}
    </div>"""
    return f"[X test] {subject}"[:150], body


def _item(post, value, headline, why) -> dict:
    text = post.text.split(" on X: ", 1)[-1].replace(CUT_NOTE, "")
    return {"id": post.id, "grp": "official", "source": "X", "sub": post.origin,
            "title": text[:500], "body": text if len(text) > 500 else "", "url": post.url,
            "score": float(value), "headline": _clean(headline)[:300], "why": _clean(why)[:400],
            "event": _clean(getattr(post, "event", "") or "")[:120]}


def to_site(judged: list, everything: list, dry_run: bool) -> None:
    """The website (PTI Source Alerts) gets every post the Tweets desk's AI judged, with its
    score, under "X", one list per account, so each person's own bar applies (the user's
    choice, 2026-11-02). The Tweets desk's score is the general desk's ("national")."""
    if not website.enabled():
        return
    items = [_item(*row) for row in judged]
    accounts = sorted({p.origin for p in everything})
    website.send("x", items, view="national", sources=[("official", "X", accounts)], dry_run=dry_run)


def tech_to_site(judged: list, general: dict, dry_run: bool) -> None:
    """The Tech Desk's score for a post from one of its accounts, when it is HIGHER than the
    general desk's -- a tech reporter's alert should not wait on the general desk's view of a
    chip maker's CEO (Nov 18). Never a lower one: the website holds the general score down to
    the highest beat score (match.js capped()), and a PMO post must not drop for everyone."""
    if not website.enabled():
        return
    items = [_item(*row) for row in judged if row[1] > general.get(row[0].id, 10)]
    if items:
        website.send("x", items, view="tech", dry_run=dry_run)


def rest_to_site(new: list, done: set, judged: set, cutoff: dt.datetime, dry_run: bool) -> None:
    """The posts no desk's AI scored, to the website as well ("site: x_every", added 2026-12-30): a repeat of
    a story already in hand, or a post too short to judge. Whoever asked there for every post of an account
    gets them, and at a score of 0 nobody whose level is above that. Only posts this run has finished with:
    one still waiting for the AI is left for the run that judges it. The email and the memory know nothing
    of this."""
    if not website._cfg().get("x_every") or not website.enabled():
        return
    items = []
    for post in new:
        if post.id not in done or post.id in judged or dt.datetime.fromisoformat(post.created_at) < cutoff:
            continue
        item = _item(post, 0, "", "")
        short = len(post.text.split(" on X: ", 1)[-1]) < MIN_LENGTH
        item["event"] = "Short post, not scored" if short else "Repeats another story"
        item["title"] = item["title"] or "A post with no words"          # a picture or a video alone
        items.append(item)
    if items and not dry_run:
        # one judged on an earlier run, and only now finished with, is there with its real score: a 0 must not
        # take its place
        there = website.known([it["id"] for it in items], [])
        items = [it for it in items if it["id"] not in there["known"]] if there else []
    if items:
        print(f"  posts not scored, for those who asked for every one: {len(items)}")
        website.send("x", items, view="national", dry_run=dry_run)


def _clean(text) -> str:
    return " ".join(html.unescape(str(text or "")).split())


def retry(later: list, everything: list, whole: dict, tweets_cfg: dict, tech_accounts: set,
          state: dict, sent: list, headlines: list, consider, dry_run: bool) -> None:
    """Posts judged on their first part with a low score: once their whole text can be read,
    judged again; sent to the website (and the trial email) only when the score goes up."""
    now = dt.datetime.now(dt.timezone.utc)
    by_id = {p.id: p for p in everything}
    keep = []
    for e in later:
        post = by_id.get(e["id"])
        if post is None or now - dt.datetime.fromisoformat(e["first"]) > dt.timedelta(minutes=RETRY_MINUTES):
            print(f"  gave up on the whole text of {e['id']}")
            continue
        if not xfeed.whole(post):
            keep.append(e)
            continue
        print(f"  {post.origin}: whole text read on a later try; judging again")
        rows, _ = national.score([post], (tweets_cfg.get("newsworthy") or "").strip(), state,
                                 {"alerted": sent}, log="x_test")
        for p, value, headline, why in rows:
            was = e.get("national")
            print(f"    general score {was} -> {value:g}")
            if was is None or value > was:
                consider(p, value, headline, "tweets", float(tweets_cfg.get("threshold", 7)))
                to_site([(p, value, headline, why)], [], dry_run)
        if post.origin[1:].lower() in tech_accounts:
            try:
                rows, _missed, newly_dead = judge.score([post], (whole.get("newsworthy") or "").strip(),
                                                        dead_models(state), already_sent=headlines)
                record_dead_models(state, newly_dead)
                for p, value, headline, why in rows:
                    was = e.get("tech")
                    print(f"    tech score {was} -> {value:g}")
                    if was is None or value > was:
                        consider(p, value, headline, "tech", float(whole.get("threshold", 7)))
                        tech_to_site([(p, value, headline, why)], {}, dry_run)
            except judge.AllModelsExhausted as exc:
                record_dead_models(state, exc.newly_dead)
    later[:] = keep


def run(dry_run: bool) -> int:
    if not xfeed.enabled():
        print("No X_FEED_URL secret yet -- nothing to read.")
        return 0
    if not dry_run and not os.environ.get(RECIPIENT, "").strip():
        print(f"No {RECIPIENT} secret yet, so there is nobody to send to.")
        return 0

    whole = yaml.safe_load(WATCHLIST.read_text()) or {}
    tweets_cfg = whole.get("national") or {}
    tech_accounts = {str(h).lower() for h in whole.get("accounts") or []}

    state = load_state()
    memory = state.setdefault("x_test", {})
    seen_list = memory.setdefault("seen", [])
    seen = set(seen_list)

    print("Reading X posts from the Google Sheet...")
    try:
        everything = [_tag(p) for p in xfeed.posts()]
    except Exception as exc:                                    # noqa: BLE001
        # The sheet itself raises the alarm by name: usually an expired login.
        print(f"  ! {exc}")
        return 1
    print(f"  {len(everything)} post(s) from {len({p.origin for p in everything})} accounts "
          f"in the last {xfeed.HOURS}h")

    if not seen_list:
        print("  first run: noting what is there now, sending nothing")
        if not dry_run:
            memory["seen"] = [p.id for p in everything][-MEMORY:]
            save_state(state)
        return 0

    new = [p for p in everything if p.id not in seen]
    too_old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=float(tweets_cfg.get("max_age_hours", 12)))
    current = [p for p in new if len(p.text.split(" on X: ", 1)[-1]) >= MIN_LENGTH
               and dt.datetime.fromisoformat(p.created_at) >= too_old]
    # A long post the sheet could not read whole: the mirror is asked once; if that fails too
    # it is judged now on its first part, and looked at again later (retry() below)
    cut = [p for p in current if getattr(p, "cut_off", False)]
    still = [p for p in cut if not xfeed.whole(p)]
    if cut:
        print(f"  long posts cut off by X: {len(cut)}; read whole from the mirror: {len(cut) - len(still)}")
    for post in still:
        print(f"  ! {post.origin} {post.url}: only the start of the post; judged as it is")
        post.text += CUT_NOTE
    sent = _sent_before(state, memory)
    candidates, repeats = fold(current, sent)
    print(f"  new: {len(new)}; worth judging: {len(current)}; "
          f"same story as another post or an earlier alert: {len(repeats)}")
    for post in repeats:
        print(f"    repeat: {post.origin}: {post.text.split(' on X: ', 1)[-1][:70]}")

    # Whatever the cheap checks dropped is done with now; what goes to the AI
    # is done with once each bar it is judged by has seen it.
    done = {p.id for p in new} - {p.id for p in candidates}
    headlines = [e.get("headline", "") for e in sent if e.get("headline")]
    best: dict = {}                       # post id -> (post, score, headline, desk)

    def consider(post, value, headline, desk, bar):
        if value >= bar and value > best.get(post.id, (None, -1))[1]:
            best[post.id] = (post, value, headline, desk)

    tweets_done = set()
    general: dict = {}                    # post id -> the general desk's score
    techs: dict = {}                      # post id -> the Tech Desk's score
    if candidates:
        judged, tweets_done = national.score(candidates, (tweets_cfg.get("newsworthy") or "").strip(),
                                             state, {"alerted": sent}, log="x_test")
        for post, value, headline, _ in judged:
            general[post.id] = value
            consider(post, value, headline, "tweets", float(tweets_cfg.get("threshold", 7)))
        to_site(judged, everything, dry_run)

    tech_age = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=float(whole.get("max_age_hours", 6)))
    tech = [p for p in candidates if p.origin[1:].lower() in tech_accounts
            and dt.datetime.fromisoformat(p.created_at) >= tech_age]
    tech_done = {p.id for p in candidates if p not in tech}
    if tech:
        try:
            judged, missed, newly_dead = judge.score(tech, (whole.get("newsworthy") or "").strip(),
                                                     dead_models(state), already_sent=headlines)
            record_dead_models(state, newly_dead)
            for post, value, headline, _why in judged:
                techs[post.id] = value
                consider(post, value, headline, "tech", float(whole.get("threshold", 7)))
            tech_to_site(judged, general, dry_run)
            tech_done |= {p.id for p in tech} - {p.id for p in missed}
        except judge.AllModelsExhausted as exc:
            record_dead_models(state, exc.newly_dead)
            print(f"  ! no AI model is available: {exc}. Tried again next run.")
    done |= tweets_done & tech_done

    # judged on a cut-off text and under RETRY_BELOW: look for the whole text again later
    later = memory.setdefault("cut_retry", [])
    for post in still:
        if post.id in general or post.id in techs:
            top = max(general.get(post.id, 0), techs.get(post.id, 0))
            if top < RETRY_BELOW and not any(e["id"] == post.id for e in later):
                later.append({"id": post.id, "first": dt.datetime.now(dt.timezone.utc).isoformat(),
                              "national": general.get(post.id), "tech": techs.get(post.id)})
    retry(later, everything, whole, tweets_cfg, tech_accounts, state, sent, headlines, consider, dry_run)

    # The AI judged each post on its own; two accounts telling one story in
    # this run still fold to the higher-scored one.
    rows = []
    for row in sorted(best.values(), key=lambda r: -r[1]):
        if not any(_alike(_words(row[0]), _words(kept[0])) for kept in rows):
            rows.append(row)
    for post, value, headline, desk in rows:
        print(f"  SEND {value:g} [{desk}] {post.origin}: {headline}")

    if rows and not dry_run:
        subject, body = build_email(rows)
        try:
            email_out.send(subject, body, recipient_env=RECIPIENT, sender_name=SENDER_NAME)
        except Exception as exc:                                # noqa: BLE001
            print(f"  ! email failed ({exc}); these are tried again next run")
            done -= {r[0].id for r in rows}
        else:
            done |= {r[0].id for r in rows}
            now = dt.datetime.now(dt.timezone.utc)
            cutoff = (now - dt.timedelta(hours=SENT_HOURS)).isoformat()
            memory["alerted"] = [e for e in memory.get("alerted") or [] if e.get("at", "") >= cutoff]
            memory["alerted"] += [{"at": now.isoformat(), "headline": r[2], "url": r[0].url,
                                   "words": sorted(_words(r[0]))} for r in rows]

    if not dry_run:
        memory["seen"] = (seen_list + sorted(done))[-MEMORY:]
        memory["last_run"] = dt.datetime.now(dt.timezone.utc).isoformat()
        save_state(state)
    rest_to_site(new, done, set(general) | set(techs), too_old, dry_run)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="score and print, send nothing, save nothing")
    return run(parser.parse_args().dry_run)


if __name__ == "__main__":
    sys.exit(main())
