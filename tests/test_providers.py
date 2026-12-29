"""Provider names: everywhere a provider is, and never a reason for an answer to fail."""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from app import answer as answer_module
from app.clickhouse import TICKET, ClickHouse, Ticket
from app.config import Settings
from app.errors import QueryFailed
from app.hosts import HostFile
from app.query import Question, Span, parse_items
from app.status import Api
from tests.conftest import END, FIRST, PROVIDERS, Client, Names
from tests.test_safety import SLOW, wait_until

# Every place that can show a provider. The last one names it only in the question.
QUESTIONS = [
    ("/api/explore", {"a": "host:plex", "b": "network:internet", "by": by, "limit": 100}) for by in ("b", "b_ip", "pair", "peer")
] + [
    ("/api/explore", {"a": "network:internet", "by": "a", "limit": 100}), ("/api/hosts/plex", {"limit": 100}), ("/api/overview", {"hosts": 20}),
    ("/api/talkers", {"of": "network:internet", "limit": 500}), ("/api/edges", {"a": "network:internet", "limit": 5000}), ("/api/suggest", {"q": "as", "limit": 100}),
    ("/api/explore", {"a": ["as:1002", "-as:1003"], "by": "service"}),
]


def providers(part: Any) -> Iterator[dict[str, Any]]:
    if isinstance(part, dict):
        if part.get("type") == "provider":
            yield part
        for value in part.values():
            yield from providers(value)
    elif isinstance(part, list):
        for value in part:
            yield from providers(value)


def codes(answer: dict[str, Any]) -> set[str]:
    return {note["code"] for note in answer["notes"]}


def without_names(part: Any) -> Any:
    if isinstance(part, dict):
        return {k: without_names(v) for k, v in part.items() if k not in ("name", "label", "notes", "provider")}
    return [without_names(v) for v in part] if isinstance(part, list) else part


@pytest.mark.parametrize(("path", "params"), QUESTIONS)
def test_a_provider_has_its_name_everywhere(client: Client, path: str, params: dict[str, Any]) -> None:
    answer = client.get(path, **params)
    found = {p["as"]: p for p in providers(answer)}
    assert {bool(p["name"]) for p in found.values()} == {True, False} and "no_provider_names" not in codes(answer)
    for number, provider in found.items():
        name = PROVIDERS.get(number)
        assert (provider["name"], provider["label"]) == (name, f"{name} (AS{number})" if name else f"AS{number}")


def test_an_internet_address_has_the_name_of_its_provider(client: Client) -> None:
    when = {"start": FIRST + timedelta(hours=6), "end": FIRST + timedelta(hours=7)}
    group = client.get("/api/explore", a="host:plex", b="ip:198.51.100.41", by="b_ip", source="raw", **when)["groups"][0]
    assert (group["address"], group["name"], group["as"], group["provider"]) == ("198.51.100.41", None, 64500, PROVIDERS[64500])


def test_type_ahead_finds_providers_by_name_and_number(client: Client) -> None:
    def items(q: str) -> list[str]:
        return [s["item"] for s in client.get("/api/suggest", q=q, limit=100)["suggestions"]]

    assert items("google") == ["as:1001"] and items("GOOGLE L")[0] == "as:1001"
    assert "as:1001" in items("oogle") and items("'brien \"c") == ["as:1002"] and items("nët 雪") == ["as:64500"]
    assert items("-google") == ["-as:1001"]
    assert items("as1003")[0] == "as:1003" and "as:1003" in items("1003")
    assert items("never seen") == []  # in the dictionary, but not in the last 7 days
    exact = client.get("/api/suggest", q="as65010")["suggestions"][0]
    assert (exact["item"], exact["name"]) == ("as:65010", "Never Seen Networks")


@pytest.fixture(scope="module")
def with_names(client: Client) -> list[dict[str, Any]]:
    return [client.get(path, **params) for path, params in QUESTIONS]


