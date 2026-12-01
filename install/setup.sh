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
  sudo apt-get -o Acquire::Retries=3 update -qq
  sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends "${missing[@]}"
fi
if [[ "$profile" == radv ]]; then
  if [[ ! -x "$HOME/.local/bin/meson" ]] || [[ "$("$HOME/.local/bin/meson" --version)" != 1.12.1 ]]; then
    python3 -m pip install --user --break-system-packages 'meson==1.12.1'
  fi
  if [[ -n "${GITHUB_PATH:-}" ]]; then echo "$HOME/.local/bin" >> "$GITHUB_PATH"; fi
fi
