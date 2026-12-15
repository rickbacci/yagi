#!/bin/bash
# Opt-in developer setup. A person runs this on purpose.
#
# Packages, sudo, and loginctl linger belong here because a person chose to
# run the script.
# Idempotent. Safe to re-run.
set -euo pipefail

if command -v apt-get >/dev/null 2>&1; then
  if [ "$(id -u)" -eq 0 ]; then
    APT=(apt-get)
  else
    APT=(sudo -n apt-get)
  fi

  "${APT[@]}" update
  "${APT[@]}" install -y \
    python3 python3-pip luajit psmisc nodejs ffmpeg mpv procps jq \
    qt6-declarative-dev-tools \
    qml6-module-qtquick \
    qml6-module-qtquick-controls \
    qml6-module-qtquick-layouts \
    qml6-module-qtquick-window \
    qml6-module-qtquick-templates \
    libqt6svg6 \
    qml6-module-qtqml \
    qml6-module-qtqml-workerscript \
    dbus-user-session
elif command -v pacman >/dev/null 2>&1; then
  # Arch/Omarchy. These are the Arch packages for the same tools; Qt 6's
  # qmltestrunner, qmllint, and QML modules ship in qt6-declarative.
  if [ "$(id -u)" -eq 0 ]; then
    PACMAN=(pacman)
  else
    PACMAN=(sudo -n pacman)
  fi
  "${PACMAN[@]}" -S --needed --noconfirm \
    python python-pip luajit psmisc nodejs ffmpeg mpv procps-ng jq \
    qt6-declarative qt6-svg dbus
else
  echo "scripts/dev-setup.sh needs apt-get (Debian/Ubuntu) or pacman (Arch/Omarchy); neither is on PATH." >&2
  exit 1
fi

if [ "$(id -u)" -eq 0 ]; then
  LINK=(ln -sfn)
else
  LINK=(sudo -n ln -sfn)
fi
if ! command -v lua >/dev/null 2>&1; then
  "${LINK[@]}" "$(command -v luajit)" /usr/local/bin/lua
fi
if [ -x /usr/lib/qt6/bin/qmltestrunner ] && ! command -v qmltestrunner >/dev/null 2>&1; then
  "${LINK[@]}" /usr/lib/qt6/bin/qmltestrunner /usr/local/bin/qmltestrunner
fi
if [ -x /usr/lib/qt6/bin/qmllint ] && ! command -v qmllint >/dev/null 2>&1; then
  "${LINK[@]}" /usr/lib/qt6/bin/qmllint /usr/local/bin/qmllint
fi
# Ruff. On Arch/Omarchy, use the distro package. Elsewhere, download one pinned
# Ruff release from PyPI, check it against its published SHA-256, and put the
# binary in a directory the caller owns. Never install into the system Python,
# and never run pip as root.
RUFF_VERSION="0.17.7"

if command -v pacman >/dev/null 2>&1; then
  if [ "$(id -u)" -eq 0 ]; then
    pacman -S --needed --noconfirm ruff
  else
    sudo -n pacman -S --needed --noconfirm ruff
  fi
else
  if [ "$(id -u)" -eq 0 ]; then
    RUFF_DIR="/usr/local/bin"
  else
    RUFF_DIR="${HOME}/.local/bin"
  fi
  mkdir -p "$RUFF_DIR"
  RUFF_BIN="${RUFF_DIR}/ruff"
  if [ -x "$RUFF_BIN" ] && [ "$("$RUFF_BIN" --version 2>/dev/null || true)" = "ruff ${RUFF_VERSION}" ]; then
    echo "ruff ${RUFF_VERSION} is already in ${RUFF_DIR}"
  else
    RUFF_TMP="$(mktemp -d)"
    trap 'rm -rf "$RUFF_TMP"' EXIT
    python3 - "$RUFF_VERSION" "$RUFF_TMP" <<'PY'
import hashlib
import json
import platform
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

version, tmp = sys.argv[1], Path(sys.argv[2])

