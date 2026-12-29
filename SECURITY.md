# Security policy

## Reporting a vulnerability

Report security issues privately through GitHub's private vulnerability reporting:

`https://github.com/gcs8/heavy-flow/security/advisories/new`

Do not open a public issue or pull request for an unpatched security problem.

Please include clear steps to reproduce and the affected version or commit. Never include real IP addresses, host names, passwords, tokens, backups, or packet captures.

## Scope

In scope:

- The Heavy Flow web UI, read-only API, and Admin API (`app/`)
- Managed sign-in, local accounts, OIDC, trusted-proxy handling, and API tokens
- The worker, collector config generation, backup/restore, and SQL scripts (`app/`, `install/`, `sql/`)
- The Heavy Flow container build (`Dockerfile`) and release workflows

Out of scope:

- Upstream software (`Akvorado`, `ClickHouse`, `Apache Kafka`, `Python`, Debian base packages), unless the problem is in how Heavy Flow configures or invokes it
- Plain HTTP used on an untrusted network (HTTP is documented as unencrypted; use HTTPS behind a reverse proxy when needed)
- Spoofed UDP flow packets on networks where UDP `2055`, `4739`, and `6343` are not restricted to your exporters upstream

## Supported versions

Fixes apply to `main` and the latest `0.x` release tag.

## Response time

Heavy Flow is maintained as a personal project. There is no promised response or fix timeline.
