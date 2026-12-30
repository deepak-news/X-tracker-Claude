"""The X posts no AI scores, handed to the website for those who want every one (xdesk.rest_to_site, "site: x_every").
No network, no AI, no mail.   python -m tests.test_xevery"""
import copy
import datetime as dt
import os

from tracker import judge, national, sources
from tracker import xdesk as X

UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)
os.environ["X_TEST_MAIL_TO"] = "nobody@example.org"
CFG = {"send": True}
X.WATCHLIST = type("W", (), {"read_text": staticmethod(lambda: "national: {threshold: 7, max_age_hours: 12, newsworthy: x}\nthreshold: 7\nmax_age_hours: 6\nnewsworthy: x\naccounts: [techfirm]\n")})()


def post(n, handle, text, hours=1.0):
    p = sources.Post(id=str(n), handle="X", text=f"@{handle} (Name) on X: {text}", url=f"https://x.com/{handle}/status/{n}",
                     created_at=(NOW - dt.timedelta(hours=hours)).isoformat(), likes=0, reposts=0, is_reply=False, is_repost=False, origin=f"@{handle}")
    p.cut_off = False
    return p


STORY = "The cabinet approves a new semiconductor plant in Gujarat worth twelve thousand crore"
POSTS = [post(1, "ministry", STORY, 3), post(2, "minister", STORY + " today", 2),          # 2 repeats 1
         post(3, "ministry", "Good morning", 1), post(4, "ministry", "", 1),                # too short; a picture alone
         post(5, "airline", "Flights to Leh are suspended until Friday because of heavy snowfall", 1),     # the AI: old news
         post(6, "court", "The bench reserves its verdict in the spectrum pricing appeal after final hearing", 1),   # the AI skips it: waits
         post(7, "techfirm", "We are opening a second chip design centre in Hyderabad next month", 1),     # judged by one desk, not yet by the other
         post(8, "ministry", "Happy birthday", 13), post(9, "ministry", "Seen before, some time ago", 1)]


def run(every, posts=POSTS, known=frozenset(), mail_fails=False, start=("x:9",), tech_down=True, dry=False, tech_score=4.0, unjudged=("x:6",)):
    """One run: (what the website got, the memory it left, the mails, what the AI was shown)."""
    got, mails, shown, asked = [], [], [], []
    state = {"x_test": {"seen": list(start)}} if start else {}
    saved = []
    CFG.pop("x_every", None)
    if every is not None:
        CFG["x_every"] = every
    X.xfeed.enabled, X.xfeed.posts = (lambda: True), (lambda: copy.deepcopy(posts))
    X.load_state, X.save_state = (lambda: state), (lambda s: saved.append(copy.deepcopy(s)))
    X.website._cfg, X.website.enabled = (lambda: CFG), (lambda: True)
    X.website.send = lambda origin, items, **k: got.extend({**it, "view": k.get("view"), "dry": k.get("dry_run")} for it in items)
    X.website.known = lambda ids, srcs: asked.append(ids) or (None if known is None else {"known": set(known), "started": set()})

    def score(batch, *a, **k):
        shown.extend(p.id for p in batch)
        settled = {p.id for p in batch} - set(unjudged)
        return [(p, {"x:1": 8.0, "x:7": 5.0}.get(p.id, 3.0), "A headline", "why") for p in batch if p.id not in ("x:5", *unjudged)], settled
    national.score = score

    def tech(batch, *a, **k):
        if tech_down:
            raise judge.AllModelsExhausted("none left", set())
        return [(p, tech_score, "", "") for p in batch], [], set()
    judge.score = tech

    def send(subject, body, **k):
        mails.append((subject, body))
        if mail_fails:
            raise OSError("no")
    X.email_out.send = send
    assert X.run(dry) == 0
    memory = copy.deepcopy(saved[-1]["x_test"]) if saved else None
    for entry in (memory or {}).get("alerted") or []:
        entry.pop("at")
    (memory or {}).pop("last_run", None)
    return got, memory, mails, shown, asked


off, memory, mails, shown, asked = run(None)
judged = {"x:1": 8.0, "x:7": 5.0}
assert {i["id"]: i["score"] for i in off} == judged and asked == [] and len(mails) == 1        # as it was before Dec 30
assert run(False)[:4] == (off, memory, mails, shown)
on, memory_on, mails_on, shown_on, asked = run(True)
extra = {i["id"]: i for i in on if i["id"] not in judged}
assert [i for i in on if i["id"] in judged] == off and (memory_on, mails_on, shown_on) == (memory, mails, shown)      # nothing else is different
assert {k: v["event"] for k, v in extra.items()} == {"x:2": "Repeats another story", "x:3": "Short post, not scored", "x:4": "Short post, not scored",
                                                    "x:5": "Repeats another story"}
assert all(i["score"] == 0.0 and i["view"] == "national" and i["grp"] == "official" and i["source"] == "X" and not i["headline"] for i in extra.values())
assert extra["x:2"]["sub"] == "@minister" and extra["x:2"]["title"] == STORY + " today" and extra["x:4"]["title"] == "A post with no words"
# 6 waits for the AI, 7 has its score, 8 is too old, 9 was here before; the memory still waits for 6 and 7
assert set(memory["seen"]) == {"x:9", "x:1", "x:2", "x:3", "x:4", "x:5", "x:8"}
# finished with only now, but the website has it from an earlier run with its real score: no 0 over it
assert {i["id"] for i in run(True, known={"x:5"})[0]} - set(judged) == {"x:2", "x:3", "x:4"}
assert {i["id"] for i in run(True, known=None)[0]} == set(judged)
# the next run: 7 has both its scores now, 6 still waits, and what was handed over is not handed over again
again = run(True, start=tuple(memory["seen"]), tech_down=False)
assert {i["id"] for i in again[0]} == {"x:7"} and again[4] == [], again[0]
# the general desk's AI fails, the Tech Desk gives 8 and it is mailed: that post has been judged, and is no repeat
one_desk = run(True, posts=[POSTS[6]], tech_down=False, tech_score=8.0, unjudged=("x:6", "x:7"))
assert len(one_desk[2]) == 1 and "x:7" in one_desk[1]["seen"] and one_desk[0] == [], one_desk[0]
# nothing to judge at all: the short ones still go
assert {i["id"] for i in run(True, posts=[POSTS[2]])[0]} == {"x:3"}
# a mail that fails, a first run, a dry run
failed = run(True, mail_fails=True)
assert "x:1" not in failed[1]["seen"] and {i["id"] for i in failed[0]} == {i["id"] for i in on}
assert run(True, start=())[0] == []
dry = run(True, dry=True)
assert dry[1] is None and dry[2] == [] and dry[4] == [] and all(i["dry"] for i in dry[0]) and len(dry[0]) == len(on)
print("test_xevery: ok")