# SHA-256 of each ruff 0.17.7 wheel on PyPI (https://pypi.org/project/ruff/0.17.7/#files).
WHEELS = {
    "manylinux2014_x86_64.manylinux_2_17_x86_64": "2efb76d650e55ea77211887e8ebfad1ba419e289fe17ec2db543bdc07553489f",
    "manylinux2014_aarch64.manylinux_2_17_aarch64": "41cd3bef2a845d39dbda78bebee7e5b87d69a22e21a095575be53cd847f55317",
    "manylinux2014_armv7l.manylinux_2_17_armv7l": "ab4ec74f703b4f268742013c3ea0de5c532c1c234f43eebd8b03be6d6407db4c",
    "manylinux2014_i686.manylinux_2_17_i686": "699e0f54294962ee15cdf3aff81cbdfb9f3beb7785b397d8a13b622b8b258251",
    "manylinux2014_ppc64le.manylinux_2_17_ppc64le": "07883a843afd3bc75e484363c0ea6d32e983cd87e40c58601f7792c064a9e12e",
    "manylinux2014_s390x.manylinux_2_17_s390x": "b16bc3ef5265807c01f9121eb45f9a06deefe3ad5c459f933b3ce9055f6a9e59",
    "manylinux_2_31_riscv64": "c8bfa02dcaadfe0d207470ee0ec72146e6c9d9c6344883c941681f48ffd72d73",
    "musllinux_1_2_x86_64": "92210232f44599ec0eebe5ab3464064f73a4c0472ecc40b7e6d5c7cc2a7542fe",
    "musllinux_1_2_aarch64": "9277cff36ca5b733e9a20d5ab6c72728477f11215d44c68fec033bd9bf42a4e4",
    "musllinux_1_2_armv7l": "6fa5ef81d44ddfaa149ed7c837287537da050272b0127af0449e9c97b2e34d10",
    "musllinux_1_2_i686": "f7719af6a816271e40e3b1744952a2864df20104a172b0cebb711cf4ba1bbb82",
}

machine = platform.machine().lower()
machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
musl = any(Path("/lib").glob("ld-musl-*"))
libc = "musllinux_1_2" if musl else "manylinux"
tag = next((t for t in WHEELS if t.startswith(libc) and t.endswith("_" + machine)), None)
if tag is None:
    sys.exit(f"no pinned ruff {version} wheel for {libc} {machine}; install ruff from your distro")

name = f"ruff-{version}-py3-none-{tag}.whl"
with urllib.request.urlopen(f"https://pypi.org/pypi/ruff/{version}/json", timeout=60) as resp:
    urls = [u["url"] for u in json.load(resp)["urls"] if u["filename"] == name]
if not urls:
    sys.exit(f"PyPI does not list {name}")
if urllib.parse.urlparse(urls[0]).hostname != "files.pythonhosted.org":
    sys.exit(f"{name}: refusing download from unexpected host {urls[0]}")
with urllib.request.urlopen(urls[0], timeout=300) as resp:
    data = resp.read()

digest = hashlib.sha256(data).hexdigest()
if digest != WHEELS[tag]:
    sys.exit(f"{name}: SHA-256 {digest} does not match the pinned {WHEELS[tag]}")

wheel = tmp / name
wheel.write_bytes(data)
with zipfile.ZipFile(wheel) as zf:
    binary = zf.read(f"ruff-{version}.data/scripts/ruff")
(tmp / "ruff").write_bytes(binary)
print(f"verified {name}")
PY
    install -m 0755 "${RUFF_TMP}/ruff" "$RUFF_BIN"
    rm -rf "$RUFF_TMP"
    trap - EXIT
  fi
  case ":${PATH}:" in
    *":${RUFF_DIR}:"*) ;;
    *)
      echo "${RUFF_DIR} is not on PATH; add it so ruff can be found" >&2
      ;;
  esac
  if [ -n "${GITHUB_PATH:-}" ]; then
    echo "$RUFF_DIR" >> "$GITHUB_PATH"
  fi
fi

# A user manager lets the cgroup test run. Machines without systemd (the
# socket never appears) still skip that one test.
if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
  uid="$(id -u)"
  sudo -n mkdir -p "/run/user/${uid}"
  sudo -n chown "${uid}:$(id -g)" "/run/user/${uid}"
  sudo -n chmod 700 "/run/user/${uid}"
  sudo -n loginctl enable-linger "$(id -un)" || true
  sudo -n systemctl start "user@${uid}.service" || true
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if [ -S "/run/user/${uid}/systemd/private" ]; then
      break
    fi
    sleep 0.2
  done
  if [ ! -S "/run/user/${uid}/systemd/private" ]; then
    echo "systemd is pid 1 but user@${uid}.service has no manager socket" >&2
    exit 1
  fi
  if [ -n "${GITHUB_ENV:-}" ]; then
    echo "XDG_RUNTIME_DIR=/run/user/${uid}" >> "$GITHUB_ENV"
  fi
fi
