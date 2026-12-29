"""Check a release tag against the first changelog entry and the resolved images."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def compose(path):
    return json.loads(subprocess.check_output([
        "docker", "compose", "--env-file", "/dev/null", "-f", path, "config", "--format", "json"
    ]))


heading = next(line for line in Path("CHANGELOG.md").read_text().splitlines() if line.startswith("## "))
match = re.fullmatch(r"## \[((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})\] - .+", heading)
if not match:
    raise SystemExit("Expected ## [X.Y.Z] - date in CHANGELOG.md")
version = match[1]
if sys.argv[1:] == ["--sync"]:
    for path in map(Path, ("compose.yaml", "demo.yaml")):
        path.write_text(re.sub(r"(ghcr\.io/gcs8/heavy-flow(?:-worker)?:)\S+", rf"\g<1>{version}", path.read_text()))
elif sys.argv[1:] != ["v" + version]:
    raise SystemExit("First changelog entry does not match tag")

project = compose("compose.yaml")
stack = project["services"]
demo = compose("demo.yaml")["services"]
for name in ("prepare", "signal", "web", "worker", "provision", "demo-web"):
    service = (demo if name == "demo-web" else stack)[name]
    suffix = "-worker" if name in ("worker", "provision") else ""
    if "build" in service or service["image"] != f"ghcr.io/gcs8/heavy-flow{suffix}:{version}":
        raise SystemExit(f"Wrong release image for {name}")

# Docker never refreshes populated volumes. Tie both mounts to this exact pin.
image = stack["outlet"]["image"]
release, digest = image.split("@sha256:")
volume = f"validator_{release.split(':')[-1]}_{digest[:12]}"
if stack["validator"]["image"] != image:
    raise SystemExit("Collector and validator pins differ")
for name, path in (("validator", "/usr/local/bin"), ("worker", "/validator")):
    mount, = (v for v in stack[name]["volumes"] if v["target"] == path)
    if mount["source"] != volume or not mount["read_only"]:
        raise SystemExit(f"Expected read-only {volume} on {name}")

env = stack["worker"]["environment"]
if env["HF_VALIDATOR_VOLUME"] != project["volumes"][volume]["name"]:
    raise SystemExit("Recovery command would name the wrong volume")

# Read each variant from the pinned index without running foreign code.
index = json.loads(subprocess.check_output(["docker", "buildx", "imagetools", "inspect", "--raw", image]))
for arch in ("amd64", "arm64"):
    hashes = set()
    for item in index["manifests"]:
        platform = item["platform"]
        if platform["os"] != "linux" or platform["architecture"] != arch:
            continue
        ref = release + "@" + item["digest"]
        target = f"linux/{arch}" + ("/" + platform["variant"] if platform.get("variant") else "")
        container = subprocess.check_output(["docker", "create", "--platform", target, ref], text=True).strip()
        try:
            with tempfile.TemporaryDirectory() as directory:
                subprocess.run(["docker", "cp", f"{container}:/usr/local/bin/akvorado", directory], check=True)
                with (Path(directory) / "akvorado").open("rb") as binary:
                    hashes.add(hashlib.file_digest(binary, "sha256").hexdigest())
        finally:
            subprocess.run(["docker", "rm", container], check=True, stdout=subprocess.DEVNULL)
    if not hashes or hashes != set(env[f"HF_VALIDATOR_{arch.upper()}"].split()):
        raise SystemExit(f"Wrong {arch} validator hashes, expected {sorted(hashes)}")
