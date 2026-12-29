"""Check every layer of a single-platform Docker save archive, including deleted files."""
import json
import sys
import tarfile
from pathlib import PurePosixPath


def check(layer):
    # Go build information survives stripping and renaming the executable.
    signature = b"path\takvorado/cmd/akvorado"
    for entry in layer:
        if PurePosixPath(entry.name).name == "akvorado" and not entry.isdir():
            raise SystemExit("Unexpected akvorado file in image")
        if entry.isfile() and entry.size >= len(signature):
            with layer.extractfile(entry) as f:
                tail = b""
                while chunk := f.read(1024 * 1024):
                    block = tail + chunk
                    if signature in block:
                        raise SystemExit("Unexpected Akvorado build signature in image")
                    tail = block[-len(signature):]


with tarfile.open(sys.argv[1]) as image:
    manifest, = json.load(image.extractfile("manifest.json"))
    config = json.load(image.extractfile(manifest["Config"]))
    if config["architecture"] != sys.argv[2] or not manifest["Layers"]:
        raise SystemExit("Wrong architecture or empty image")
    for name in manifest["Layers"]:
        with tarfile.open(fileobj=image.extractfile(name), mode="r|*") as layer:
            check(layer)
    print(f"Checked {len(manifest['Layers'])} layers ({sys.argv[2]})")
