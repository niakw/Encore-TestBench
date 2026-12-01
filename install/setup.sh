#!/usr/bin/env bash
set -euo pipefail
profile="${1:?host, guest, radv or radv-source}"
root="$(cd "$(dirname "$0")" && pwd)"
case "$profile" in
  host|guest|radv) mapfile -t packages < "$root/$profile.packages";;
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
  sudo apt-get -o Acquire::Retries=3 update -qq
  sudo apt-get -o Acquire::Retries=3 -o Dir::Cache::archives="$cache/" -o APT::Keep-Downloaded-Packages=true -o Binary::apt-get::APT::Keep-Downloaded-Packages=true install -y --no-install-recommends "${missing[@]}"
  sudo chown -R "$(id -u):$(id -g)" "$cache"
  printf "APT cache: %s deb archives\n" "$(find "$cache" -maxdepth 1 -name '*.deb' | wc -l)"
fi
if [[ "$profile" == radv ]]; then
  if [[ ! -x "$HOME/.local/bin/meson" ]] || [[ "$("$HOME/.local/bin/meson" --version)" != 1.12.1 ]]; then
    python3 -m pip install --user --break-system-packages 'meson==1.12.1'
  fi
  if [[ -n "${GITHUB_PATH:-}" ]]; then echo "$HOME/.local/bin" >> "$GITHUB_PATH"; fi
fi
