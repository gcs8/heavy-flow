#!/usr/bin/env bash
# Download the ClickHouse version that production runs into a new directory, check it and print
# the path of the binary.  CLICKHOUSE=$(dev/fetch-clickhouse.sh /path/to/new-directory)
set -euo pipefail
version=26.8.73.10
name="clickhouse-common-static-$version"
mkdir "$1"
curl -fsSL --max-time 240 -o "$1/$name.tgz" "https://github.com/ClickHouse/ClickHouse/releases/download/v$version-lts/$name-amd64.tgz"
echo "53417e90237f9825128f486b8039e71b5d42d6f5fa34e2f8055be7d10a1f5f6c  $1/$name.tgz" | sha256sum -c - >&2
tar -xzf "$1/$name.tgz" -C "$1" "$name/usr/bin/clickhouse"
rm "$1/$name.tgz"
echo "$1/$name/usr/bin/clickhouse"