@pytest.mark.parametrize("broken", ["missing", "cannot load", "no right"])
def test_answers_do_not_need_the_dictionary(
    broken: str, with_names: list[dict[str, Any]], settings: Settings, other_client: Callable[[Settings], Client], flows: Callable[..., str],
    dictionary: Callable[[], None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # They all look names up the same way, so one kind of failure is enough for all of them.
    fresh, questions = other_client(settings), list(zip(QUESTIONS, with_names))[0 if broken == "missing" else -2:]
    lookups, run = [], ClickHouse._run
    monkeypatch.setattr(ClickHouse, "_run", lambda self, call, sql, *rest: ("dictGet" in sql and lookups.append(sql)) or run(self, call, sql, *rest))
    try:
        if broken == "missing":
            flows("DROP DICTIONARY default.asns")
        elif broken == "cannot load":
            Names.working = False
            dictionary()
        else:
            flows("REVOKE dictGet ON default.asns FROM heavyflow_reader")
        for (path, params), good in questions:
            answer = fresh.get(path, **params)
            assert "no_provider_names" in codes(answer), path
            assert {(p["name"], p["label"]) for p in providers(answer)} <= {(None, f"AS{n}") for n in range(1, 2**17)}, path
            assert without_names(answer) == without_names(good), path
        assert "no_provider_names" not in codes(fresh.get("/api/explore", a="network:storage", b="network:docker"))  # no provider, no note
        assert len(lookups) == 1  # a lookup that fails can cost 2 seconds, so only the first question pays for it
    finally:
        Names.working = True
        dictionary()
        flows("GRANT dictGet ON default.asns TO heavyflow_reader")
    assert "no_provider_names" in codes(fresh.get("/api/explore", a="as:1002")) and len(lookups) == 1  # the names are back, the pause is not over
    monkeypatch.setattr(answer_module.time, "monotonic", lambda now=time.monotonic: now() + answer_module.NAMES_PAUSE_SECONDS)
    again = fresh.get("/api/explore", a="host:plex", b="as:1002", by="b")
    assert again["groups"][0]["name"] == PROVIDERS[1002] and "no_provider_names" not in codes(again)


def test_a_ready_answer_does_not_wait_for_a_slot(settings: Settings, flows: Callable[..., str]) -> None:
    """Every slot is taken just when the answer only lacks its names."""
    async def ask() -> None:
        db = ClickHouse(settings)
        api, held, hogs = Api(settings, HostFile(), db), [], []
        look_up = api.provider_names

        async def hog(caller: str) -> None:
            TICKET.set(Ticket(caller))
            await db.rows(SLOW)

        async def busy_look_up(numbers: Any) -> Any:
            hogs.extend(asyncio.create_task(hog(caller)) for caller in ("one", "one", "two"))
            await asyncio.to_thread(wait_until, flows, 3)
            began = time.monotonic()
            try:
                return await look_up(numbers)
            finally:
                held.append(time.monotonic() - began)

        question = Question(Span(start=FIRST, end=END), a=parse_items(["network:internet"], HostFile()), by="a", source="hourly")
        TICKET.set(Ticket("me"))
        try:
            api.provider_names = busy_look_up  # type: ignore[method-assign]
            answer = await api.talkers(question)
            assert held[0] < 3 and answer["status"] == "ok" and answer["talkers"] and "no_provider_names" in codes(answer)
            assert {p["name"] for p in providers(answer)} == {None}
            for task in hogs:
                task.cancel()
            await asyncio.gather(*hogs, return_exceptions=True)
            api.provider_names = look_up  # type: ignore[method-assign]
            assert "no_provider_names" not in codes(await api.talkers(question))  # no pause for being busy
            # Slow queries of the same request are part of the answer, so names wait for them.
            _, (names, notes) = await asyncio.gather(db.rows("SELECT sleep(2.5)"), api.provider_names([1001]))
            assert (names, notes) == ({1001: PROVIDERS[1001]}, [])
        finally:
            for task in hogs:
                task.cancel()
            db.close()
        await asyncio.to_thread(wait_until, flows, 0)

    asyncio.run(ask())


def test_a_ready_answer_does_not_wait_for_a_silent_clickhouse(settings: Settings) -> None:
    async def ask(port: int) -> None:
        api = Api(settings, HostFile(), ClickHouse(replace(settings, clickhouse_url=f"http://127.0.0.1:{port}")))
        began = time.monotonic()
        assert await api.provider_names([1001]) == ({}, [answer_module.NO_NAMES])
        assert time.monotonic() - began < 4
        api.db.close()

    with socket.create_server(("127.0.0.1", 0)) as silent:  # accepts the connection and never answers
        asyncio.run(ask(silent.getsockname()[1]))


def test_one_lookup_tries_first_after_a_failure(settings: Settings) -> None:
    class Db:
        calls, error = 0, "timeout"

        async def rows(self, *_: Any) -> list[dict[str, Any]]:
            self.calls += 1
            await asyncio.sleep(0.01)
            if self.error:
                raise QueryFailed(self.error, "")
            return [{"number": 1001, "name": "Google LLC"}]

    async def ask() -> None:
        db = Db()
        api = answer_module.Answerer(settings, HostFile(), db)  # type: ignore[arg-type]

        async def five(error: str) -> tuple[int, int]:
            """Names found and lookups made for five answers at once, after the pause."""
            db.calls, db.error, api._names_paused_until = 0, error, 0.0
            answers = await asyncio.gather(*(api.provider_names([1001]) for _ in range(5)))
            return sum(bool(names) for names, _ in answers), db.calls

        assert await five("") == (5, 5)
        assert await five("timeout") == (0, 5)  # nobody knew yet
        assert await five("timeout") == (0, 1)
        assert await five("busy") == (0, 1) and api._names_paused_until == 0
        assert await five("") == (1, 1)
        assert await five("") == (5, 5)

    asyncio.run(ask())
