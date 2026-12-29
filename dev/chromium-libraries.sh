#!/usr/bin/env bash
# The shared libraries that Chromium and Playwright's Node need, unpacked into a new directory without root, for the bare
# CI runner (Ubuntu 24.04, amd64). apt checks the archive's signature.
#   export LD_LIBRARY_PATH=$(dev/chromium-libraries.sh /path/to/new-directory)
#   export FONTCONFIG_FILE=/path/to/new-directory/fonts.conf
# Chromium stops when a character needs a system font and there is none.
set -euo pipefail
. /etc/os-release
[[ $VERSION_CODENAME == noble && $(dpkg --print-architecture) == amd64 ]] || { echo "only for Ubuntu 24.04 on amd64" >&2; exit 1; }
packages=(
    libatomic1 libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libdbus-1-3 libdrm2 libexpat1 libgbm1 libglib2.0-0t64
    libnspr4 libnss3 libwayland-server0 libx11-6 libxau6 libxcb1 libxcb-randr0 libxcomposite1 libxdamage1 libxdmcp6 libxext6 libxfixes3
    libxi6 libxkbcommon0 libxrandr2 libxrender1 libbsd0 libmd0 libffi8 libpcre2-8-0 libudev1 fonts-dejavu-core
)
mkdir "$1"
cd "$1"
mkdir -p lists/partial cache/archives/partial root
cat > noble.sources <<'END'
Types: deb
URIs: https://archive.ubuntu.com/ubuntu/
Suites: noble noble-updates
Components: main
Architectures: amd64
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
END
cat > apt.conf <<END
Dir::Etc::sourcelist "$PWD/noble.sources";
Dir::Etc::sourceparts "-";
Dir::State::lists "$PWD/lists";
Dir::Cache "$PWD/cache";
APT::Update::Error-Mode "any";
#clear APT::Update::Pre-Invoke;
#clear APT::Update::Post-Invoke;
#clear APT::Update::Post-Invoke-Success;
END
{
    APT_CONFIG=apt.conf apt-get -q update
    APT_CONFIG=$PWD/apt.conf apt-get -q download "${packages[@]}"
} >&2
for deb in *.deb; do dpkg-deb -x "$deb" root; done
rm -rf -- *.deb lists cache
cat > fonts.conf <<END
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig><dir>$PWD/root/usr/share/fonts</dir><cachedir>$PWD/font-cache</cachedir></fontconfig>
END
echo "$PWD/root/usr/lib/x86_64-linux-gnu"
