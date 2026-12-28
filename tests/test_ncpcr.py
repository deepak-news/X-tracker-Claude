"""NCPCR's What's New (site_sources.ncpcr_whats_new) and "any_date", without the network.   python -m tests.test_ncpcr"""
import datetime as dt
import types

from tracker import site_sources as S


def tr(title, day, href, size="195 KB"):
    return (f'<tr><td>1</td><td><a class="down_cv" href="{href}"><img alt=""><span>{title}</span><span class="sr-only">(PDF, opens in a new tab)</span></a>'
            f'<span class="new-document-badge">New <span class="sr-only visually-hidden">document</span></span></td><td>{day}</td>'
            f'<td><a href="{href}"><span>{size}</span><span class="sr-only"> - {title} (opens in a new tab)</span></a></td></tr>')


def read(*rows):
    S._get = lambda url, **_: types.SimpleNamespace(text="<table><tr><th>S.No</th><th>Title</th></tr>" + "".join(rows) + "</table>")
    return S.ncpcr_whats_new()


P = "https://ncpcr.gov.in/public/viewPdf/"
old = [tr("Filling up of posts of Registrar", "15-01-2026", P + "a.pdf"), tr("SOP for public input", "24-06-2026", "https://ncpcr.gov.in/suggestion/", "")]
base = {r["key"] for r in read(*old)}
assert len(base) == 2
one = read(*old)[0]
assert one["title"] == "Filling up of posts of Registrar" and one["detail"] == "Dated Jan 15, 2026. PDF, 195 KB" and one["date"] == dt.date(2026, 1, 15)
new = lambda *rows: [r for r in read(*rows) if r["key"] not in base]
assert len(new(*old, tr("Filling up of posts of Registrar", "08-06-2026", P + "b.pdf"))) == 1          # a title used before, a new notice
assert len(new(*old, tr("Draft guidelines on gaming", "18-12-2026", "https://ncpcr.gov.in/suggestion/", ""))) == 1   # a link used before
assert len(new(*old, tr("Filling up of posts of Registrar", "15-01-2026", P + "c.pdf"))) == 1          # same title and day, another paper
assert new(*old, old[0]) == [] and new(old[1], old[0]) == []                                            # listed twice, or in another order
assert new(tr("Filling up of posts of Registrar", "15-01-2026", P + "moved.pdf"), old[1]) == []         # only its address changed
assert read(tr("A paper", "20-12-2026", P + "a b.pdf"))[0]["url"] == P + "a%20b.pdf" and len(read(tr("Undated paper", "", P + "u.pdf"))) == 1
try:
    read()
    raise SystemExit("an empty table passed for a good reading")
except RuntimeError:
    pass

# "any_date": an old paper put up today is still news; without it, it goes in quietly
sent = []
S.website.enabled, S.website.send = (lambda: True), (lambda origin, items, **k: sent.extend(items))
S.relay.configured = lambda: False
S.fill_general = lambda dry: None
for flag in (True, False):
    S.website._cfg = lambda f=flag: {"send": True, "more": [{"source": "NCPCR", "reader": "ncpcr_whats_new", **({"any_date": True} if f else {})}]}
    sent.clear()
    S._get = lambda url, **_: types.SimpleNamespace(text="<table>" + tr("An old report", "15-06-2023", P + "r.pdf") + "</table>")
    S.run()
    assert sent[0]["quiet"] is (not flag) and sent[0]["date"] == "2023-06-15" and sent[0]["grp"] == "watch", (flag, sent)
print("test_ncpcr: ok")
