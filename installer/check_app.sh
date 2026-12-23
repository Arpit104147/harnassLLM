#!/bin/bash
# Uses the finished package like a person would, on a clean Ubuntu that has no Python:
#   check_app.sh deb
#   check_app.sh AppImage
# The package lies in the folder above. This installs programs, so it belongs in a container.
set -euo pipefail

package=$(realpath "$(dirname "$0")"/../harnassLLM_*."$1")
export DEBIAN_FRONTEND=noninteractive
apt-get update -q

if [[ $package == *.deb ]]; then
  apt-get install -yq "$package"
  program=/usr/bin/harnassllm-desktop
  # What the app menu shows
  cat /usr/share/applications/harnassLLM.desktop
  test -f "/usr/share/icons/hicolor/128x128/apps/$(sed -n 's/^Icon=//p' /usr/share/applications/harnassLLM.desktop).png"
  # The programs for this check are not there yet, so this shows whether the package names all it needs
  if find $program /usr/lib/harnassLLM -type f -exec ldd {} + 2>/dev/null | grep "not found"; then
    echo "Libraries are missing"
    exit 1
  fi
else
  program=/opt/harnassLLM.AppImage
  install -m 755 "$package" $program
  apt-get install -yq --no-install-recommends fuse3 # every desktop has this, it opens the file like a disk
fi
apt-get install -yq --no-install-recommends xvfb openbox wmctrl webkit2gtk-driver curl jq procps
# Other packages may have brought a Python along. The app has to work without it.
rm -f /usr/bin/python3*
! command -v python3 python

useradd --create-home student
export DISPLAY=:99 TAURI_WEBVIEW_AUTOMATION=true LIBGL_ALWAYS_SOFTWARE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1
cd /home/student
as_student() { runuser -u student -- "$@"; }
Xvfb $DISPLAY -screen 0 1400x900x24 2>/dev/null &
sleep 1
as_student openbox 2>/dev/null &
as_student WebKitWebDriver --port=4444 &

ours='harnassllm|WebKitWebProcess|WebKitNetworkProcess'
session=""
driver() { # method, path, what to send
  curl -sS -X "$1" -H 'Content-Type: application/json' ${3:+-d "$3"} "http://127.0.0.1:4444/session$2"
}
page() { # runs JavaScript in the app's window and prints the result
  driver POST "/$session/execute/sync" "$(jq -n --arg script "$1" '{$script, args: []}')" | jq -r .value
}
element() { # finds a part of the page
  driver POST "/$session/element" "$(jq -n --arg value "$1" '{using: "css selector", $value}')" | jq -r '.value[]'
}
wait_until() { # seconds, what it is about, command
  local end=$((SECONDS + $1))
  until "${@:3}"; do
    if ((SECONDS > end)); then
      echo "This did not happen: $2"
      ps -u student -o pid,ppid,stat,args
      [[ -z $session ]] || page 'return document.body.innerText' || true
      exit 1
    fi
    sleep 0.3
  done
}
start_app() {
  local answer begin
  begin=$(date +%s%N)
  answer=$(driver POST "" "$(jq -n --arg binary "$program" \
    '{capabilities: {alwaysMatch: {"webkitgtk:browserOptions": {$binary, args: []}}}}')")
  session=$(jq -r '.value.sessionId // empty' <<<"$answer")
  [[ -n $session ]] || { echo "The window did not open: $answer"; ps -u student -o pid,args; exit 1; }
  wait_until 30 "the page shows the message box" has_message_box
  echo "The app was ready after $((($(date +%s%N) - begin) / 1000000)) ms"
}
has_message_box() { [[ $(page 'return !!document.querySelector("textarea[aria-label=Message]")') == true ]]; }
all_gone() { ! pgrep -u student -f "$ours" >/dev/null; }
backend() { # asks the backend itself, with the password that the app gave it
  local pid url token
  pid=$(pgrep -u student -x harnassllm)
  token=$(tr '\0' '\n' <"/proc/$pid/environ" | sed -n 's/^HARNASS_AUTH_TOKEN=//p')
  url=$(page 'return performance.getEntriesByType("resource").map((r) => new URL(r.name).origin)
    .find((origin) => origin.startsWith("http://127.0.0.1:"))')
  curl -sSf -H "Authorization: Bearer $token" "$url$1"
}
# An AppImage points these at itself, and then the user's own python3, git and others would fail
clean_environment() { ! tr '\0' '\n' <"/proc/$(pgrep -u student -x harnassllm)/environ" | grep -E '^(PYTHONHOME|PERLLIB|APPDIR)='; }
chats() { backend /sessions | jq length; }
one_chat() { [[ $(chats) == 1 ]]; }

wait_until 10 "the window driver answers" curl -s -o /dev/null http://127.0.0.1:4444/status
echo "=== First start"
start_app
clean_environment
[[ $(chats) == 0 ]]
[[ $(backend /workspaces | jq -r .workspace_root) == /home/student ]]
echo "--- What the page asked the backend for:"
page 'return performance.getEntriesByType("resource").map((r) => r.name).filter((n) => n.includes("127.0.0.1")).join("\n")'
echo "--- What the page shows:"
page 'return document.body.innerText'

echo "=== A new chat, made in the window"
driver POST "/$session/element/$(element 'textarea[aria-label=Message]')/value" '{"text": "Hello from a clean computer"}' >/dev/null
driver POST "/$session/element/$(element 'button[aria-label=Send]')/click" '{}' >/dev/null
wait_until 20 "the backend has the new chat" one_chat
backend /sessions | jq -c '.[] | {id, title, provider}'

echo "=== Closing the window"
wmctrl -c harnassLLM
wait_until 20 "every program of the app is gone" all_gone
driver DELETE "/$session" >/dev/null

echo "=== Second start, which then crashes"
start_app
one_chat
pkill -KILL -u student -x harnassllm-desk
wait_until 25 "every program of the app is gone" all_gone

if [[ $package == *.deb ]]; then
  echo "=== Removing the package"
  apt-get remove -yq harnass-llm
  [[ ! -e $program && ! -e /usr/lib/harnassLLM && -f /home/student/.config/local-harness/sessions.db ]]
fi
echo "=== $(. /etc/os-release && echo "$PRETTY_NAME"): $(basename "$package") works"
