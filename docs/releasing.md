# Building a release

Only a `vX.Y.Z` tag in the public repository can publish. No floating tags. Before tagging:

1. Write the version and date in the first `## [X.Y.Z] - YYYY-MM-DD` heading of `CHANGELOG.md`. Run `python3 scripts/check_release.py --sync` to copy that version into the two `x-images` pins in `compose.yaml` and the demo. Compose cannot concatenate a YAML alias and an image name. Commit the pins with the changelog.
2. When changing Akvorado, replace the validator volume key, both mounts and the worker's recovery volume name. Include the version and first 12 characters of the index digest. Update the SHA-256 pins for each architecture, including optimized variants. Never reuse the old volume.
3. Run `python3 scripts/check_release.py vX.Y.Z` with Docker and Buildx. It compares the pins with files copied from the official images without running them. Test the installation as described in [Compose](compose.md).

## What `release.yml` does

The **build** job can read the repository but cannot publish. It checks the tag, packs the install files and writes their SHA-256 checksum. Pinned BuildKit builds both targets for amd64 and arm64 into a loopback registry. Pinned Skopeo copies both indexes with provenance and SBOM into OCI layouts. The job checks each platform for Akvorado, scans for fixable HIGH and CRITICAL vulnerabilities with Trivy, and tests web liveness, worker imports and ClickHouse. Arm runs under QEMU. The layouts, digests, commit and install files travel together as one artifact.

Only **publish** can write. It checks the tag still points at that commit, refuses a finished release and uploads the archive and checksum to a draft. It pushes missing image tags, accepts identical digests and stops on any disagreement. The release leaves draft last. Restrict tag and package writes to the release process: a registry lookup and a push are separate operations.

**If publishing fails, re-run failed jobs, not all jobs.** This reuses the checked artifact. A rebuild can produce new digests even from the same commit. Never replace a conflicting image. Investigate the mismatch and use a new version if necessary. Confirm both packages are publicly readable before announcing the release.

## When the vulnerability scan fails

A scan failure on an existing commit is usually a Debian package update in the `python:3.12-slim` base image or a Python dependency in `requirements.lock`.

- For a Debian base package fix: update the pinned `python:3.12-slim@sha256:...` digest in [`Dockerfile`](../Dockerfile) in a small pull request.
- For a Python package fix: update `requirements.txt`, run `python scripts/dependency_locks.py update`, verify `python scripts/check_licenses.py`, and run CI.

## Row-read benchmark

The `benchmark` job in `.github/workflows/ci.yml` runs 12 API questions against a fixed synthetic year (`tests/benchmark.py`) and uploads `benchmark.jsonl`. Keep that JSON summary in release notes when checking query performance across releases.
