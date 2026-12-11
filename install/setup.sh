#!/usr/bin/env bash
set -euo pipefail
profile="${1:?host, runtime, guest, radv or radv-source}"
root="$(cd "$(dirname "$0")" && pwd)"
case "$profile" in
  host|runtime|guest|radv) mapfile -t packages < "$root/$profile.packages";;
  radv-source) packages=(build-essential clang-18 cmake);;
  *) exit 2;;
esac
missing=()
for pkg in "${packages[@]}"; do
  if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -qx 'install ok installed'; then missing+=("$pkg"); fi
done
if ((${#missing[@]})); then
  # Reuse authenticated Ubuntu archives, not installed system trees or test outcomes.
  cache="${HOME}/.cache/encore-testbench/apt-archives"
  mkdir -p "$cache"
  if [[ "$profile" == host || "$profile" == runtime ]]; then
    # Bound mirror and debconf stalls in the Linux host bench; no native PS5 build.
    echo "Host dependency installation: ${#missing[@]} missing packages; bounded apt update" >&2
    sudo env DEBIAN_FRONTEND=noninteractive timeout --signal=TERM --kill-after=20s 180s \
      apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=30 \
      -o Acquire::https::Timeout=30 -o DPkg::Lock::Timeout=30 update -qq
    echo "Host dependency installation: bounded apt install" >&2
    sudo env DEBIAN_FRONTEND=noninteractive timeout --signal=TERM --kill-after=20s 420s \
      apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=30 \
      -o Acquire::https::Timeout=30 -o DPkg::Lock::Timeout=30 \
      -o Dir::Cache::archives="$cache/" -o APT::Keep-Downloaded-Packages=true \
      -o Binary::apt-get::APT::Keep-Downloaded-Packages=true \
      install -y --no-install-recommends "${missing[@]}"
  else
    sudo apt-get -o Acquire::Retries=3 update -qq
    sudo apt-get -o Acquire::Retries=3 -o Dir::Cache::archives="$cache/" -o APT::Keep-Downloaded-Packages=true -o Binary::apt-get::APT::Keep-Downloaded-Packages=true install -y --no-install-recommends "${missing[@]}"
  fi
  sudo chown -R "$(id -u):$(id -g)" "$cache"
  printf "APT cache: %s deb archives\n" "$(find "$cache" -maxdepth 1 -name '*.deb' | wc -l)"
fi
if [[ "$profile" == radv ]]; then
  if [[ ! -x "$HOME/.local/bin/meson" ]] || [[ "$("$HOME/.local/bin/meson" --version)" != 1.12.1 ]]; then
    python3 -m pip install --user --break-system-packages 'meson==1.12.1'
  fi
  if [[ -n "${GITHUB_PATH:-}" ]]; then echo "$HOME/.local/bin" >> "$GITHUB_PATH"; fi
fi
