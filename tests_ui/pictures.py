"""Run with the demo up: CLICKHOUSE=/path/to/clickhouse python -m pytest tests_ui/pictures.py"""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import expect

from tests.conftest import ROOT
from tests_ui.conftest import Clock, ready
from tests_ui.test_admin import ago, stranger

OUT = ROOT / "docs/pictures"


def take(page, name):
    page.evaluate("document.fonts.ready")
    print(name, page.locator("h1").inner_text())
    path = OUT / f"{name}.png"
    page.mouse.move(0, 0)
    page.screenshot(path=path, animations="disabled")
    assert path.stat().st_size < 300_000, name


def test_demo_pictures(browser):
    for name, address in {
        "mix": "mix?last=7d",
        "explore": "explore?b=n:internet&by=a&t=7d",
        "host": "solo/camera-1?last=7d",
        "year": "year",
    }.items():
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="light")
        page.goto(f"http://127.0.0.1:8088/#/{address}")
        expect(page.get_by_text("Demo: made-up data")).to_be_visible()
        ready(page)
        expect(page.locator(".deck").first).to_be_visible()
        if name == "year":
            # The last full day shows the camera, clear of the gap label and month ticks.
            play = page.get_by_role("slider", name="Playhead")
            play.press("End")
            if datetime.now(ZoneInfo("America/New_York")).hour:  # today's partial bar
                play.press("ArrowLeft")
            play.blur()
            ready(page)
            expect(page.locator("#at")).to_contain_text("camera-1")
        if name == "host":
            expect(page.locator("h1")).to_contain_text("camera-1")
        take(page, name)
        page.close()


def test_managed_pictures(managed, flows, open_page):
    # The setup code and all writes stay on the temporary managed test server.
    home = json.loads((ROOT / "demo/hosts.json").read_text())
    devices = home["exporters"]
    managed.worker.report({"unknown": [stranger(ip, "sFlow" if d["name"] == "switch" else "NetFlow")
                                       for ip, d in devices.items()]})
    page = open_page(managed.site.url)
    page.get_by_label("One-time code").fill(managed.code)
    page.get_by_label("User name").fill(managed.admin[0])
    page.get_by_label("Password", exact=True).fill(managed.admin[1])
    page.get_by_role("button", name="Make the account").click()
    for ip, d in devices.items():
        expect(page.locator(".edit h2")).to_have_text(f"What is {ip}?")
        field = page.get_by_label("What do you call it?")
        field.fill(d["name"])
        field.blur()
        if d["name"] == "switch":
            take(page, "setup")
        page.get_by_role("button", name="Add this device").click()
    expect(page.locator("h1")).to_contain_text("are added")
    managed.save(timezone="America/New_York", hosts=home["hosts"], networks=[
        {"id": name, "name": name, "cidrs": net["cidrs"]} for name, net in home["networks"].items()])
    with managed.worker.store.transaction() as db:
        db.execute("UPDATE jobs SET state='done' WHERE kind='apply'")
    flows((ROOT / "demo/traffic.sql").read_text(), db="default", table="flows", first=0, hours=360,
          now=int(Clock.now.timestamp()) - 4)
    times = [Clock.now - timedelta(days=i, hours=13) for i in range(14)]
    nights = [{"name": t.strftime("%Y%m%dT%H%M%SZ"), "at": int(t.timestamp())} for t in times]
    managed.worker.report({
        "collector": "ok", "unknown": [], "applied_version": managed.send("GET", "/api/admin/settings")["version"],
        "devices": [{"id": d["id"], "last_flow": ago(seconds=4), "flows_per_s": 12} for d in managed.value("devices")],
        "disk": {"used": 8e9, "total": 64e9, "days_left": 380},
        "backup": {"last_ok": nights[0]["at"], "list": nights},
    })
    page.goto(managed.site.url + "/#/admin/overview")
    expect(page.locator("h1")).to_have_text("Recording")
    take(page, "admin")
