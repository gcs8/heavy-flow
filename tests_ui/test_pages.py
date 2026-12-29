"""What a reader sees and does, held against the API's own answers."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import PROVIDERS
from tests_ui.conftest import HOUR, NASTY, Flows, Site, last_hour, ready, received

Open = Callable[..., Page]
EASTERN = ZoneInfo("America/New_York")


def text(value: str) -> str:
    return " ".join(value.replace("\u00a0", " ").split())


def short(v: float) -> str:
    return f"{v:.0f}" if v >= 100 else re.sub(r"\.0$", "", f"{v:.1f}") if v >= 10 else f"{v:.1f}"


def scaled(value: float, units: str, base: str) -> str:
    """The page's own rounding, written down a second time."""
    if not value:
        return "0"
    for power, unit in zip(range(3 * len(units.split()), 0, -3), units.split()):
        if value >= 10**power * 0.9995:
            return f"{short(value / 10**power)} {unit}"
    return f"{round(value)} {base}"


def size(value: float) -> str:
    return scaled(value, "PB TB GB MB kB", "B")


def rate(value: float) -> str:
    return scaled(value, "Tb/s Gb/s Mb/s kb/s", "b/s")


def count(value: float) -> str:
    return next((short(value / d) + u for d, u in ((1e9, "B"), (1e6, "M")) if value >= d), short(value / 1e3) + "k" if value >= 1e4 else f"{round(value):,}")


