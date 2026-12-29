# Licensing

## Our license

Heavy Flow is licensed under the [MIT License](../LICENSE). That covers our Python code, SQL, scripts, HTML, CSS, JavaScript, and SVG icons. The web UI uses no third-party JavaScript library or icon pack.

## What we ship

Both images include the notices in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) at `/app/THIRD_PARTY_NOTICES.md`.

- **Python runtime packages** (`requirements.lock`): permissive licenses only (MIT, BSD-3-Clause, Apache-2.0, PSF-2.0).
- **Fonts** (`app/static/fonts/heavy-flow-text.woff2`, `heavy-flow-mono.woff2`): `Heavy Flow Text` and `Heavy Flow Mono`, renamed character subsets of Red Hat Text and Red Hat Mono 1.03 under the [SIL Open Font License 1.1](../app/static/fonts/OFL.txt). They are renamed so the Reserved Font Name "Red Hat" is not used; copyright and OFL notices stay inside the font files and in `OFL.txt`. The rebuild command is in `THIRD_PARTY_NOTICES.md`.
- **Container base image**: `python:3.12-slim` pinned by digest in [`Dockerfile`](../Dockerfile) (CPython under `PSF-2.0` plus unmodified Debian 13 trixie packages under their own licenses, including GPL-2.0, GPL-3.0, and LGPL-2.1+). Debian copyright files stay inside the image at `/usr/share/doc/*/copyright`. `THIRD_PARTY_NOTICES.md` gives the `dpkg-query` command to list exact installed source package versions and links to Debian's archive and `snapshot.debian.org`.

The default web image does not ship the ClickHouse client, Chromium or other dev tools. The `heavy-flow-worker` image adds the pinned ClickHouse client for database setup, repair and Native backup verification. Its license is Apache-2.0.

## What runs beside it

A deployment starts unmodified upstream containers alongside Heavy Flow:

- **Akvorado** (`AGPL-3.0-only`) — flow collector and enricher; its web console is not exposed.
- **ClickHouse** (`Apache-2.0`) — time-series database.
- **Apache Kafka** (`Apache-2.0`) — message broker between Akvorado components.

Heavy Flow does not bundle, link, embed, or modify Akvorado. Users pull the official Akvorado image directly. Docker seeds a local volume from that image. The worker mounts it read-only and runs `akvorado outlet --check` as a separate process, even when the outlet is down. Neither published image contains the program.

## The data

- **DB-IP Lite ASN (`CC BY 4.0`)**: downloaded at run time, never bundled in our repository or image. Every page that shows providers or internet addresses includes the required `IP Geolocation by DB-IP` link to `https://db-ip.com`.
- **AS organization names (`default.asns`)**: served by the unmodified Akvorado container from `vincentbernat/asn2org` (script `CC0-1.0`), which combines PeeringDB (subject to the PeeringDB AUP), five RIR IRR databases, and DB-IP Lite ASN (`CC BY 4.0`). Heavy Flow does not bundle `asns.csv`.

## How the CI check works

`scripts/check_image.py` checks each layer of both images in the Compose smoke test and before publishing. It rejects an `akvorado` file or a renamed binary with the Akvorado Go build signature.

`scripts/check_licenses.py` runs in CI on every pull request and push to `main`. Using only the Python standard library, it reads every package pinned in `requirements.lock`, inspects its installed wheel metadata (`License-Expression`, `Classifier`, and `License`), and fails the build if any runtime package is missing, has an unknown license, or uses a copyleft or otherwise non-permissive license.

## Open questions

*These notes are engineering analysis, not legal advice. Points below should be confirmed with a lawyer before commercial distribution or wider packaging changes.*

1. **Base image GPL/LGPL packages**: `THIRD_PARTY_NOTICES.md` lists the base image digest, `dpkg-query` instructions, and Debian's archive / `snapshot.debian.org`, with no separate written source offer. Confirm whether publishing public images from `python:3.12-slim` needs a self-hosted source mirror or a smaller base under GPL-2.0 §3 / GPL-3.0 §6.
2. **External data terms**: confirm whether showing `asn2org` provider names in a self-hosted monitor fits PeeringDB's "Internet operational purposes" AUP, and whether the DB-IP footer link should also be paired with a visible CC BY 4.0 license link in an About view.
3. **Combined stack boundary**: confirm that shipping a Compose setup that configures and runs unmodified Akvorado alongside Heavy Flow stays a clean AGPL-3.0 §5 aggregate for the intended distribution model.
