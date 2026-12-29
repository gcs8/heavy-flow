# UI

The API serves the stats page at `/`. It needs nothing else: plain HTML, CSS and JavaScript modules in [`app/static`](../app/static), no build step, and every number comes from [the API](api.md).

| View | Address | Shows |
| --- | --- | --- |
| Mix | `#/mix` | a track per network, for 24 hours or 7 days |
| Explore | `#/explore` | traffic between two sides, split by service, host, address, pair, network, exporter or client port |
| Host | `#/solo/NAME` | everything one host talks to; without a name, the busiest host |
| Year | `#/year` | the tracks per day, on a phone per week |

There is no view for links: the collector does not store port names.

## Addresses

The question is in the address, so any page can be shared. In Explore:

`#/explore?a=h:nas,-n:Guest&b=n:Docker&dir=ab&svc=2049&t=7d&by=b`

| Part | Values |
| --- | --- |
| `a`, `b` | `h:` host, `n:` network, `i:` address or range, `as:` provider; a leading `-` leaves it out, a leading `+` means it must match as well: `a=n:Storage,+h:nas` is the NAS in Storage; `-+` is such an item, left out for now |
| `dir` | `ab`, `ba`, or nothing for both |
| `svc` | `445`, `443/udp`, `-22`, `+22`, `c51000` for a client port |
| `proto`, `exp` | protocol, exporter address |
| `t` | `7d`, or whole UTC hours: `2026-12-23T03Z_2026-12-23T10Z` |
| `by` | `svc`, `proto`, `a`, `aip`, `b`, `bip`, `pair`, `net`, `exp`, `cport` |
| `m`, `raw` | `p` packets, `r` average rate; `raw=1` for raw flows |

`scale=same` draws all tracks on one scale, `rows=all` lists up to 60 rows, and `off=1` opens the lanes of exporters whose export is off.

Mix, Host and Year name what they show in the same way. `last=24h` or `7d` (Mix, Host) is always written, because the default depends on the screen: wide ones start with 7 days. Mix and Year take `without=Docker,Guest`, Mix `open=Docker` and `all=1`, Year `since=start`, and all three `scale=same` and `off=1`.

## Setup, sign-in and Admin

Only with `HEAVY_FLOW_STATE_DIR` ([managed installs](admin-api.md)). Without it the page is byte for byte the same and asks nothing about sessions.

| Page | Address | Loads |
| --- | --- | --- |
| Setup | `/setup`, then `#devices`, `#networks`, `#done` | `door.html`, `door.js`, and `setup.js` once the first admin exists |
| Sign-in | `/signin` | `door.html`, `door.js` |
| My account | `#/account` | `account.js` and `admin.css` when it is opened, for everybody |
| Admin | `#/admin`, `#/admin/networks` and so on | `session.js` with the page; `admin/` and `admin.css` when it is opened |

- **One way of editing.** Every screen changes settings through `admin/draft.js`: change, see what will happen (the server checks it before anybody saves), save or throw away. People, tokens and jobs work at once.
- **An open page is nobody.** What a page asks by itself carries `X-Background: 1` (`ask(..., calm)`) and does not keep the session alive.
- **Nothing typed is lost** when somebody else saves first, the session ends or the reader wants to leave.
- **Unknown is not zero.** What the collector does not say shows as unknown.
- **Two devices that may see the same packets never count together** until somebody says that they see different traffic.
- **Plain HTTP at home is the normal case.** Nothing may depend on a browser function that only exists on HTTPS and localhost. The tests visit `http://heavy-flow.lan` for that.
- Times are in the site's time zone, which the server writes into the page.
- The first account and sign-in are plain forms that work without scripts. `door.js` puts the full page in their place.
- Before sign-in only the files in `ASSETS` ([`app/admin.py`](../app/admin.py)) can be read. A new import in `door.js` has to be added there.

## Rules it keeps

- **Empty is never just empty.** No data yet, no data, none seen, cannot be seen, no longer kept, too broad, failed, cancelled and still loading each look different. A failed list does not take the page with it.
- **The address is the whole state.** Nothing is remembered behind it. The links in the header carry the window and the muted networks along, in the open.
- **No figure, period or cause that the page does not have.** How much of a period has data comes from one place, `facts()` in `parts.js`. A recorder lane shows when an exporter sent flows, whether they are counted or not. Exporters with `"exports": false` that send nothing share one line; one that should send and does not always stays visible.
- **A new question stops the old one**, and a slow one can be cancelled. The API then stops its query in ClickHouse too.
- **Names from the network are text.** Nothing builds HTML from strings, and the browser enforces it with Trusted Types.
- **Nothing comes from another site.** The Content-Security-Policy in [`app/ui.py`](../app/ui.py) also forbids inline scripts and styles.
- Times are US Eastern, or in the time zone of a managed install. The page reloads its numbers when another hour is complete.
- The licence of the provider data asks for the DB-IP link. It shows wherever providers do.

Fonts: Heavy Flow Text and Heavy Flow Mono, renamed subsets of Red Hat Text and Red Hat Mono 1.03, under the [SIL Open Font License](../app/static/fonts/OFL.txt). See `THIRD_PARTY_NOTICES.md` for the rebuild command.

## Tests

```
.venv/bin/python -m playwright install chromium-headless-shell
CLICKHOUSE=/path/to/clickhouse .venv/bin/python -m pytest tests_ui
```

They open every view in Chromium over the real API and synthetic flows, and compare the figures on screen with the API's answers. CI adds `-m "not extra"` to stay short; run all of them before a change to the page.