def utc(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%HZ")


def arrived(page: Page, address: Any) -> None:
    """The address changed, and the page has reacted. The answer may still be on its way."""
    page.wait_for_url(address)
    page.wait_for_timeout(50)


def amounts(page: Page) -> list[str]:
    """The figure of each track, without the one at the playhead."""
    return [text(x) for x in page.locator(".tr:not(.ruler):not(.rec) .amt").evaluate_all("all => all.map(x => x.firstChild.textContent)")]


def bars(page: Page, track: int, half: str = ":not(.gl):not(.dn)") -> dict[int, float]:
    """Height of each bar in one half of a track. 1 is the tallest bar of both halves."""
    d = page.locator(".tr:not(.ruler):not(.rec) .ln svg").nth(track).locator(f"path{half}").get_attribute("d") or ""
    return {int(float(x)): abs(float(height)) / 0.94 for x, height in re.findall(r"M([\d.]+) 0h\.86v(-?[\d.]+)", d)}


def same_shape(drawn: dict[int, float], values: list[int | None], top: int = 0) -> bool:
    top = top or max(v or 0 for v in values)
    return set(drawn) == {i for i, v in enumerate(values) if v} and all(abs(drawn[i] - (values[i] or 0) / top) < 0.014 for i in drawn)


def playhead(page: Page, slot: int) -> str:
    page.locator("#play").evaluate("(x, v) => { x.value = v; x.dispatchEvent(new Event('input', { bubbles: true })); }", slot)
    ready(page)
    return text(page.locator("#lcd").inner_text())


# ---- the numbers

def test_a_picked_range_is_added_up(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/mix?last=24h")
    ready(page)
    answer = site.api("/api/overview", last="24h", hosts=5)
    start = datetime.fromisoformat(answer["slots"]["start"][3])
    lane = page.locator("[data-lane]").first.bounding_box()
    at = lambda slot: (lane["x"] + lane["width"] * (slot + 0.5) / 24, lane["y"] + lane["height"] / 2)
    page.mouse.move(*at(9))
    page.mouse.down()
    page.mouse.move(*at(3), steps=4)
    page.mouse.up()
    ready(page)
    big, title = page.locator("#lcd .big"), page.locator(".ins h2").first
    assert text(big.inner_text()) == size(sum(answer["total"]["track"][3:10]))
    first = next(n for n in answer["networks"] if n["status"] != "no_traffic")
    assert text(page.locator("[data-at='1']").inner_text()) == size(sum(first["track"][3:10]))
    edges = site.api("/api/edges", start=utc(start), end=utc(start + 7 * HOUR), limit=6)["edges"]
    expect(title).to_have_text("Loudest pairs in this range")
    assert [text(x) for x in page.locator("#at b").all_inner_texts()][:6] == [size(e["bytes"]) for e in edges]
    # Another scale draws the page again. The range stays, and shift goes on from it.
    page.locator("[data-scale=same]").click()
    ready(page)
    expect(title).to_have_text("Loudest pairs in this range")
    for _ in range(3):
        page.locator("#play").press("Shift+ArrowLeft")
    assert text(big.inner_text()) == size(sum(answer["total"]["track"][:10]))
    page.locator("#play").press("ArrowLeft")  # at the left end already
    expect(title).to_have_text("Loudest pairs this hour")
    page.locator("#play").press("Shift+ArrowRight")
    assert text(big.inner_text()) == size(sum(answer["total"]["track"][:2]))
    page.locator("#play").press("Escape")
    expect(title).to_have_text("Loudest pairs this hour")
    # A rate is an average, not a sum.
    page = open_page(f"{site.url}/#/explore?t=24h&m=r")
    ready(page)
    page.focus("#play")
    page.keyboard.press("Home")
    hour = [site.api("/api/explore", start=utc(start + (i - 3) * HOUR), end=utc(start + (i - 2) * HOUR))["total"]["bytes"] for i in range(3)]
    for _ in range(2):
        page.keyboard.press("Shift+ArrowRight")
    shown = text(page.locator("#lcd .big").inner_text())
    assert shown == rate(sum(hour) * 8 / (3 * 3600)), hour



@pytest.mark.parametrize("last", [pytest.param("24h", marks=pytest.mark.extra), "7d"])
def test_mix_shows_what_the_api_says(site: Site, flows: Flows, open_page: Open, last: str) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/mix?last={last}")
    ready(page)
    answer = site.api("/api/overview", last=last, hosts=5)
    networks = [n for n in answer["networks"] if n["status"] != "no_traffic"]
    if more := page.locator("[data-more]").count():
        page.locator("[data-more]").click()
        networks = answer["networks"]
    assert more == 0 or len(networks) > 12
    assert amounts(page) == [size(answer["total"]["bytes"]), *("unseen" if n["status"] == "cannot_see" else size(n["bytes"]) for n in networks)]
    assert same_shape(bars(page, 0), answer["total"]["track"])
    assert size(answer["total"]["bytes"]) in text(page.locator(".told").inner_text())
    for slot in (0, len(answer["total"]["track"]) // 2, len(answer["total"]["track"]) - 1):
        value, shown = answer["total"]["track"][slot], playhead(page, slot)
        start = datetime.fromisoformat(answer["slots"]["start"][slot])
        assert text(page.locator("#lcd .big").inner_text()) == (size(value) if value is not None else "no data")
        assert start.astimezone(EASTERN).strftime("%a") in shown and re.search(rf"\b{int(start.astimezone(EASTERN).strftime('%I'))}\b", shown)
        edges = site.api("/api/edges", start=utc(start), end=utc(start + HOUR), limit=6)["edges"]
        assert [text(x) for x in page.locator("#at b").all_inner_texts()] == [size(e["bytes"]) for e in edges]
        assert [x.split(",")[0] for x in page.locator("#at small").all_inner_texts()] == [e["service"]["label"] for e in edges]


@pytest.mark.parametrize("address,params", [
    ("", {}),
    pytest.param("?by=a", {"by": "a"}, marks=pytest.mark.extra),
    pytest.param("?a=n:storage&by=pair", {"a": "network:storage", "by": "pair"}, marks=pytest.mark.extra),
    ("?a=h:test-nas&b=n:docker,n:servers&t=7d&by=bip", {"a": "host:test-nas", "b": ["network:docker", "network:servers"], "last": "7d", "by": "b_ip"}),
    ("?a=n:storage&dir=ab&svc=-2049&m=p", {"a": "network:storage", "direction": "a_to_b", "service": "-2049", "unit": "packets"}),
    ("?a=i:10.200.4.0/24&dir=ba&proto=tcp&m=r&by=b", {"a": "ip:10.200.4.0/24", "direction": "b_to_a", "protocol": "tcp", "unit": "rate", "by": "b"}),
    ("?by=net&t=30d", {"by": "network_pair", "last": "30d"}),
    ("?by=exp", {"by": "exporter"}),
    ("?a=h:test-media&by=cport", {"a": "host:test-media", "by": "client_port"}),
    ("?b=n:internet&by=b&exp=192.0.2.2", {"b": "network:internet", "by": "b", "exporter": "192.0.2.2"}),
])
def test_explore_shows_what_the_api_says(site: Site, flows: Flows, open_page: Open, address: str, params: dict[str, Any]) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore{address}")
    ready(page)
    answer = site.api("/api/explore", **{"last": "24h", "limit": 8} | params)
    assert answer["status"] == "ok"
    lead = {"packets": lambda x: count(x["packets"]), "rate": lambda x: rate(x["bits_per_second"])}.get(params.get("unit", ""), lambda x: size(x["bytes"]))
    rows = [answer["total"], *answer["groups"], *([answer["rest"]] if answer["rest"] else [])]
    assert amounts(page) == [lead(x) for x in rows]
    names = page.locator("[data-only]").all_inner_texts()
    if answer["groups"][0]["type"] in ("service", "host", "client_port"):
        assert names == [g["label"] for g in answer["groups"] if g["item"]]
    said = text(page.locator(".say").inner_text())
    assert size(answer["total"]["bytes"]) in said and rate(answer["total"]["bits_per_second"]) in said
    if answer["rest"]:
        assert text(page.locator(".tr:not(.rec) .nm").last.inner_text()) == f"{answer['rest']['count']} smaller one{'s' if answer['rest']['count'] > 1 else ''}"
    there, back = (answer["total"][way]["track"] if answer["total"].get(way) else [] for way in ("a_to_b", "b_to_a"))
    both = "direction" not in params and any(back)
    assert page.locator(".tr.master path.dn").count() == int(both)
    if both:
        # The way back hangs down, on the same scale.
        top = max(v or 0 for v in there + back)
        assert same_shape(bars(page, 0), there, top) and same_shape(bars(page, 0, ".dn"), back, top)
    else:
        assert same_shape(bars(page, 0), back if params.get("direction") == "b_to_a" else there)


def test_host_shows_what_the_api_says(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/solo/test-nas")
    ready(page)
    answer = site.api("/api/hosts/test-nas", last="24h", limit=8)
    assert amounts(page) == [size(x["bytes"]) for x in (answer["total"], *answer["groups"], answer["rest"])]
    assert [x.split(",")[0] for x in page.locator(".tr:not(.master):not(.rec) .nm + small").all_inner_texts()][:8] == [g["service"]["label"] for g in answer["groups"]]
    # Without a name it opens the busiest host.
    page = open_page(f"{site.url}/#/solo")
    page.wait_for_url(re.compile("#/solo/."))
    busiest = next(t for t in site.api("/api/talkers", of="-network:internet", last="24h", limit=1)["talkers"])
    expect(page.locator("h1")).to_contain_text(busiest["label"])


def test_year_shows_what_the_api_says(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("long")
    page = open_page(f"{site.url}/#/year")
    ready(page)
    answer = site.api("/api/year")
    networks = [n for n in answer["networks"] if n["status"] != "no_traffic"]
    assert amounts(page) == [size(answer["total"]["bytes"]), *("unseen" if n["status"] == "cannot_see" else size(n["bytes"]) for n in networks)]
    assert same_shape(bars(page, 0), answer["total"]["track"])
    track = [v or 0 for v in answer["total"]["track"]]
    best = datetime.fromisoformat(answer["slots"]["start"][track.index(max(track))]).astimezone(EASTERN)
    expect(page.locator("h1")).to_have_text(f"The loudest day was {best:%A}, {best:%b} {best.day}")
    # A phone gets weeks. They must add up to the same total.
    phone = open_page(f"{site.url}/#/year", width=390, height=844)
    ready(phone)
    assert amounts(phone) == amounts(page)
    weeks = [track[max(0, end - 7):end] for end in range(len(track), 0, -7)][::-1]
    assert same_shape(bars(phone, 0), [sum(w) for w in weeks])


# ---- why something is empty


def test_young_data(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("young")
    began = flows.start.astimezone(EASTERN)
    for view in ("mix", "explore", "solo/test-nas", "year"):
        page = open_page(f"{site.url}/#/{view}")
        ready(page)
        said = text(page.locator(".told").inner_text())
        assert "Only one device reports: Test Switch B" in said, view
        assert "recording started" in said and f"{int(began.strftime('%I'))} {began:%p}" in said, view
        assert page.locator(".tag", has_text="not recording yet").count() > 0, view
    expect(page.locator("h1")).to_have_text(re.compile("^The tape started on "))
    assert page.locator("[data-reach]").count() == 0  # one day is no reason to zoom in


def test_year_since_the_start(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/year")
    page.locator("[data-reach=start]").click()
    ready(page)
    assert "since=start" in page.url and page.locator("#play").get_attribute("max") in ("8", "9")  # 9 days touch 9 or 10 dates
    # Shared, it opens the same.
    other = open_page(page.url)
    ready(other)
    other.wait_for_selector("#play[max='8'], #play[max='9']")


def test_first_day_without_names(nameless_site: Site, flows: Flows, open_page: Open) -> None:
    """One switch, a few hours, and no host file: how it starts in production."""
    flows.load("young")
    page = open_page(f"{nameless_site.url}/")
    ready(page)
    expect(page.locator(".told")).to_contain_text("Only one device reports: 192.0.2.3")
    page.locator("[data-nav=solo]").click()
    page.wait_for_url(re.compile(r"#/solo/10\."))
    ready(page)
    expect(page.locator("h1")).to_have_text(re.compile(r"^10\.200\.\d+\.\d+ moved "))
    expect(page.locator(".told")).to_contain_text("No name on file")
    page.goto(f"{nameless_site.url}/#/explore?b=n:internet&by=b")
    ready(page)
    assert page.locator("[data-only]").count() > 3


def test_each_empty_answer_says_why(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    gap, before = f"{stamp(flows.gap[0])}_{stamp(flows.gap[1])}", f"{stamp(flows.start - 20 * HOUR)}_{stamp(flows.start - 10 * HOUR)}"
    page = open_page(f"{site.url}/#/explore")
    for address, headline, display in (
        ("a=h:test-nas&b=h:test-phone", "None seen between test-nas and test-phone", "0"),
        (f"t={gap}", "No data: nobody was counting in this whole range", "no data"),
        (f"t={before}", "Recording only started on", "not yet"),
        ("a=n:lonely&b=n:internet", "Out of sight: lonely and the internet", "not visible"),
    ):
        page.goto(f"{site.url}/#/explore?{address}")
        expect(page.locator("h1")).to_contain_text(headline)
        ready(page)
        expect(page.locator("#lcd .big")).to_have_text(display)


def test_gone_is_not_the_same_as_never_recorded(site: Site, flows: Flows, open_page: Open) -> None:
    """Raw flows are kept for 30 days, and the rollup remembers that there were some before."""
    flows.load("long")
    # Part of the range is gone: say how much, and offer what is left.
    page = open_page(f"{site.url}/static/icon.svg")
    gone = received(page, "/api/explore", lambda: page.goto(f"{site.url}/#/explore?b=i:198.51.100.41&t=365d&by=a"))["period"]["hours"]["not_kept"]
    ready(page)
    expect(page.locator(".low").first).to_have_text(f"{'About ' if gone % 24 else ''}{round(gone / 24)} of the 365 days asked for are gone: this data is kept for 30 days")
    expect(page.locator(".ss")).to_contain_text("Last year, to")
    expect(page.locator(".ss")).to_contain_text("of the 365 days.")
    kept = received(page, "/api/explore", page.locator("[data-kept]").click)
    expect(page.locator(".low", has_text="are gone")).to_have_count(0)
    ready(page)
    assert amounts(page)[0] == size(kept["total"]["bytes"]) and kept["period"]["hours"]["not_kept"] <= 1 and kept["period"]["hours"]["asked"] >= 719


def test_silent_switch_and_gap(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/mix?last=7d")
    ready(page)
    said = text(page.locator(".told").inner_text())
    assert "Test Switch B is silent" in said and "3 hours without data: nothing was recorded" in said
    slots = site.api("/api/overview", last="7d", hosts=0)["slots"]["state"]
    assert "A gap, not a quiet time" in playhead(page, slots.index("no_data"))
    assert set(page.locator("[data-at]").all_inner_texts()) <= {"no data", ""}
    assert "Reads low" in playhead(page, len(slots) - 1)
    # The one that should send stays in sight. The one that is off on purpose waits behind a line.
    shown = page.locator(".rec .hd:visible")
    top, bottom, folded = [text(x) for x in shown.all_inner_texts()]
    assert top == "Test Switch A recording" and bottom.startswith("Test Switch B silent since") and folded == "1 with export off"
    page.locator(".fold").press("Enter")
    expect(shown.nth(3)).to_contain_text("export is off")
    expect(page).to_have_url(re.compile(r"#/mix\?last=7d&off=1$"))
    # Another view and another question keep it open, and so does a shared link.
    page.locator("[data-nav=explore]").click()
    ready(page)
    page.locator("[data-scale=same]").click()
    expect(shown).to_have_count(4)
    other = open_page(page.url)
    ready(other)
    assert other.locator(".rec .hd:visible").count() == 4
    other.locator(".fold").click()
    expect(other.locator(".rec .hd:visible")).to_have_count(3)
    expect(other).to_have_url(re.compile(r"#/explore\?scale=same$"))


def test_suggestions_open_while_the_switch_status_loads(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    site.slow = {"/api/status": 1.5, "/api/suggest": 2.5}
    page = open_page(f"{site.url}/#/explore")
    ready(page)
    with page.expect_response(lambda response: "/api/status" in response.url):
        page.locator("#in-a").click()
    expect(page.get_by_role("option").first).to_be_visible()


def test_too_broad_offers_a_smaller_question(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?by=pair&t=365d", quiet=True)
    expect(page.locator("[data-state=refused]")).to_contain_text("at a time")
    expect(page.locator("[data-state=refused] .big")).to_have_text("Too much to ask at once")
    page.locator("[data-shorter]").click()
    ready(page)
    assert "by=pair" in page.url and page.locator("[data-only]").count() == 8
    page.goto(f"{site.url}/#/explore?a=h:nobody")
    expect(page.locator("[data-state=refused]")).to_contain_text("nobody")
    page.goto(f"{site.url}/#/solo/nobody")
    expect(page.locator("[data-state=refused]")).to_contain_text("No host has this name")


def test_failures_are_not_silence(site: Site, dead_site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    for view in ("mix", "explore", "solo/test-nas", "solo", "year"):
        page = open_page(f"{dead_site.url}/#/{view}", quiet=True)
        expect(page.locator("[data-state=failed]")).to_contain_text("This is not the same as no traffic")
        assert page.locator(".deck").count() == 0
    expect(page.locator("#health")).to_contain_text("Cannot check for new flows")
    # One failed panel leaves the rest standing, and can be asked again.
    site.broken["/api/edges"] = (502, "<h1>Bad gateway</h1>")
    page = open_page(f"{site.url}/#/mix", quiet=True)
    expect(page.locator("#at [data-state=unreachable]")).to_contain_text("error 502")
    assert page.locator(".deck .tr").count() > 8
    site.broken.clear()
    page.locator("#at [data-retry]").click()
    expect(page.locator("#at li").first).to_contain_text("to")
    # Switching the window into a failure must not redraw the old answer on scale change or resize.
    site.broken.clear()
    page = open_page(f"{site.url}/#/mix?last=24h", quiet=True)
    ready(page)
    site.broken["/api/overview"] = (502, "broken")
    page.locator("[data-window='7d']").click()
    expect(page.locator("[data-state=unreachable]")).to_be_visible()
    page.locator("[data-scale=same]").click()
    page.set_viewport_size({"width": 1200, "height": 900})
    page.wait_for_timeout(250)
    assert page.locator(".deck").count() == 0 and page.locator("[data-state=unreachable]").is_visible()
    # A login page instead of an answer.
    site.broken["/api/overview"] = (200, "<html>Sign in</html>")
    page = open_page(f"{site.url}/#/mix", quiet=True)
    expect(page.locator("[data-state=unreachable]")).to_contain_text("sign-in may have expired")
    # Without the status, the numbers still show, with a warning.
    site.broken = {"/api/status": (500, "")}
    page = open_page(f"{site.url}/#/mix", quiet=True)
    expect(page.locator(".told")).to_contain_text("Could not check which devices report")
    assert page.locator(".deck .tr").count() > 8


def test_slow_question_can_be_cancelled(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    site.slow["/api/year"] = 6
    page = open_page(f"{site.url}/#/year", ticking=True)
    expect(page.locator("[data-state=loading]")).to_contain_text("Reading a year of traffic")
    expect(page.locator("[data-state=loading]")).to_contain_text("1 second so far")
    page.locator("[data-cancel]").click()
    expect(page.locator("[data-state=cancelled]")).to_contain_text("You stopped this question")
    site.slow.clear()
    page.locator("[data-retry]").click()
    ready(page)
    assert page.locator(".deck").count() == 1


def test_a_new_question_replaces_the_old_one(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?a=n:docker")
    ready(page)
    stopped = []
    page.on("requestfailed", lambda request: stopped.append(request.url))
    site.slow["/api/explore"] = 0.9
    page.locator("[data-time='7d']").click()
    page.wait_for_timeout(300)
    site.slow.clear()
    page.locator("[data-dir=ab]").click()
    ready(page)
    page.wait_for_timeout(1000)
    assert any("last=7d&by" in url and "direction=both" in url for url in stopped)
    total = site.api("/api/explore", a="network:docker", direction="a_to_b", last="7d")["total"]["bytes"]
    assert amounts(page)[0] == size(total)
    # The same between views: a late year must not land on another page.
    site.slow["/api/year"] = 0.6
    page.locator("[data-nav=year]").click()
    page.wait_for_timeout(200)
    page.locator("[data-nav=mix]").click()
    ready(page)
    page.wait_for_timeout(800)
    assert "loudest" in page.locator("h1").inner_text() and page.locator("[data-reach]").count() == 0


# ---- using it


def test_explore_by_keyboard(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore")
    ready(page)
    keys, focused = page.keyboard, lambda: page.evaluate("document.activeElement.id")
    page.focus("#in-a")
    keys.type("test-n")
    keys.press("Enter")  # faster than the list: it must wait for its own text
    expect(page.locator("h1")).to_contain_text("test-nas moved")
    assert "a=h:test-nas" in page.url and focused() == "in-a"
    keys.type("10.200.1.0/24")
    keys.press("Enter")
    arrived(page, re.compile("i:10.200.1.0/24"))
    keys.press("Backspace")
    arrived(page, re.compile("a=h:test-nas$"))
    page.focus("#in-b")
    keys.type("dock")
    expect(page.get_by_role("option").first).to_contain_text("docker")
    keys.press("Enter")
    arrived(page, re.compile("b=n:docker"))
    keys.type("-test-media")
    keys.press("Enter")
    expect(page.locator("h1")).to_contain_text("docker except test-media")
    keys.type("smb")
    keys.press("Enter")
    expect(page.locator("h1")).to_contain_text("of SMB (445)")
    assert "svc=445" in page.url
    page.focus("[data-flip=s0]")
    keys.press("Delete")
    arrived(page, lambda url: "svc" not in url)
    page.focus("[data-dir=ab]")
    keys.press("Enter")
    expect(page.locator("h1")).to_contain_text("test-nas sent")
    page.locator("[data-swap]").click()
    arrived(page, re.compile("a=n:docker.*b=h:test-nas.*dir=ba"))
    ready(page)
    # The playhead: arrows move it, shift picks a range, and the range opens.
    page.focus("#play")
    keys.press("Home")
    for _ in range(4):
        keys.press("Shift+ArrowRight")
    ready(page)
    page.locator("#lcd .go").click()
    first = last_hour() - 24 * HOUR
    arrived(page, re.compile(f"t={stamp(first)}_{stamp(first + 5 * HOUR)}"))


def test_a_click_on_a_row_keeps_the_filters(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?a=n:storage&dir=ab&by=a")
    ready(page)
    group = site.api("/api/explore", last="24h", a="network:storage", direction="a_to_b", by="a", limit=8)["groups"][0]
    page.locator("[data-only='0']").click()
    ready(page)
    expect(page.locator("h1")).to_contain_text(f"{group['label']} in storage sent {size(group['bytes'])}")
    assert "a=n:storage," in page.url
    expect(page.locator("[data-flip='a1']")).to_contain_text("and ")
    said = page.locator("h1").inner_text()
    again = open_page(page.url)
    expect(again.locator("h1")).to_have_text(said)
    # Out and in again is the same question. Without the network, the host is an item like any other.
    page.locator("[data-flip='a1']").click()
    expect(page.locator("[data-flip='a1']")).to_contain_text("not ")
    page.locator("[data-flip='a1']").click()
    expect(page.locator("h1")).to_have_text(said)
    page.locator("[data-flip='a0']").click()
    expect(page.locator("[data-flip='a0']")).to_contain_text("not ")
    page.locator("[data-flip='a0']").click()
    expect(page.locator("h1")).to_have_text(said)
    page.locator(".cp .cx").first.click()
    expect(page.locator(".cp")).to_have_count(1)
    expect(page.locator("[data-flip='a0']")).not_to_contain_text("and ")
    # Out, to the other side, reloaded and in again: still the NAS in storage.
    page = open_page(f"{site.url}/#/explore?a=n:storage,%2Bh:test-nas&dir=ab")
    ready(page)
    said = page.locator("h1").inner_text()
    page.locator("[data-flip='a1']").click()
    page.locator("[data-swap]").click()
    ready(page)
    page.reload()
    ready(page)
    page.locator("[data-flip='b1']").click()
    page.locator("[data-swap]").click()
    ready(page)
    expect(page.locator("[data-flip='a1']")).to_contain_text("and ")
    expect(page.locator("h1")).to_have_text(said)
    # One of several stays one of several.
    page = open_page(f"{site.url}/#/explore?a=n:storage,i:10.200.1.61")
    ready(page)
    said = page.locator("h1").inner_text()
    page.locator("[data-flip='a1']").click()
    expect(page.locator("[data-flip='a1']")).to_contain_text("not ")
    page.locator("[data-flip='a1']").click()
    expect(page.locator("h1")).to_have_text(said)
    assert "%2B" not in page.url
    # A service that was asked for by its port alone is not asked for twice.
    page = open_page(f"{site.url}/#/explore?svc=443&by=svc")
    ready(page)
    page.locator("[data-only='0']").click()
    ready(page)
    assert page.locator("[data-flip^='s']").count() == 1


def test_the_address_is_the_question(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore", permissions=["clipboard-read", "clipboard-write"])
    ready(page)
    headline = page.locator("h1")
    page.locator("[data-preset='0']").click()
    expect(headline).to_contain_text("The internet moved")
    ready(page)
    first = page.locator("[data-only='0']").inner_text()
    page.locator("[data-only='0']").click()
    expect(headline).to_contain_text(f"between {first} and the internet")
    page.locator("[data-copy]").click()
    expect(page.locator("[data-copy]")).to_have_text("Copied")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied == page.url
    said = headline.inner_text()
    page.locator("[data-undo]").click()
    expect(headline).to_contain_text("The internet moved")
    page.go_back()
    expect(headline).to_have_text(said)
    other = open_page(copied)
    expect(other.locator("h1")).to_have_text(said)
    ready(page)
    page.locator("[data-out='0']").click()
    page.wait_for_url(re.compile("svc=-"))
    page.locator("[data-reset]").click()
    arrived(page, re.compile("#/explore$"))
    # A pasted list, with a name that nobody knows.
    page.locator("#in-a").evaluate("""x => { const d = new DataTransfer(); d.setData('text', 'test-nas, 10.200.4.0/24\\n10.200.1.60; bogus AS64500\\n-guest');
        x.dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true })); }""")
    expect(page.locator("#xhelp")).to_contain_text("Added 4. Not recognised: bogus AS64500.")
    assert page.locator("[data-flip^=a]").count() == 4


def test_the_views_lead_to_each_other(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/mix")
    ready(page)
    for view, link, there in (
        ("mix", ".deck a.nx", r"a=n:storage$"), ("mix", "#at a.xl", r"a=.*&b=.*&svc=.*&t="), ("mix", "#lcd a.go", r"explore\?t="),
        ("solo/test-nas", ".tr:not(.master) a.xl", r"a=h:test-nas&b=.*&svc="),
    ):
        page.goto(f"{site.url}/#/{view}")
        ready(page)
        page.locator(link).first.click()
        page.wait_for_url(re.compile(there))
        ready(page)
        assert page.locator(".deck").count() == 1, view
    page.goto(f"{site.url}/#/mix")
    ready(page)
    page.locator("[data-mute=storage]").click()
    page.wait_for_url(re.compile("without=storage"))
    ready(page)
    quiet = site.api("/api/overview", last="24h", without="storage", hosts=0)["total"]["bytes"]
    assert amounts(page)[0] == size(quiet)
    assert page.locator("[data-mute=storage][aria-pressed=true]").count() == 1
    page.locator("[data-open=docker]").click()
    expect(page.locator(".tr.sub")).to_have_count(5)
    assert any("hosts_of=none" in url for url in site.asked) and any("hosts_of=network%3Adocker" in url for url in site.asked)


# ---- what must never happen


def test_names_from_the_network_stay_text(site: Site, flows: Flows, open_page: Open) -> None:
    """A network and a host are both called <img src=x onerror=alert(1)>."""
    flows.load("days")
    page = open_page(f"{site.url}/#/mix", quiet=True)
    page.on("dialog", lambda dialog: pytest.fail(f"a name ran as script: {dialog.message}"))
    ready(page)
    assert page.locator(".nm", has_text=NASTY).count() == 1
    page.locator(".nm a", has_text=NASTY).click()
    expect(page.locator("h1")).to_contain_text(NASTY)
    expect(page.locator(".cp")).to_contain_text(NASTY)
    page.locator("#in-b").type("<img")
    expect(page.get_by_role("option").first).to_contain_text(NASTY)
    page.goto(f"{site.url}/#/solo/{NASTY.replace(' ', '%20')}")
    expect(page.locator("h1")).to_contain_text(NASTY)
    page.goto(f"{site.url}/#/explore?a=n:%3Cimg%20src=x%3E,h:%3Cscript%3E&svc=%3Cb%3E")
    expect(page.locator("[data-state=refused]")).to_be_visible()
    assert page.locator("img, #view script").count() == 0


def test_a_named_provider_shows_its_name_once(site: Site, flows: Flows, open_page: Open) -> None:
    """With the names of the API's own dictionary: PROVIDERS in tests/conftest.py."""
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?b=n:internet&by=b&rows=all")
    ready(page)
    answer = site.api("/api/explore", b="network:internet", by="b", last="24h", limit=60)
    named = [g for g in answer["groups"] if g["type"] == "provider" and g["name"]]
    assert {g["name"] for g in named} >= {PROVIDERS[1001], PROVIDERS[64500]}
    rows = [text(x) for x in page.locator(".tr:not(.master):not(.rec) .nm").all_inner_texts()]
    for group in named:
        assert rows.count(f"{group['name']} AS{group['as']}") == 1, group["name"]
    assert "(AS" not in page.locator("#view").inner_text()
    # A shared link knows only the number. Everything on a fresh page gets the name, without the number.
    page = open_page(f"{site.url}/#/explore?b=as:64500")
    ready(page)
    for place in (".cp", "h1", ".ss", ".tr.master .nm"):
        said = text(page.locator(place).inner_text())
        assert said.count(PROVIDERS[64500]) == 1 and "64500" not in said, said
    # Found by name, with the number beside it.
    page.locator("#in-a").type("google llc")
    option = page.get_by_role("option").first
    expect(option).to_contain_text(PROVIDERS[1001])
    assert option.inner_text().count(PROVIDERS[1001]) == option.inner_text().count("AS1001") == 1
    # A host's page and the list beside it.
    page.goto(f"{site.url}/#/solo/test-media")
    ready(page)
    seen = [text(x) for x in page.locator(".nm a[href*='as:'], #at a[href^='#/explore?b=as:']:not(.xl)").all_inner_texts()]
    assert seen and all("(AS" not in x for x in seen) and PROVIDERS[64500] in seen
    expect(page.locator("#credit")).to_be_visible()


def test_provider_names_and_missing_parts(site: Site, flows: Flows, open_page: Open) -> None:
    """What the API may send: names for providers, hosts that are not kept, and a share of nothing."""
    flows.load("days")
    name, nameless = "Example <b>Net</b>", {"code": "no_provider_names", "text": "Provider names cannot be read."}

    def named(thing: Any) -> None:
        if isinstance(thing, dict) and thing.get("type") == "provider" and thing.get("as"):
            thing |= {"name": name, "label": f"{name} (AS{thing['as']})"}
        elif isinstance(thing, dict) and thing.get("type") == "internet_address":
            thing["provider"] = name

    def change(route: Any) -> None:
        answer = route.fetch().json()
        for row in [*answer.get("groups", ()), *answer.get("suggestions", ()), *(e[side] for e in answer.get("edges", ()) for side in ("client", "server"))]:
            row["share_percent"] = None
            named(row)
        if "/explore" in route.request.url:
            answer["question"]["providers"] = [{"type": "provider", "as": 64500, "name": name, "label": f"{name} (AS64500)", "item": "as:64500"}] if "as%3A64500" in route.request.url else []
        for network in answer.get("networks", ()):
            network["host_count"], network["hosts"] = None, []
        if "networks" in answer:
            answer["notes"] += [{"code": "hosts_not_kept", "text": "Hosts are not listed: they are kept for 1 day."}, nameless]
        if "suggestions" in answer:
            answer["notes"] = [nameless]
        route.fulfill(json=answer)

    page = open_page(site.url + "/static/icon.svg")
    page.route(re.compile("/api/(explore|edges|overview|hosts|suggest)"), change)
    # A shared link knows the provider only by number. Its name comes with the answer, and the number once.
    page.goto(f"{site.url}/#/explore?b=as:64500&by=b")
    ready(page)
    expect(page.locator(".cp")).to_contain_text(name)
    assert name in page.locator("h1").inner_text() and "AS64500" not in page.locator("h1").inner_text()
    assert text(page.locator(".tr:not(.master):not(.rec) .nm").first.inner_text()) == f"{name} AS64500"
    page.goto(f"{site.url}/#/explore?a=h:test-media&b=n:internet&by=bip&raw=1")
    ready(page)
    assert name in page.locator(".tr", has_text="198.51.100.41").inner_text()
    page.locator("#in-b").type("as64500")
    option = page.get_by_role("option").first
    expect(option).to_contain_text("internet provider, AS64500")
    assert option.inner_text().count("AS64500") == 1 and "names cannot be read" in page.locator(".pop:visible").inner_text()
    for view in ("mix", "solo/test-nas"):
        page.goto(f"{site.url}/#/{view}")
        ready(page)
        said = text(page.locator("#view").inner_text())
        assert not re.search("null|undefined|NaN", said), view
        assert all((note in said) == (view == "mix") for note in ("Hosts are not listed", "Provider names cannot be read")) and page.locator("[data-open]").count() == 0


def test_policy_and_credit(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?a=n:storage&b=n:docker")
    ready(page)
    expect(page.locator("#credit")).to_be_hidden()
    page.goto(f"{site.url}/#/explore?b=n:internet&by=b")
    expect(page.locator("#credit a")).to_have_attribute("href", "https://db-ip.com")
    expect(page.locator("#credit")).to_have_text("IP Geolocation by DB-IP")
    for path in ("/", "/static/js/main.js", "/static/style.css"):
        response = page.request.get(site.url + path)
        policy = response.headers["content-security-policy"]
        assert response.ok and "script-src 'self';" in policy and "unsafe" not in policy and "http" not in policy
        assert response.headers["x-content-type-options"] == "nosniff" and response.headers["cache-control"] == "no-cache"
        assert response.headers.get("content-encoding") == "gzip"
    assert page.request.get(site.url + "/api/overview?last=24h&hosts=0").headers.get("content-encoding") == "gzip"
    for small in ("/livez", "/static/theme.js"):
        assert "content-encoding" not in page.request.get(site.url + small).headers
    # First draw sends one bounded page-time report, and a broken /api/felt never breaks the page.
    page.wait_for_timeout(100)
    assert any(re.fullmatch(r"/api/felt\?view=explore&device=wide&ms=\d+", url) for url in site.asked)
    site.broken["/api/felt"] = (500, "broken")
    mix_page = open_page(f"{site.url}/#/mix", quiet=True)
    ready(mix_page)
    assert mix_page.locator(".deck .tr").count() > 8
