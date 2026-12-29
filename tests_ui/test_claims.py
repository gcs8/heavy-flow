"""The page states no figure, period or cause that it does not have, and its address is its whole state."""

from __future__ import annotations

import http.client
import re
import urllib.parse
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests_ui.conftest import HOUR, Clock, Flows, Site, last_hour, ready, received
from tests_ui.test_pages import EASTERN, Open, amounts, arrived, playhead, size, stamp, text

Change = Callable[[dict[str, Any], str], None]


def altered(page: Page, path: str, change: Change) -> None:
    """Passes the API's answers through `change`, for states that synthetic flows cannot make."""
    def handle(route: Any) -> None:
        answer = route.fetch().json()
        change(answer, route.request.url)
        route.fulfill(json=answer)

    page.route(re.compile(path), handle)


def told(page: Page) -> str:
    return text(page.locator(".told").inner_text())


def lane(page: Page, label: str) -> list[tuple[str, float, float]]:
    """What a recorder lane shows: kind, start and width in percent."""
    return page.locator(".rec", has=page.get_by_text(label, exact=True)).locator(".ln > span:not(.tag)").evaluate_all(
        "all => all.map(x => [x.className, parseFloat(x.style.left), parseFloat(x.style.width)])")


# ---- figures, periods and causes


