"""The Supreme Court's press releases (site_sources.sci_press) and "soon" sources, without the network.

    python -m tests.test_sci_press
"""
import datetime as dt
import types

from tracker import judge, site_sources as S

SCI = S.SCI
opened = []


def box(slugs):
    items = "".join(f'<li><a href="{SCI}{s}/">Press Release: The Supreme Court says {s}</a></li>' for s in slugs)
    return f'<div class="gen-list"><ul>{items}</ul><a href="/press-release/">View All</a></div><div class="gen-list"><ul><li><a href="{SCI}accessibility/">Accessibility</a></li></ul></div>'


def page(slugs):
    items = "".join(f'<div class="awardContent"><h2><a href="{SCI}{s}/">Press Release: The Supreme Court says {s}</a></h2><p>x</p><a href="{SCI}{s}/">View Details</a></div>' for s in slugs)
    return f'<div class="news-style-1 row news">{items}</div>'


def release(day):
    when = f'<div class="meta-info"><strong>Publish Date:</strong> {day}</div>' if day else ""
    return f'<div id="row-content"><h1>t</h1>{when}<p>SUPREME COURT OF INDIA</p><p>PRESS RELEASE</p><p>What the court said.</p><a class="btn">Click here</a></div>'


def world(home, listed, days, known):
    opened.clear()

    def get(url, **_):
        if url == SCI:
            text = box(home) if home is not None else "<p>down</p>"
        elif url == SCI + "press-release/":
            text = page(listed) if listed is not None else "<p>changed</p>"
        else:
            slug = url[len(SCI):].strip("/")
            opened.append(slug)
            if days.get(slug) == "fail":
                raise RuntimeError("503")
            text = release(days.get(slug))
        return types.SimpleNamespace(text=text)
    S._get = get
    S.website.known = lambda ids, sources: {"known": {f"site:{S.SCI_PRESS}|{SCI}{k}/" for k in known}, "started": {f"official|{S.SCI_PRESS}"}}
    return {r["key"][len(SCI):].strip("/"): r for r in S.sci_press()}


many = [f"release-number-{n}" for n in range(8)]
# a release only on the home page is found; the ones already known are not opened again
got = world(["fresh-one"] + many, many, {"fresh-one": "December 24, 2026"}, many)
assert opened == ["fresh-one"] and got["fresh-one"]["date"] == dt.date(2026, 12, 24)
assert got["fresh-one"]["detail"] == "What the court said." and got["fresh-one"]["title"] == "The Supreme Court says fresh-one"
assert "accessibility" not in got and len(got) == 9
# an old release that moves up is dated, so run() keeps it quiet; with no date, its place decides
got = world(many, many + ["old-one"], {"old-one": "September 25, 2026"}, many)
assert got["old-one"]["date"] == dt.date(2026, 9, 25)
got = world(many, many + ["old-one"], {}, many)
assert got["old-one"]["settle"] is True
got = world(["fresh-one"] + many, many, {"fresh-one": "fail"}, many)      # its page will not open: still news
assert got["fresh-one"]["date"] is None and "settle" not in got["fresh-one"]
# either list alone is enough; neither is an error
assert len(world(None, many, {}, many)) == 8 and len(world(many, None, {}, many)) == 8
try:
    world(None, None, {}, [])
    raise SystemExit("an empty site passed for a good reading")
except RuntimeError:
    pass

# "soon": judged between the hourly looks; the other rows go on waiting
asked = []


def score(lot, *_, **__):
    asked.append([p.id for p in lot])
    return [(p, 7, "h", "w") for p in lot], [], set()


judge.score = score
S.website.known = lambda ids, sources: {"known": set(), "started": set(sources)}
S.website._cfg = lambda: {"ai_hourly": True, "newsworthy": "x"}
S.website.general_on = lambda: False


class At(dt.datetime):
    minute_now = 40

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 24, 14, cls.minute_now, tzinfo=tz)


S.dt = types.SimpleNamespace(datetime=At, date=dt.date, timedelta=dt.timedelta, timezone=dt.timezone)
from tracker import main                                              # noqa: E402
main.load_state, main.save_state = (lambda: {}), (lambda s: None)
row = lambda i, **k: {"id": i, "grp": "official", "source": k.pop("source", "UGC"), "sub": "", "title": i, "body": "", "url": "", **k}
out = S._screen([row("a"), row("b", soon=True, source=S.SCI_PRESS)], False)
assert asked == [["b"]] and [r["id"] for r in out] == ["b"] and out[0]["score"] == 7
asked.clear()
assert S._screen([row("a")], False) == [] and asked == []
At.minute_now = 5
asked.clear()
S._screen([row("a"), row("b", soon=True, source=S.SCI_PRESS)], False)
assert sorted(x for lot in asked for x in lot) == ["a", "b"]
print("test_sci_press: ok")
