"""Setup, sign-in and Admin over the real settings store. Only the collector's worker is a stand-in."""

from __future__ import annotations

import re
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Page, expect

from app.ui import STATIC
from tests_ui.conftest import NASTY, Clock, Flows, Managed, Site, last_hour, ready
from tests_ui.test_looks import STICKS_OUT

Open = Callable[..., Page]
PAGES = ("overview", "networks", "devices", "counting", "names", "storage", "backup", "people", "oidc", "alerts", "limits", "about")


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(**time: float) -> str:
    return stamp(Clock.now - timedelta(**time))


def device(key: str, address: str, name: str, role: str = "switch") -> dict[str, Any]:
    return {"id": key, "address": address, "name": name, "role": role, "enabled": True, "rate_mode": "reported", "rate": None}


def stranger(address: str, protocol: str = "sFlow") -> dict[str, Any]:
    return {"address": address, "protocols": [protocol], "records_per_s": 3, "first_seen": ago(minutes=4), "last_seen": ago(seconds=1), "reason": None}


def furnish(managed: Managed) -> None:
    """Two switches, a router and a hypervisor. The first switch counts."""
    start = stamp(last_hour() + timedelta(hours=1))
    managed.save(
        timezone="Europe/Berlin", networks=[{"id": "n1", "name": NASTY, "cidrs": ["10.200.4.0/24"]}, {"id": "n2", "name": "Docker", "cidrs": ["10.200.1.0/24"], "kind": "vms"}],
        devices=[device("d1", "192.0.2.2", "attic"), device("d2", "192.0.2.3", "rack"), device("d3", "192.0.2.1", "gate", "gateway"), device("d4", "192.0.2.10", "pebble", "hypervisor")],
        counting__main=[{"device": "d1", "from": start}], hosts=[{"name": "nas", "addresses": ["10.200.4.17"], "network": "n1"}],
    )


def enter(managed: Managed, open_page: Open, place: str = "overview", who: tuple[str, str] | None = None, url: str = "", **options: Any) -> Page:
    login, password = who or managed.admin
    page = open_page(f"{url or managed.site.url}/#/admin/{place}", quiet=True, **options)
    page.get_by_label("User name").fill(login)
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.wait_for_selector(".adm .stack .stack:not(:has([data-state=loading])), #view h1:has-text('Only an admin')")
    return page


def go(page: Page, place: str) -> None:
    page.evaluate("place => { location.hash = `#/admin/${place}`; }", place)
    page.wait_for_selector(f".side a[href='#/admin/{place}'][aria-current]", state="attached")
    page.wait_for_selector(".adm .stack .stack:not(:has([data-state=loading]))")


