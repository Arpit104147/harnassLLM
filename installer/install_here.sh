#!/bin/bash
# Installs the finished package on this computer, as a person would, and prints where its backend is:
#   install_here.sh deb|AppImage|dmg|exe
# The package lies in the current folder. This changes the system, so it belongs on a machine of GitHub.
set -euo pipefail
trap 'echo "Stopped in line $LINENO: $BASH_COMMAND" >&2' ERR

shopt -s nullglob
packages=(harnassLLM_*."$1")
((${#packages[@]} == 1)) || { echo "There are ${#packages[@]} packages of this kind here" >&2; exit 1; }
package=$PWD/${packages[0]}

case $1 in
  deb)
    sudo apt-get update -q >&2
    sudo apt-get install -yq "$package" >&2
    backend=/usr/lib/harnassLLM/backend/harnassllm
    ;;
  AppImage) # it would show its files only while its window is open, so they are taken out of it
    chmod +x "$package"
    "$package" --appimage-extract >/dev/null
    backend=$PWD/squashfs-root/usr/lib/harnassLLM/backend/harnassllm
    ;;
  dmg)
    disk=$(mktemp -d)
    hdiutil attach "$package" -nobrowse -readonly -mountpoint "$disk" >&2
    cp -R "$disk/harnassLLM.app" /Applications/
    hdiutil detach "$disk" >&2
    xattr -cr /Applications/harnassLLM.app # as the README says
    backend=/Applications/harnassLLM.app/Contents/Resources/backend/harnassllm
    ;;
  exe) # /S: without questions, for this user only. Git's shell would take a word with one slash as the name of a folder
    MSYS2_ARG_CONV_EXCL='*' "$package" /S
    backend=$(cygpath -u "$LOCALAPPDATA")/harnassLLM/backend/harnassllm.exe
    for _ in $(seq 120); do # until the last file is there
      [[ -f $backend ]] && break
      sleep 1
    done
    backend=$(cygpath -m "$backend")
    ;;
esac
[[ -f $backend ]] || { echo "The package was installed, but there is no $backend" >&2; exit 1; }
echo "$backend"
