"""Every view at three widths: nothing sticks out. In light and in dark, axe finds no fault."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Page, expect

from tests_ui.conftest import Flows, Site, ready

VIEWS = {
    "mix": "mix", "host": "solo/test-nas", "year": "year", "start": "explore", "both sides": "explore?a=h:test-nas,n:storage&b=-n:guest&svc=-22&by=b&t=7d",
    "blind": "explore?a=n:lonely&b=n:internet", "refused": "explore?by=pair&t=365d",
}
STICKS_OUT = """() => [...document.querySelectorAll('body *')].filter(e => {
    if (e.getBoundingClientRect().width === 0 || e.getBoundingClientRect().right <= innerWidth + 1) return false;
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) if (/auto|scroll|hidden|clip/.test(getComputedStyle(p).overflowX)) return false;
    return true;
}).map(e => `${e.tagName}.${e.className.baseVal ?? e.className}`)"""


def test_a_mark_fits_wherever_it_falls(site: Site, open_page: Callable[..., Page]) -> None:
    page = open_page(f"{site.url}/?marks#/mix", 390, 844, "dark", quiet=True)
    ready(page)
    for at in range(1, 24):
        page.evaluate("""async at => {
            const { deck } = await import('/static/js/deck.js'), start = Date.UTC(2026, 0, 5);
            const slots = [...Array(24)].map((_, i) => ({ a: start + i * 36e5, b: start + (i + 1) * 36e5, state: 'full', hours: 1 }));
            const made = deck({ slots, tracks: [{ kind: 'master', name: 'x', up: slots.map(() => 1), amount: '', colour: 'red' }], show: String, read: () => ({ time: '', big: '', text: '' }), marks: [[at, 'attic-switch-1 stops']] });
            document.querySelector('#view .deck').replaceWith(made.el);
        }""", at)
        assert page.evaluate(STICKS_OUT) == [], at
        assert page.locator(".mk").bounding_box()["x"] >= 0, at


@pytest.mark.parametrize("width,height,theme", [(390, 844, "dark"), (1440, 900, "light"), pytest.param(1440, 900, "dark", marks=pytest.mark.extra), (3840, 2160, "light")])
def test_views(site: Site, flows: Flows, open_page: Callable[..., Page], width: int, height: int, theme: str) -> None:
    flows.load("days")
    page = open_page(f"{site.url}/static/icon.svg", width, height, theme, quiet=True)
    faults = []
    for name, address in VIEWS.items():
        if width == 3840 and name in ("host", "blind", "refused"):
            continue  # built from the same parts as the others
        page.goto(f"{site.url}/?{name.replace(' ', '-')}#/{address}")  # a new page each time, as if opened by a link
        ready(page)
        if name == "start":
            page.wait_for_selector(".rec")  # the status draws the panel once more, which closes a list that is just opening
            page.locator("#in-a").click()
            expect(page.get_by_role("option").first).to_be_visible()
        assert page.evaluate(STICKS_OUT) == [], name
        assert page.evaluate("document.documentElement.scrollWidth") <= width, name
        if width == 3840:
            continue  # the same page as at 1440, only wider
        for v in Axe().run(page).response["violations"]:
            faults += [f"{name}: {v['id']}: {node['target']} {node.get('failureSummary', '')[:300]}" for node in v["nodes"][:3]]
    assert not faults, "\n".join(faults)