def test_first_run_from_the_code_to_done(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(managed.home, quiet=True)
    assert not page.evaluate("isSecureContext")
    code, name, password = page.get_by_label("One-time code"), page.get_by_label("User name"), page.get_by_label("Password", exact=True)
    code.fill("not the code")
    name.fill("nora")
    password.fill(managed.admin[1])
    password.press("Enter")
    expect(page.get_by_role("alert").filter(has_text="That is not the code")).to_be_visible()
    code.fill(managed.code)
    code.press("Enter")
    # Nothing is known yet, and that is not the same as nothing there.
    expect(page.locator("h1")).to_have_text("Waiting for the first device")
    expect(page.locator(".lcd .big")).to_have_text("unknown")
    managed.worker.report({"unknown": [stranger("192.0.2.1", "NetFlow"), stranger("192.0.2.2"), stranger("192.0.2.3")], "seen_networks": [{"cidr": "10.200.4.0/24", "addresses": 9}, {"cidr": "10.200.1.0/24", "addresses": 14}]})
    expect(page.locator("h1")).to_have_text("Three devices are sending")
    began = last_hour()
    for address, called in (("192.0.2.1", "gate"), ("192.0.2.2", "attic"), ("192.0.2.3", "rack")):
        expect(page.locator(".edit h2")).to_have_text(f"What is {address}?")
        page.get_by_label("What do you call it?").fill(called)
        page.get_by_role("button", name="Add this device").click()
    expect(page.locator("h1")).to_have_text("All three devices are added")  # the router has not sent anything that was stored
    added = {d["name"]: d for d in managed.value("devices")}
    assert {n: (d["role"], d["enabled"]) for n, d in added.items()} == {"gate": ("gateway", True), "attic": ("switch", True), "rack": ("switch", True)}
    # The first switch took over from the router and counts from the running hour. The second is only watched, as it may see the same packets.
    main = managed.value("counting.main")
    assert [x["device"] for x in main] == [added["attic"]["id"]] and datetime.fromisoformat(main[0]["from"]) == began
    page.get_by_role("link", name="Go on").click()
    page.get_by_label("Name of 10.200.4.0/24").fill("Storage")
    expect(page.get_by_text("The first hour will be counted again", exact=False)).to_be_visible()
    page.get_by_role("button", name="Keep these").click()
    expect(page.locator("h1")).to_have_text("The tape is running")
    expect(page.locator(".say")).to_contain_text("Counting started with the hour at")
    assert [(n["name"], n["cidrs"]) for n in managed.value("networks")] == [("Storage", ["10.200.4.0/24"])]
    assert managed.value("timezone") == "Asia/Tokyo"  # the browser's
    assert [j["kind"] for j in managed.worker.jobs] == ["backup", "rebuild"]
    assert managed.worker.jobs[1]["args"] == {"from": stamp(began), "to": stamp(began + timedelta(hours=1))}
    page.reload()
    expect(page.locator("h1")).to_have_text("The tape is running")
    page.get_by_role("link", name="Open Mix").click()
    ready(page)
    expect(page.get_by_role("link", name="Admin")).to_be_visible()


@pytest.mark.parametrize("failure", ["rollover", "retry"])
def test_setup_rebuild_remembers_first_hour(managed: Managed, flows: Flows, open_page: Open, failure: str) -> None:
    flows.load("fresh")
    managed.send("GET", "/api/session")
    managed.save(devices=[device("d1", "192.0.2.1", "test")])
    managed.worker.report({"devices": [], "unknown": [], "seen_networks": [{"cidr": "10.2.1.0/24", "addresses": 2}]})
    page = enter(managed, open_page)
    page.goto(f"{managed.site.url}/setup#networks")
    page.get_by_label("Name of 10.2.1.0/24").fill("Office")
    keep = page.get_by_role("button", name="Keep these")
    stop = last_hour() + timedelta(hours=1)
    if failure == "rollover":
        page.clock.set_fixed_time(stop + timedelta(minutes=1))
        page.get_by_role("button", name="Add a network").click()  # redraw after the hour changed
        stop += timedelta(hours=1)
    else:
        def fail_rebuild(route):
            if route.request.method == "POST" and route.request.post_data_json["kind"] == "rebuild":
                route.fulfill(status=503, json={"error": "Try again."})
            else:
                route.continue_()
        page.route("**/api/admin/jobs", fail_rebuild)
        keep.click()
        expect(page.locator("#not-saved")).to_contain_text("Networks saved")
        page.unroute("**/api/admin/jobs")
    keep.click()
    expect(page.locator("h1")).to_have_text("The tape is running")
    assert [j["args"] for j in managed.worker.jobs if j["kind"] == "rebuild"] == [
        {"from": stamp(last_hour()), "to": stamp(stop)}]


def test_the_first_account_and_sign_in_work_without_scripts(managed: Managed, flows: Flows, open_page: Open) -> None:
    page = open_page(managed.site.url, quiet=True, java_script_enabled=False)
    page.get_by_label("One-time code").fill(managed.code)
    for title in ("Make the first account", "Sign in"):
        page.get_by_label("User name").fill("nora")
        page.get_by_label("Password").fill(managed.admin[1])
        page.get_by_role("button", name=title).click()
        expect(page.get_by_role("navigation", name="Views")).to_be_visible()
        page.context.clear_cookies()
        page.goto(managed.site.url)


def test_plain_http_at_home_can_do_everything(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    furnish(managed)
    managed.worker.report({"unknown": [stranger("198.51.100.7") | {"reason": "metadata missing"}]})
    page = enter(managed, open_page, "devices", url=managed.home)
    assert not page.evaluate("isSecureContext")
    expect(page.locator(".edit .note")).to_have_text("New here. Add it to count its flows.")
    page.get_by_label("What do you call it?").fill("shed")
    page.get_by_role("button", name="Add this device").click()
    page.locator("#save").click()
    expect(page.locator(".saved")).to_contain_text("Saved.")
    go(page, "networks")
    page.get_by_role("button", name="Add a network").click()
    page.keyboard.type("Lab")
    page.get_by_label("Range of the new network").fill("10.200.9.0/24")
    page.get_by_label("Only from now on").check()
    page.locator("#save").click()
    expect(page.locator(".saved")).to_contain_text("Saved.")
    assert managed.value("devices")[-1]["name"] == "shed" and managed.value("networks")[-1]["name"] == "Lab"
    page.get_by_role("link", name="My account").click()
    page.get_by_role("button", name="Make a token").click()
    page.keyboard.type("wall")
    page.keyboard.press("Enter")
    token = page.locator(".token").inner_text()
    page.get_by_role("button", name="Copy", exact=True).click()
    expect(page.get_by_role("button", name="Copied")).to_be_visible()
    page.get_by_label("The one you have now").press("Control+v")
    expect(page.get_by_label("The one you have now")).to_have_value(token)


def test_a_fault_in_setup_says_so_and_never_asks_for_an_account_again(managed: Managed, flows: Flows, open_page: Open) -> None:
    managed.send("GET", "/api/session")  # makes the account
    page = enter(managed, open_page)
    page.route("**/js/setup.js", lambda route: route.fulfill(content_type="text/javascript", body="export const setup = async () => { undefined.x; };"))
    page.goto(f"{managed.site.url}/setup#devices")
    expect(page.locator("h1")).to_have_text("This page has a fault")
    expect(page.get_by_label("One-time code")).to_have_count(0)
    plain = page.request.get(f"{managed.site.url}/setup").text()
    assert "You are signed in" in plain and "Make the first account" not in plain


@pytest.mark.parametrize("zone,minute", [("Asia/Kolkata", 30), ("Asia/Kathmandu", 45)])
def test_a_zone_with_a_part_hour_keeps_its_minutes(managed: Managed, flows: Flows, open_page: Open, zone: str, minute: int) -> None:
    flows.load("days")
    managed.send("GET", "/api/session")
    managed.save(timezone=zone)
    page = enter(managed, open_page, "limits")
    page.goto(f"{managed.site.url}/?zone#/explore?t=2026-06-15T03Z_2026-06-15T09Z")
    ready(page)
    # 03:00 UTC is 8:30 AM in India and 8:45 AM in Nepal.
    expect(page.locator("#t0")).to_have_value(f"2026-06-15T08:{minute}")
    expect(page.locator(".ss")).to_contain_text(f"Jun 15, 8:{minute} AM to 2:{minute} PM")
    expect(page.locator(".ruler .t").first).to_contain_text(f":{minute} ")
    page.locator("#t0").fill(f"2026-06-15T10:{minute}")
    page.locator("#t0").dispatch_event("change")
    page.wait_for_url(re.compile("t=2026-06-15T05Z_2026-06-15T09Z"))
    ready(page)
    expect(page.locator("#t0")).to_have_value(f"2026-06-15T10:{minute}")
    expect(page.locator("#lcd .tc")).to_contain_text(re.compile(rf":{minute} to \d+:{minute} [AP]M"))


def test_the_first_hour_says_when_the_first_total_comes(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("fresh")
    managed.send("GET", "/api/session")
    managed.save(timezone="Europe/Berlin", devices=[device("d2", "192.0.2.3", "rack")])
    managed.worker.report({"devices": [{"id": "d2", "last_flow": None, "flows_per_s": None, "error": "metadata missing"}], "unknown": [], "disk": {"used": 7e9, "total": 6e10, "per_day": 1e4, "days_left": 703651},
                           "backup": {"list": [], "last_ok": None, "size": None, "last_error": None}})
    page = enter(managed, open_page)
    expect(page.locator(".recd")).to_contain_text("recording, first total soon after 11 PM")
    expect(page.locator("main")).to_contain_text("None yet. The first one runs at 4:20 AM.")
    expect(page.locator("main")).to_contain_text("At this pace there are years of room.")
    managed.worker.report({"devices": [{"id": "d2", "last_flow": None, "flows_per_s": None, "error": None, "rate_hint": {"from": 16394, "to": 10}}]})
    go(page, "devices")
    expect(page.locator(".dev")).to_contain_text("recording, first total soon after 11 PM")
    expect(page.locator(".dev")).to_contain_text("It says 1 in 16,394. That is a known mix-up in NetFlow v5, so its totals are far too high. It most likely means 1 in 10.")
    go(page, "overview")
    page.locator(".needs").get_by_role("button", name="Use 1 in 10").click()
    expect(page.locator(".needs")).to_have_count(0)
    expect(page.get_by_role("heading", name="The sampling rate changes. What about the past?")).to_be_visible()
    page.get_by_role("button", name="Save, back up and rebuild").click()
    expect(page.locator(".saved")).to_contain_text("Saved.")
    assert [managed.value("devices")[0][x] for x in ("rate_mode", "rate")] == ["override", 10]
    assert [x["kind"] for x in managed.worker.jobs] == ["backup", "rebuild"]
    assert managed.worker.jobs[1]["args"] == {"from": stamp(last_hour()), "to": stamp(last_hour() + timedelta(hours=1))}
    page.goto(f"{managed.site.url}/setup#done")
    expect(page.locator(".lcd .big")).to_have_text("flows arrive")
    managed.worker.report({"devices": [{"id": "d2", "last_flow": None, "flows_per_s": 4, "error": None}]})
    expect(page.locator(".lcd .big")).to_have_text("4 a second")
    page.goto(f"{managed.site.url}/#/mix")
    ready(page)
    expect(page.locator("h1")).to_have_text("Recording")
    expect(page.locator(".told")).to_contain_text("The first total is there soon after 11 PM.")
    expect(page.locator(".master")).to_contain_text("recording, first total soon after 11 PM")
    expect(page.locator("main")).not_to_contain_text("not recording yet")
    expect(page.locator("main")).to_contain_text("Counting here: Test Switch B.")


def test_imported_history_beats_a_newer_empty_backup(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("fresh")
    furnish(managed)

    def entry(age: int, **info: int) -> dict[str, Any]:
        at = last_hour() - timedelta(hours=age)
        return dict(at=int(at.timestamp()), name=at.strftime("%Y%m%dT%H%M%SZ"), **info)

    empty = entry(1, devices=0, networks=0, records=0)
    full = entry(2, devices=1, networks=2, records=10, hours=1, bytes=58621700000)
    managed.worker.report({"backup": {"list": [empty, full], "last_ok": empty["at"]}})
    page = enter(managed, open_page, "backup")
    expect(page.locator("#which")).to_have_value(full["name"])
    expect(page.locator("#which option").first).to_contain_text("Empty")
    page.locator("#restore").click()
    expect(page.get_by_role("dialog")).to_contain_text("1 device, 2 networks, 58.6 GB in 1 hour")


def test_restore_signs_out_without_a_stale_progress_bar(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("fresh")
    furnish(managed)
    name = last_hour().strftime("%Y%m%dT%H%M%SZ")
    with managed.worker.store.transaction() as db:
        db.execute("UPDATE jobs SET state='done'")
    managed.worker.report({"backup": {"list": [{"at": int(last_hour().timestamp()), "name": name}]}})
    page = enter(managed, open_page, "backup")
    page.locator("#restore").click()
    page.get_by_role("dialog").get_by_role("button", name="Go back", exact=True).click()
    expect(page.get_by_text("Going back. The site may be away for a while.")).to_be_visible()
    with managed.worker.store.transaction() as db:
        db.execute("UPDATE jobs SET state='done' WHERE kind='restore'")
        db.execute("DELETE FROM sessions")
    expect(page.get_by_text("Sign in with the name and password from then.", exact=False)).to_be_visible(timeout=16000)
    expect(page.locator("main progress, main .run")).to_have_count(0)
    expect(page.get_by_role("button")).to_have_count(1)
    expect(page.get_by_role("button", name="Sign in", exact=True)).to_be_visible()


def test_stuck_work_waits_for_a_retry(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    furnish(managed)
    managed.send("POST", "/api/admin/jobs", {"kind": "backup", "version": 2, "args": {}})
    managed.send("POST", "/api/admin/jobs", {"kind": "rebuild", "version": 2, "args": {"from": "2026-06-14T00:00:00Z", "to": "2026-06-15T00:00:00Z"}})
    managed.worker.fail(1, "Check database and disk space, then retry.", "attention")
    page = enter(managed, open_page, "devices")
    page.get_by_role("button", name="Edit attic").click()
    page.get_by_label("What do you call it?").fill("loft")
    page.locator("#save").click()
    expect(page.locator(".saved")).to_have_text("Saved. It takes effect once the stuck work is done.")
    go(page, "overview")
    expect(page.locator(".needs")).to_contain_text("The rebuild is stuck")
    page.get_by_role("alert").filter(has_text="Check database and disk space").get_by_role("button", name="Try again").click()
    expect(page.get_by_role("button", name="Try again")).to_have_count(0)
    assert managed.worker.jobs[1]["state"] == "waiting"
    expect(page.get_by_role("button", name="Go back to how it was")).to_have_count(0)
    with managed.worker.store.transaction() as db:
        db.execute("DELETE FROM jobs")
        db.execute("INSERT INTO jobs(id,kind,version,args,state,safety) VALUES(90,'restore',2,'{}','attention','20260615T200000Z')")
    asked: list[Any] = []

    def answer(route: Any) -> None:
        asked.append(route.request.post_data_json)
        route.fulfill(status=202, json={"id": 90})

    page.route("**/api/admin/jobs/90/back", answer)
    back = page.get_by_role("button", name="Go back to how it was")
    back.click(timeout=20_000)
    page.get_by_role("dialog").get_by_role("button", name="Keep waiting").click()
    assert not asked
    back.click()
    with page.expect_response("**/jobs/90/back"):
        page.get_by_role("dialog").get_by_role("button", name="Go back", exact=True).click()
    assert asked == [{}]
    expect(page.get_by_text("settings cannot be saved")).to_be_visible()  # the restore would replace them


def test_locking_out_asks_first_and_is_written_down(managed: Managed, flows: Flows, open_page: Open) -> None:
    managed.send("POST", "/api/admin/users", {"login": "otto", "password": "another synthetic phrase"})
    for _ in range(51):
        managed.save(max_queries=4)
        managed.save(max_queries=3)
    page = enter(managed, open_page, "people")
    page.get_by_role("button", name="Edit otto").click()
    page.get_by_role("button", name="Lock out").click()
    page.get_by_role("dialog").get_by_role("button", name="Keep").click()
    assert next(x for x in managed.send("GET", "/api/admin/users") if x["login"] == "otto")["enabled"]
    page.get_by_role("button", name="Lock out").click()
    expect(page.get_by_role("dialog")).to_contain_text("Their API tokens stop working.")
    page.get_by_role("dialog").get_by_role("button", name="Lock out").click()
    expect(page.locator(".rw", has_text="otto")).to_contain_text("locked out")
    page.get_by_role("button", name="Show what was done").click()
    done = page.get_by_role("list", name="What admins did, newest first").get_by_role("listitem")
    expect(done).to_have_count(50)
    expect(done.filter(has_text="changed otto")).to_have_count(1)
    page.get_by_role("button", name="Show older").click()
    expect(done).to_have_count(100)


def test_a_saved_secret_leaves_the_page_even_behind_a_dialog(managed: Managed, flows: Flows, open_page: Open) -> None:
    managed.send("GET", "/api/session")
    page = enter(managed, open_page, "oidc")
    secret = page.get_by_label("Client secret")
    secret.fill("a synthetic client secret")
    page.keyboard.press("Tab")
    page.get_by_role("button", name="Show or hide what is typed").click()  # it is a plain text field now
    page.locator("#save").click()
    expect(page.get_by_role("dialog")).to_contain_text("Your sign-in has ended")
    expect(page.locator("[id='oidc.secret']")).to_have_value("")


def test_a_page_left_open_signs_out_and_says_so(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    furnish(managed)
    page = enter(managed, open_page)
    page.get_by_role("link", name="Mix").click()
    ready(page)
    page.wait_for_timeout(1500)
    asked: list[Any] = []
    page.on("request", asked.append)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # what the minute does too
    expect(page.locator("#health")).to_contain_text("Newest flow")
    page.wait_for_timeout(300)
    assert asked and all(r.headers.get("x-background") for r in asked)
    page.context.clear_cookies()
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.get_by_role("button", name="Sign in again").click()
    expect(page.locator("h1")).to_have_text("Sign in")


def test_an_unknown_device_is_added_and_the_network_history_rebuilt(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    furnish(managed)
    managed.worker.report({"unknown": [stranger("198.51.100.7")]})
    page = enter(managed, open_page, "devices")
    page.get_by_role("button", name="Add this device").click()
    expect(page.get_by_text("It needs a name.")).to_be_visible()
    page.get_by_label("What do you call it?").fill("attic")
    page.get_by_role("button", name="Add this device").click()
    expect(page.locator(".edit .err")).to_contain_text("already in use")  # refused before anybody saves
    expect(page.locator("#save")).to_be_disabled()
    page.locator("#undo").click()
    page.get_by_label("What do you call it?").fill("shed")
    page.get_by_role("button", name="Add this device").click()
    expect(page.locator(".bar")).to_contain_text("shed is new. The collector restarts")
    assert len(managed.value("devices")) == 4
    page.locator("#save").click()
    expect(page.locator(".saved")).to_contain_text("Saved.")
    assert managed.value("devices")[-1]["name"] == "shed" and [x["device"] for x in managed.value("counting.main")] == ["d1"]
    go(page, "networks")
    page.get_by_role("button", name="Add a network").click()
    page.keyboard.type("Lab")
    page.get_by_label("Range of the new network").fill("10.200.9.0/33")
    expect(page.locator(".nets .err")).to_contain_text("such as 192.0.2.0/24")
    page.locator(".nets [aria-invalid]").fill("10.200.9.0/24")
    expect(page.get_by_role("heading", name="Lab is new. What about the past?")).to_be_visible()
    expect(page.locator(".nets .err")).to_have_count(0)
    # Saving also queues an apply. Its waiting notice is not a receipt for
    # either of the two subsequent POSTs.
    def queued(response: Any) -> bool:
        return (response.url.endswith("/api/admin/jobs") and response.status == 202
                and response.request.post_data_json["kind"] == "rebuild")

    with page.expect_response(queued):
        page.get_by_role("button", name="Save, back up and rebuild").click()
    expect(page.get_by_text("Waits for its turn.")).to_be_visible()
    assert [(j["kind"], j["version"]) for j in managed.worker.jobs] == [("backup", 4), ("rebuild", 4)]
    assert managed.worker.jobs[1]["args"] == {"from": stamp(flows.start), "to": stamp(last_hour() + timedelta(hours=1))}
    managed.worker.fail(0, "The disk is full.")
    managed.worker.fail(1, "The backup failed.")
    failed = page.get_by_role("alert").filter(has_text="Backup: that failed")
    expect(failed).to_contain_text("The disk is full.")
    expect(failed).to_contain_text("So nothing was rebuilt")
    expect(page.get_by_text("Rebuilding history: that failed")).to_have_count(0)
    with page.expect_response(queued):
        failed.get_by_role("button", name="Back up and rebuild again").click()
    expect(page.get_by_text("Waits for its turn.")).to_be_visible()
    assert [j["kind"] for j in managed.worker.jobs] == ["backup", "rebuild"] * 2


def test_an_open_page_does_not_keep_the_session_alive(managed: Managed, flows: Flows, open_page: Open, tmp_path: Any) -> None:
    flows.load("days")
    furnish(managed)
    page = enter(managed, open_page, "limits")
    asked: list[Any] = []
    page.on("request", asked.append)
    page.wait_for_timeout(6000)
    assert asked and all(r.headers.get("x-background") for r in asked)
    with closing(sqlite3.connect(tmp_path / "state" / "heavy-flow.sqlite3")) as db, db:
        db.execute("UPDATE sessions SET seen=0")
    expect(page.get_by_role("heading", name="Your sign-in has ended")).to_be_visible(timeout=15_000)
    page.get_by_role("button", name="Sign in again").click()
    page.get_by_role("dialog").get_by_label("Password", exact=True).fill(managed.admin[1])
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Your sign-in has ended")).to_have_count(0)


def test_nothing_typed_is_lost(managed: Managed, flows: Flows, open_page: Open) -> None:
    """Somebody else saves first, the session ends, and the reader wants to leave: each time the change stays."""
    flows.load("days")
    furnish(managed)
    page = enter(managed, open_page, "limits")
    slider = page.get_by_label("Longest question")
    page.route("**/settings/preview", lambda route: route.fulfill(json={}))  # else it may see the clash before the click does
    slider.focus()
    page.keyboard.press("ArrowRight")
    managed.save(max_seconds=40, max_queries=4)
    page.locator("#save").click()
    clash = page.get_by_role("alert").filter(has_text="Somebody else saved first")
    expect(clash).to_contain_text("You both changed: Longest question.")
    assert managed.value("max_seconds") == 40
    clash.get_by_role("button", name="Go on with mine").click()
    expect(page.get_by_label("Questions at the same time")).to_have_value("4")
    page.get_by_role("link", name="Mix").click()
    question = page.get_by_role("dialog")
    expect(question).to_contain_text("You have unsaved changes")
    question.get_by_role("button", name="Stay here").click()
    assert page.url.endswith("#/admin/limits") and slider.input_value() == "31"
    page.context.clear_cookies()
    page.locator("#save").click()
    expect(question).to_contain_text("Your sign-in has ended")
    question.get_by_label("Password", exact=True).fill(managed.admin[1])
    question.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.locator(".saved")).to_contain_text("Saved.")
    assert (managed.value("max_seconds"), managed.value("max_queries")) == (31, 4)
    page.get_by_role("link", name="Mix").click()
    ready(page)


def test_a_value_from_the_environment_is_locked_and_a_secret_stays_hidden(settings: Any, managed: Managed, flows: Flows, open_page: Open, monkeypatch: pytest.MonkeyPatch) -> None:
    flows.load("days")
    managed.save(alerts__url="https://notify.example.net/very-secret")
    managed.site.close()
    monkeypatch.setenv("HEAVY_FLOW_MAX_SECONDS", "20")
    managed.site = Site(settings, int(managed.site.url.rsplit(":")[-1]))
    page = enter(managed, open_page, "limits")
    expect(page.locator(".fi").filter(has_text="Longest question")).to_contain_text(re.compile("20 s.*HEAVY_FLOW_MAX_SECONDS"))
    expect(page.locator("#max_seconds")).to_have_count(0)
    go(page, "alerts")
    where = page.get_by_label("Web address that takes the message")
    expect(where).to_have_value("")
    expect(where).to_have_attribute("placeholder", "set, not shown")
    assert "very-secret" not in page.content()
    managed.site.close()


def test_traffic_is_never_counted_twice_by_accident(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    furnish(managed)
    page = enter(managed, open_page, "counting")
    page.locator("#plug-internet-d3").click()
    blocked = page.get_by_role("alert").filter(has_text="This would count the internet twice")
    expect(page.locator("#save")).to_have_count(0)  # there is nothing to save until one way out is taken
    blocked.get_by_role("button", name="Leave gate out").click()
    expect(blocked).to_have_count(0)
    page.locator("#plug-internet-d3").click()
    blocked.get_by_role("button", name="Trust gate instead of attic").click()
    expect(page.locator("#plug-internet-d1")).to_contain_text("not counted")
    page.locator("#plug-main-d2").click()
    refusal = "Devices that take over from each other start in the same hour."
    page.route("**/settings/preview", lambda route: route.fulfill(status=422, json={"error": refusal, "fields": {"counting.main.1.from": refusal}}))
    page.get_by_role("button", name="They see different traffic").click()
    expect(page.locator(".bay .err")).to_have_text(refusal)
    page.unroute("**/settings/preview")
    page.locator("#plug-main-d2").click()  # out and in again: the next answer replaces the sentence
    page.locator("#plug-main-d2").click()
    page.get_by_role("button", name="They see different traffic").click()
    expect(page.locator(".bay .err")).to_have_count(0)
    page.locator("#save").click()
    expect(page.locator(".saved")).to_contain_text("Saved.")
    assert managed.value("counting.internet")["device"] == "d3" and managed.value("counting.separate") is True
    assert [x["device"] for x in managed.value("counting.main")] == ["d1", "d2"]


def test_a_viewer_gets_no_admin_but_an_account(managed: Managed, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    otto = ("otto", "another synthetic phrase")
    managed.send("POST", "/api/admin/users", {"login": otto[0], "password": otto[1]})
    managed.site.asked.clear()
    page = enter(managed, open_page, who=otto)
    expect(page.locator("h1")).to_have_text("Only an admin can open this")
    expect(page.get_by_role("link", name="Admin", exact=True)).to_have_count(0)
    page.get_by_role("link", name="Go to Mix").click()
    ready(page)
    page.get_by_role("link", name="My account").click()
    expect(page.locator("[data-unsafe]")).to_have_count(1)
    page.get_by_role("button", name="Make a token").click()
    page.keyboard.type("wall")
    page.keyboard.press("Enter")
    token = page.locator(".token").inner_text()
    ask = urllib.request.Request(f"{managed.site.url}/api/status", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(ask) as answer:
        assert answer.status == 200
    old, new = page.get_by_label("The one you have now"), page.get_by_label("The new one")
    old.fill("not my password")
    new.fill("a third synthetic phrase")
    page.get_by_role("button", name="Change it").click()
    expect(page.get_by_text("That is not your password.")).to_be_visible()
    old.fill(otto[1])
    page.get_by_role("button", name="Change it").click()
    expect(page.get_by_text("Changed. Everywhere else you are signed out")).to_be_visible()
    expect(page.get_by_role("heading", name="No script can read")).to_be_visible()
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(ask)
    assert not [x for x in managed.site.asked if x.startswith("/api/admin")]
    page.get_by_role("button", name="Sign out otto").click()
    expect(page.locator("h1")).to_have_text("Sign in")


def test_without_managed_mode_nothing_of_this_is_there(site: Site, flows: Flows, open_page: Open) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/#/admin")
    ready(page)
    assert page.request.get(site.url).body() == (STATIC / "index.html").read_bytes()
    assert page.locator("nav a").all_inner_texts() == ["Mix", "Explore", "Host", "Year"] and page.locator(".out").count() == 0
    assert not [x for x in site.asked if x.startswith(("/api/admin", "/api/session"))]
    loaded = page.evaluate("performance.getEntriesByType('resource').map(x => x.name)")
    assert not [x for x in loaded if re.search("admin|account|session|ask|forms|door", x)]


@pytest.mark.parametrize("width,theme", [(1440, "light"), (390, "dark"), pytest.param(320, "light", marks=pytest.mark.extra)])
def test_every_screen_fits_and_axe_finds_no_fault(managed: Managed, flows: Flows, open_page: Open, width: int, theme: str) -> None:
    flows.load("days")
    faults: list[str] = []

    def check(page: Page, name: str) -> None:
        assert page.evaluate(STICKS_OUT) == [], name
        assert page.evaluate("document.documentElement.scrollWidth") <= width, name
        for v in Axe().run(page).response["violations"]:
            faults.extend(f"{name}: {v['id']}: {node['target']} {node.get('failureSummary', '')[:300]}" for node in v["nodes"][:3])

    page = open_page(managed.site.url, width, 844, theme, quiet=True)
    page.wait_for_selector(".acc")
    check(page, "account")
    furnish(managed)
    page = enter(managed, open_page, width=width, height=844, theme=theme)
    expect(page.locator(".lcd .big")).not_to_have_text("0")
    for name in PAGES:  # nothing is known about the collector
        go(page, name)
        assert not page.locator("main .stack").evaluate_all("all => all.some(x => [...x.childNodes].some(n => n.nodeType === 3))"), name  # a stray value
        assert not re.search(r"undefined|NaN|\[object|Invalid Date", page.locator("main").inner_text()), name
    nights = [Clock.now - timedelta(days=i, hours=1) for i in range(14) if i != 5]
    backups = [{"name": x.strftime("%Y%m%dT%H%M%SZ"), "at": int(x.timestamp()), "size": 1_700_000_000, "error": None} for x in nights]  # as app/backup.py lists them
    managed.worker.report({
        "collector": "ok", "since": ago(hours=5), "applied_version": 2, "wanted_version": 2, "error": None, "unknown": [stranger("198.51.100.7")],
        "devices": [{"id": "d1", "last_flow": ago(seconds=4), "flows_per_s": 20, "error": None}, {"id": "d2", "last_flow": ago(hours=3), "flows_per_s": 0, "error": None}],
        "listening": {"ports": [2055, 4739, 6343], "address": "192.0.2.80"}, "seen_networks": [{"cidr": "10.200.9.0/24", "addresses": 3}],
        "disk": {"used": 22.6e9, "total": 50e9, "per_day": 7e8, "days_left": 39}, "providers": {"age_days": 12, "error": None}, "version": {"running": "1.0.2", "latest": "1.1"},
        "backup": {"last_ok": backups[0]["at"], "size": 1.7e9, "last_error": None, "list": backups},
    })
    for name in PAGES:
        go(page, name)
        if name == "counting":
            page.locator("#plug-main-d2").click()
        check(page, name)
        assert page.locator("[data-unsafe]").count() == 1, name
    page.evaluate("() => { location.hash = '#/admin/oidc?test=viewer'; }")
    expect(page.get_by_role("heading", name="The test worked")).to_be_visible()
    assert page.url.endswith("#/admin/oidc")
    page.get_by_role("navigation", name="Views").get_by_role("link", name="Mix").click()
    ready(page)
    page.get_by_role("link", name="My account").click()
    page.wait_for_selector(".mine form")
    check(page, "my account")
    for name in ("devices", "networks", "done"):
        page.goto(f"{managed.site.url}/setup?{name}#{name}")
        page.wait_for_selector(".steps")
        check(page, f"setup {name}")
    assert not faults, "\n".join(faults)