def test_gone_flows_are_no_gap(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("long")
    end = last_hour()
    page = open_page(f"{site.url}/#/explore?raw=1&a=h:test-nas&t={stamp(end - timedelta(days=80))}_{stamp(end - timedelta(days=79))}")
    ready(page)
    expect(page.locator("h1")).to_have_text("Gone: raw flows are kept for 30 days")
    expect(page.locator("#lcd .big")).to_have_text("not kept")
    assert "-" not in re.sub(r"test-nas", "", told(page)) and "gap in the record" not in told(page)
    assert "All 24 hours asked for are gone" in told(page) and "older than what is kept" in told(page)
    assert "tape was not running" not in page.locator("#at").inner_text()
    # A short range that is partly gone.
    flows.run("ALTER TABLE default.flows MODIFY TTL TimeReceived + toIntervalHour(120) SETTINGS materialize_ttl_after_modify = 0")
    try:
        page = open_page(f"{site.url}/static/icon.svg")
        hours = received(page, "/api/explore", lambda: page.goto(f"{site.url}/#/explore?raw=1&t={stamp(end - 125 * HOUR)}_{stamp(end - 115 * HOUR)}"))["period"]["hours"]
        ready(page)
        assert 0 < hours["not_kept"] < 10 and "0 days" not in told(page)
        assert f"{hours['not_kept']} of the 10 hours asked for are gone" in told(page)
        assert f"with data for {hours['full'] + hours['partial']} of the 10 hours" in told(page)
    finally:
        flows.run("ALTER TABLE default.flows MODIFY TTL TimeReceived + toIntervalHour(720) SETTINGS materialize_ttl_after_modify = 0")


def test_since_the_start_is_not_a_year(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("long")
    page = open_page(f"{site.url}/#/year?since=start")
    ready(page)
    began = site.api("/api/year")["period"]["recording_started"]
    hours = site.api("/api/year", start=began, end=f"{last_hour():%Y-%m-%dT%H:%M:%SZ}")["period"]["hours"]
    assert hours["asked"] < 330 * 24 and "a year" not in told(page)
    assert f"in about {round((hours['full'] + hours['partial']) / 24)} recorded days." in told(page)


def test_a_part_never_reads_as_the_whole(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?t=7d")
    ready(page)
    say = lambda hours, asked: page.evaluate("async pair => (await import('/static/js/format.js')).partOf(...pair)", [hours, asked])  # noqa: E731
    for hours, asked, words in (
        (1, 1, "the hour"), (24, 24, "all 24 hours"), (59, 59, "all 59 hours"), (168, 168, "all 7 days"),
        (5, 24, "5 of the 24 hours"), (48, 59, "48 of the 59 hours"), (165, 168, "165 of the 168 hours"), (156, 168, "156 of the 168 hours"),
        (155, 168, "about 6 of the 7 days"), (144, 168, "6 of the 7 days"), (47, 48, "47 of the 48 hours"), (3, 168, "3 hours of the 7 days"),
        (8749, 8760, "8,749 of the 8,760 hours"), (4300, 8760, "about 179 of the 365 days"),
    ):
        assert say(hours, asked) == words, (hours, asked)
    # Seven days with three hours missing.
    assert "with data for 165 of the 168 hours" in told(page)
    page.goto(f"{site.url}/#/mix?last=7d")
    ready(page)
    assert "in 165 recorded hours" in told(page) and "7 recorded days" not in told(page)


def test_nothing_recorded_yet(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("empty")
    for view in ("mix", "explore", "solo/test-nas", "year"):
        page = open_page(f"{site.url}/#/{view}")
        ready(page)
        assert "Nothing was ever recorded" in told(page) and "ago" not in told(page), view
        assert "no data" in page.locator("h1").inner_text().lower(), view
    expect(page.locator("#health")).to_have_text("No flow was ever recorded")


def test_unlisted_rows_are_unknown_not_zero(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    end, dropped = last_hour(), []

    def drop(answer: dict[str, Any], url: str) -> None:
        # The day around the range has too many rows to list them all.
        if "limit=100" in url:
            dropped.append(answer["groups"].pop(0))
            answer["rest"] = answer["rest"] or {"count": 1, "bytes": 1, "track": dropped[-1]["a_to_b"]["track"]}

    page = open_page(f"{site.url}/static/icon.svg")
    altered(page, "/api/explore", drop)
    page.goto(f"{site.url}/#/explore?t={stamp(end - 14 * HOUR)}_{stamp(end - 12 * HOUR)}")
    ready(page)
    page.wait_for_selector(".outr")
    row = page.locator(".tr", has=page.get_by_role("button", name=dropped[0]["label"], exact=True))
    playhead(page, 2)
    assert row.locator("[data-at]").inner_text() == "?"
    assert page.locator(".tr", has_text="smaller one").locator("[data-at]").inner_text() == "?"
    assert "Everything else" in page.locator("#at").inner_text()


def test_everything_else_is_the_remainder(site: Site, flows: Flows, open_page: Open) -> None:
    """Around a short range, the list beside the deck adds up to the display, also when rows share a name."""
    flows.load("days")
    end, listed, hours = last_hour(), [], {}

    def same_names(answer: dict[str, Any], url: str) -> None:
        if "limit=100" in url:
            tracks = [g["a_to_b"]["track"] for g in answer["groups"] if g["item"] in listed]
            answer["total"]["a_to_b"]["track"][3] = sum(t[3] for t in tracks)  # nothing beyond the listed rows
            hours.update({i: (answer["total"]["a_to_b"]["track"][i], sorted((t[i] for t in tracks), reverse=True)) for i in (2, 3)})
        else:
            listed.extend(g["item"] for g in answer["groups"])
        for group in answer["groups"]:
            group["label"] = "Twin (1)"

    page = open_page(f"{site.url}/static/icon.svg")
    altered(page, "/api/explore", same_names)
    page.goto(f"{site.url}/#/explore?t={stamp(end - 14 * HOUR)}_{stamp(end - 12 * HOUR)}")
    ready(page)
    page.wait_for_selector(".outr")
    for slot in (2, 3):
        playhead(page, slot)
        total, rows = hours[slot]
        assert len(rows) == 8 and all(rows)
        assert [text(x) for x in page.locator("#at b").all_inner_texts()] == [size(v) for v in (*rows[:6], total - sum(rows[:6]))], slot


def test_small_rows_count_too(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")

    def only_rest(answer: dict[str, Any], url: str) -> None:
        for group in answer["groups"]:
            for way in ("a_to_b", "b_to_a"):
                if group.get(way):
                    group[way]["track"][5] = 0

    page = open_page(f"{site.url}/static/icon.svg")
    altered(page, "/api/explore", only_rest)
    page.goto(f"{site.url}/#/explore?by=a&m=p")
    ready(page)
    playhead(page, 5)
    listed = page.locator("#at").inner_text()
    assert "Nothing seen here" not in listed and "smaller ones" in listed
    answer = site.api("/api/explore", by="a", unit="packets", last="24h", limit=8)
    width = page.locator(".tr", has_text="smaller ones").locator(".shr i").evaluate("x => parseFloat(x.style.width)")
    assert abs(width - 100 * answer["rest"]["packets"] / answer["total"]["packets"]) < 0.01


def test_recorders_claim_only_what_is_known(site: Site, nameless_site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    end = last_hour()
    # A switch that stopped before the range, with the day drawn around the range.
    page = open_page(f"{site.url}/#/explore?t={stamp(end - 2 * HOUR)}_{stamp(end - HOUR)}")
    ready(page)
    page.wait_for_selector(".outr")
    on = [(left, left + width) for kind, left, width in lane(page, "Test Switch B") if kind == "on"]
    assert on and max(right for _, right in on) < 100 * 21.1 / 24  # silent since 3 hours and 8 minutes
    # An exporter that nobody expects any more, and one whose flows are stored but not counted.
    now = f"toDateTime({Clock.now.timestamp():.0f})"
    flows.run(f"INSERT INTO heavyflow.exporter_hourly SELECT toStartOfHour(t), toIPv6('192.0.2.9'), t, t + 60, 5 FROM (SELECT {now} - INTERVAL 15 DAY AS t)")
    flows.run(f"INSERT INTO heavyflow.exporter_hourly SELECT toStartOfHour(t), toIPv6('192.0.2.8'), t, t + 60, 5 FROM (SELECT {now} - toIntervalHour(arrayJoin([9, 8, 3, 0])) AS t)")
    try:
        old = next(x for x in nameless_site.api("/api/status", last="24h")["exporters"] if x["address"] == "192.0.2.9")
        assert (old["state"], old["expected"], old["silent_hours"]) == ("silent", False, None)
        page = open_page(f"{nameless_site.url}/#/mix")
        ready(page)
        assert "on" not in [kind for kind, *_ in lane(page, "192.0.2.9")]
        assert "on" in [kind for kind, *_ in lane(page, "192.0.2.2")]
        assert {kind for kind, *_ in lane(page, "192.0.2.8")} == {"on", "gap"}  # what it did, not "unknown"
    finally:
        flows.run("ALTER TABLE heavyflow.exporter_hourly DELETE WHERE exporter IN (toIPv6('192.0.2.8'), toIPv6('192.0.2.9')) SETTINGS mutations_sync = 2")


def test_the_peak_belongs_to_the_network(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    start = []

    def move_peak(answer: dict[str, Any], url: str) -> None:
        track = answer["networks"][0]["track"]
        track[3] = max(v or 0 for v in track) + 1
        start.append(last_hour() - 21 * HOUR)

    page = open_page(f"{site.url}/static/icon.svg")
    altered(page, "/api/overview", move_peak)
    page.goto(f"{site.url}/#/mix")
    ready(page)
    hour = start[0].astimezone(EASTERN)
    assert page.locator("h1").inner_text().endswith(f"it peaked at {int(hour.strftime('%I'))} {hour:%p}")


def test_warnings_about_gaps_and_uncounted_exporters(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")

    def older_raw(answer: dict[str, Any], url: str) -> None:
        # Raw flows from before the rollup, some already deleted: hours without data are gaps.
        answer["period"]["hours"] |= {"not_kept": 2, "no_data": 4, "full": answer["period"]["hours"]["asked"] - 6, "partial": 0}
        answer["period"]["recording_started"] = f"{last_hour() - 10 * HOUR:%Y-%m-%dT%H:%M:%SZ}"
        answer["notes"] = [n for n in answer["notes"] if n["code"] != "recording_started"]

    def gateway(answer: dict[str, Any], url: str) -> None:
        answer["exporters"].append(answer["exporters"][1] | {"address": "192.0.2.7", "item": "192.0.2.7", "label": "Uncounted", "state": "recording", "counted": False, "expected": False, "silent_ranges": []})

    page = open_page(f"{site.url}/static/icon.svg")
    altered(page, "/api/explore", older_raw)
    altered(page, "/api/status", gateway)
    page.goto(f"{site.url}/#/explore")
    ready(page)
    assert "4 hours without data" in told(page) and "Recording started" not in told(page) and "on tape" not in told(page)
    expect(page.locator("#health")).to_contain_text("from 1 device.")


# ---- the address is the whole state


def test_settings_do_not_leak_into_other_addresses(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/mix?last=7d&without=storage&scale=same")
    ready(page)
    page.goto(f"{site.url}/#/mix")
    ready(page)
    assert "last=24h" in page.url and page.locator("[data-window='24h']").get_attribute("aria-pressed") == "true"
    assert page.locator("[data-mute][aria-pressed=true]").count() == 0 and page.locator("[data-scale=own][aria-pressed=true]").count() == 1
    assert amounts(page)[0] == size(site.api("/api/overview", last="24h", hosts=0)["total"]["bytes"])
    page.goto(f"{site.url}/#/year?since=start")
    ready(page)
    page.goto(f"{site.url}/#/year")
    ready(page)
    assert page.locator("[data-reach=year]").get_attribute("aria-pressed") == "true"


def test_a_shared_address_shows_the_same_on_any_screen(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    wall = open_page(f"{site.url}/#/mix", 2400, 900)
    ready(wall)
    assert "last=7d" in wall.url
    wall.locator("[data-window='24h']").click()
    ready(wall)
    wall.reload()
    ready(wall)
    assert wall.locator("[data-window='24h']").get_attribute("aria-pressed") == "true"
    # What was opened, muted or scaled in Mix comes back from the address alone.
    page = open_page(f"{site.url}/#/mix?without=guest")
    ready(page)
    page.locator("[data-open=docker]").click()
    page.locator("[data-scale=same]").click()
    other = open_page(page.url)
    ready(other)
    assert other.locator("[data-mute=guest]").get_attribute("aria-pressed") == "true"
    assert other.locator(".tr.sub").count() == 5 and other.locator("[data-scale=same]").get_attribute("aria-pressed") == "true"
    page = open_page(f"{site.url}/#/explore?by=a")
    ready(page)
    page.locator("[data-all]").click()
    ready(page)
    page.locator("[data-scale=same]").click()
    other = open_page(page.url)
    ready(other)
    assert amounts(other) == amounts(page) and len(amounts(page)) > 20 and other.locator("[data-scale=same]").get_attribute("aria-pressed") == "true"


def test_every_link_carries_the_settings(site: Site, flows: Flows, open_page: Open) -> None:
    """Looks at every link of every view, so that a new way to another view cannot forget a setting."""
    flows.load("days")
    page = open_page(f"{site.url}/#/mix?last=7d&without=guest&open=docker&scale=same", quiet=True)

    def check(view: str) -> None:
        arrived(page, re.compile(f"#/{view}.*scale=same"))
        ready(page)
        links = page.locator("a[href^='#/']").evaluate_all("all => all.map(a => a.getAttribute('href'))")
        assert len(links) >= 5 and [x for x in links if "scale=same" not in x] == [], view
        assert [x for x in links if re.match("#/(mix|solo)", x) and "last=7d" not in x] == [], view
        assert [x for x in links if re.match("#/(mix|year)", x) and "without=guest" not in x] == [], view

    check("mix")
    page.locator("[data-nav=solo]").click()  # without a host: goes on to the loudest one
    check("solo/.")
    page.locator("#hp").type("test-san")
    expect(page.get_by_role("option").first).to_contain_text("test-san")
    page.keyboard.press("Enter")
    check("solo/test-san")
    page.locator(".tr:not(.master) .nm a[href^='#/solo']").first.click()
    page.wait_for_url(lambda url: "test-san" not in url)
    check("solo/.")
    page.goto(f"{site.url}/#/solo/nobody?last=7d&scale=same")
    page.get_by_role("button", name="Show the loudest host").click()
    page.wait_for_url(lambda url: "nobody" not in url)
    check("solo/.")
    page.locator("[data-nav=year]").click()
    check("year")
    page.locator("[data-nav=explore]").click()
    check("explore")
    page.locator("[data-scale=own]").click()
    assert "scale" not in page.url + page.locator("[data-nav=mix]").get_attribute("href")
    page.locator("[data-scale=same]").click()
    page.locator(".brand").click()
    check("mix")
    page.locator(".tr.sub a").first.click()
    check("solo/.")


# ---- asking again, and not asking any more


def test_a_new_hour_is_asked_for_again(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/static/icon.svg")
    later = []
    altered(page, "/api/status", lambda answer, url: answer["period"].update(to=f"{last_hour() + HOUR:%Y-%m-%dT%H:%M:%SZ}") if later else None)
    altered(page, "/api/overview", lambda answer, url: answer["total"].update(bytes=123_000_000_000) if later else None)
    page.goto(f"{site.url}/#/mix")
    ready(page)
    expect(page.locator("#health")).to_contain_text("Totals to")
    later.append(True)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator(".tr.master .amt")).to_contain_text("123")


PASTE = """(x, list) => { const d = new DataTransfer(); d.setData('text', list); x.dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true })); }"""


def test_a_new_question_stops_a_paste(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore")
    ready(page)
    site.slow["/api/suggest"] = 0.3
    page.locator("#in-a").evaluate(PASTE, "test-nas, test-media, test-san")
    page.wait_for_timeout(100)
    page.locator("[data-preset='4']").click()
    arrived(page, re.compile("svc=53"))
    address = page.url
    page.wait_for_timeout(1500)  # longer than the lookups would have taken
    assert page.url == address and "could not" not in page.locator("#xhelp").inner_text()
    # A second list replaces the first.
    page.locator("#in-a").evaluate(PASTE, "test-nas, test-media")
    page.wait_for_timeout(100)
    page.locator("#in-a").evaluate(PASTE, "test-san, test-phone")
    seen = []
    for _ in range(12):
        seen.append(page.locator("#xhelp").inner_text())
        page.wait_for_timeout(100)
    assert not [s for s in seen if "could not" in s or "Cancelled" in s]
    assert "Added 2." in seen[-1] and "a=h:test-san,h:test-phone" in page.url


def test_cancel_stops_everything(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    site.slow |= {"/api/year": 5, "/api/status": 5}
    page = open_page(f"{site.url}/static/icon.svg", ticking=True)
    stopped = []
    page.on("requestfailed", lambda request: stopped.append(urllib.parse.urlsplit(request.url).path))
    page.goto(f"{site.url}/#/year")
    page.locator("[data-cancel]").click()
    expect(page.locator("[data-state=cancelled]")).to_be_visible()
    page.wait_for_timeout(200)
    assert "/api/year" in stopped and "/api/status" in stopped


def test_only_uncounted_flows_raise_the_alarm(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")

    def uncounted(answer: dict[str, Any], url: str) -> None:
        for exporter in answer["exporters"]:
            exporter["counted"] = False

    page = open_page(f"{site.url}/static/icon.svg")
    altered(page, "/api/status", uncounted)
    page.goto(f"{site.url}/#/mix")
    expect(page.locator("#health .alarm")).to_have_text("No flow was counted yet")


def test_show_more_keeps_the_focus(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?by=a")
    ready(page)
    page.locator("[data-all]").focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-only='20']")).to_be_visible()
    assert page.evaluate("document.activeElement.tagName") == "H1"
    page.locator("#in-a").focus()
    page.set_viewport_size({"width": 1300, "height": 900})  # draws the panel again
    page.wait_for_timeout(400)
    assert page.evaluate("document.activeElement.tagName") != "H1"


def test_a_failed_search_drops_the_old_hint(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore", quiet=True)
    ready(page)
    altered(page, "/api/suggest", lambda answer, url: answer.update(notes=[{"code": "no_provider_names", "text": "Provider names cannot be read."}]))
    page.locator("#in-a").type("test")
    expect(page.locator(".pop:visible")).to_contain_text("Provider names cannot be read.")
    page.unroute(re.compile("/api/suggest"))
    page.route(re.compile("/api/suggest"), lambda route: route.fulfill(status=502, body="broken"))
    page.locator("#in-a").type("-n")
    expect(page.locator(".pop:visible")).to_contain_text("Suggestions are not available")
    assert "Provider names" not in page.locator(".pop:visible").inner_text()
    page.keyboard.press("Enter")
    page.wait_for_timeout(100)
    assert page.locator(".cp").count() == 0 and "a=" not in page.url


def test_strange_values_in_the_address_do_no_harm(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/explore?proto=%22%5D&exp=%22%5D", quiet=True)
    expect(page.locator("[data-state=refused]")).to_be_visible()
    for name in ("proto", "exp"):
        page.locator(f"[data-{name}][aria-pressed=true]").click()
        page.wait_for_timeout(50)


def test_a_window_can_be_moved_past_its_end(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    end = last_hour()
    page = open_page(f"{site.url}/#/explore?t={stamp(end - 60 * HOUR)}_{stamp(end - 50 * HOUR)}")
    ready(page)
    page.locator("#t0").fill(f"{(end - 40 * HOUR).astimezone(EASTERN):%Y-%m-%dT%H}:00")
    page.locator("#t0").dispatch_event("change")
    arrived(page, re.compile(f"t={stamp(end - 40 * HOUR)}_{stamp(end - 30 * HOUR)}"))
    # A nonexistent spring-forward hour is rejected rather than silently shifted.
    before = page.url
    page.locator("#t0").fill("2026-03-08T02:00")
    page.locator("#t0").dispatch_event("change")
    assert page.url == before and page.locator("#t0").input_value() != "2026-03-08T02:00"
    expect(page.locator("#xhelp [role=status]")).to_be_visible()
    # A daily window starting at 11 PM Eastern has a one-hour first slot, yet later slots stay days.
    start = (end - timedelta(days=9)).astimezone(EASTERN).replace(hour=23).astimezone(end.tzinfo)
    page.goto(f"{site.url}/#/explore?t={stamp(start)}_{stamp(end)}")
    ready(page)
    playhead(page, 2)
    expect(page.locator("#lcd .go")).to_have_text("Zoom to this day")
    assert not any("AM" in t or "PM" in t for t in page.locator(".ruler .t").all_inner_texts())


@pytest.mark.parametrize("path", ["/static/%2e%2e/main.py", "/static/..%2fmain.py", "/static/../main.py", "/static/js/..%2f..%2f..%2fmain.py"])
def test_only_the_static_folder_is_served(site: Site, path: str) -> None:
    """Sent as written: browsers and most clients would tidy up the path first."""
    connection = http.client.HTTPConnection(urllib.parse.urlsplit(site.url).netloc, timeout=10)
    connection.request("GET", path)
    response = connection.getresponse()
    assert response.status == 404 and b"FastAPI" not in response.read()
