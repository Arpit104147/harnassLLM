#!/bin/bash
# Uses the finished package like a person would, on a clean Ubuntu that has no Python:
#   check_app.sh deb
#   check_app.sh AppImage
# The package lies in the folder above. This installs programs, so it belongs in a container.
set -euo pipefail
trap 'echo "Stopped in line $LINENO: $BASH_COMMAND"' ERR

package=$(realpath "$(dirname "$0")"/../harnassLLM_*."$1")
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
useradd --create-home student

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
  program=/home/student/harnassLLM.AppImage
  install -o student -m 755 "$package" $program
  apt-get install -yq --no-install-recommends fuse3 # every desktop has this, it opens the file like a disk
fi
apt-get install -yq --no-install-recommends xvfb openbox wmctrl webkit2gtk-driver curl jq procps sqlite3 \
  ca-certificates openssl dbus
# Other packages may have brought a Python along. The app has to work without it.
rm -f /usr/bin/python3*
! command -v python3 python

"$(dirname "$0")"/fake_github.sh "$package"
export DISPLAY=:99 TAURI_WEBVIEW_AUTOMATION=true LIBGL_ALWAYS_SOFTWARE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1
export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt # with the certificate of the stand-in for GitHub
export HARNASS_BROWSER=own # no browser of this system is looked for. There is none, and a later package may bring one
cd /home/student
as_student() { runuser -u student -- "$@"; }
Xvfb $DISPLAY -screen 0 1400x900x24 2>/dev/null &
sleep 1
as_student openbox 2>/dev/null &
as_student WebKitWebDriver --port=4444 &

ours='harnassllm|WebKitWebProcess|WebKitNetworkProcess|chrome-headless-shell'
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
click() { driver POST "/$session/element/$(element "$1")/click" '{}' >/dev/null; }
shows() { [[ $(page 'return document.body.innerText') == *"$1"* ]]; }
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
backend() { # path, method, what to send. Through the window, since no other program can read the password that the app gave it
  local script='const [path, method, body, done] = arguments;
    window.__TAURI_INTERNALS__.invoke("get_backend_connection")
      .then((c) => fetch(c.url + path, {
        method, body: body || undefined, headers: { Authorization: `Bearer ${c.token}`, "Content-Type": "application/json" } }))
      .then((answer) => answer.text()).then(done, (problem) => done(String(problem)));'
  driver POST "/$session/execute/async" "$(jq -n --arg script "$script" --arg path "$1" --arg method "${2:-GET}" --arg body "${3:-}" \
    '{$script, args: [$path, $method, $body]}')" | jq -r .value
}
# What others can see of the backend: not the password. An AppImage points the other variables at itself, and then the
# user's own python3, git and others would fail. The backend hides its variables, so reading them takes SYS_PTRACE
clean_environment() {
  local shown
  shown=$(tr '\0' '\n' <"/proc/$(pgrep -u student -x harnassllm)/environ") || return 1
  ! grep -oE '^(PYTHONHOME|PERLLIB|APPDIR)=|^HARNASS_AUTH_TOKEN=.' <<<"$shown"
}
# From the file, because after an update there is a window that the driver does not know
chats() { as_student sqlite3 -readonly /home/student/.config/local-harness/sessions.db 'SELECT COUNT(*) FROM sessions'; }
one_chat() { [[ $(chats) == 1 ]]; }
# The app's own browser. The routes are those that the settings use, see server/routes_browser.py
browser() { backend /browser | jq -r "$1"; }
browser_is_done() { [[ $(browser .busy) == false ]]; }
get_the_browser() { # as with a click on its button
  backend /browser/download POST >/dev/null
  wait_until 400 "the browser is downloaded and tried" browser_is_done
}
serve_a_page() { # its title is only right after a browser has run its script. Perl is a part of every Debian and Ubuntu
  perl -MIO::Socket::INET -e '
    my $door = IO::Socket::INET->new(LocalAddr => "127.0.0.1", LocalPort => 8123, Listen => 5, ReuseAddr => 1) or die "no port";
    my $page = q{<!doctype html><title>Before</title><h1>Tea</h1><script>document.title = "After " + 6 * 7</script>};
    while (my $visit = $door->accept) {
      while (my $line = <$visit>) { last if $line eq "\r\n" }
      print $visit "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: " . length($page) . "\r\n\r\n$page";
      close $visit;
    }' &
}
looks_at_the_page() { # with the browser of the app, which then goes on for a moment
  local id said
  id=$(backend /sessions | jq -r '.[0].id')
  said=$(backend "/sessions/$id/servers/inspect" POST '{"url": "http://127.0.0.1:8123/", "confirm_port": true}')
  jq -c . <<<"$said"
  [[ $(jq -r .title <<<"$said") == "After 42" ]] && pgrep -u student -f chrome-headless-shell >/dev/null
}
has_window() { [[ $(wmctrl -l) == *harnassLLM* ]]; }
running() { pgrep -u student -x "harnassllm|harnassllm-desk" | sort | xargs; }
started_again() { # with two new programs, and the chat is still there
  local now
  now=$(running)
  [[ $now == *" "* && $now != *" "*" "* ]] && ! grep -qwE "${before// /|}" <<<"$now" && one_chat 2>/dev/null
}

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
click 'button[aria-label=Send]'
wait_until 20 "the backend has the new chat" one_chat
backend /sessions | jq -c '.[] | {id, title, provider}'

echo "=== The app gets a browser of its own"
[[ -z $(browser .source) ]] # there is none yet
get_the_browser
helps=$(browser .build.command)
if [[ -n $helps ]]; then # as on a fresh system, which lacks some libraries
  echo "--- The app says: $(browser .build.error)"
  echo "--- It names this command: $helps"
  [[ $helps == "sudo apt install "* ]]
  read -ra packages <<<"${helps#sudo apt install }"
  apt-get install -yq --no-install-recommends "${packages[@]}"
  get_the_browser
fi
[[ $(browser .source) == own ]] || { browser .; exit 1; }
echo "The app uses $(browser .program)"
serve_a_page
looks_at_the_page

echo "=== Closing the window"
wmctrl -c harnassLLM
wait_until 20 "every program of the app is gone" all_gone
driver DELETE "/$session" >/dev/null

echo "=== Second start, which then crashes"
start_app
one_chat
looks_at_the_page # so that a browser runs too
pkill -KILL -u student -x harnassllm-desk
wait_until 25 "every program of the app is gone" all_gone
driver DELETE "/$session" >/dev/null || true

echo "=== One click gets the next version"
start_app
button='.update-notice .btn.primary'
wait_until 20 "the next version is offered" shows "Version 99.0.0 is available"
before=$(running)
if [[ $package == *.deb ]]; then
  mkdir -p /run/dbus
  dbus-daemon --system --fork
  action=com.arpit104147.harnassllm.update
  { pkaction --verbose --action-id $action || true; } | grep "auth_admin$" # the one of 22.04 always ends with 1
  echo "--- Nobody is here who could be asked for the password"
  click "$button"
  wait_until 60 "the command for a terminal is shown" shows "sudo apt install /home/student/"
  page 'return document.querySelector(".update-notice").innerText'
  echo "--- Now the system answers as if the password was typed, but only for this action"
  mkdir -p /etc/polkit-1/rules.d /etc/polkit-1/localauthority/50-local.d
  echo "polkit.addRule(function (action, subject) {
    if (action.id == '$action' && subject.user == 'student') return polkit.Result.YES;
  });" >/etc/polkit-1/rules.d/00-update.rules
  printf '[update]\nIdentity=unix-user:student\nAction=%s\nResultAny=yes\n' $action \
    >/etc/polkit-1/localauthority/50-local.d/update.pkla # Ubuntu 22.04 reads this one
  sleep 2
  code=0
  as_student pkexec /usr/lib/harnassLLM/install-update "$package" 99.0.0 >/dev/null 2>&1 || code=$?
  [[ $code == 11 ]] || { echo "A file that is not on GitHub ended with $code"; exit 1; }
fi
click "$button"
wait_until 90 "the app starts again by itself" started_again
# The backend hides the password as soon as it runs, which is a moment after its program is there
wait_until 20 "nothing of the new backend shows that others must not see" clean_environment
if [[ $package == *.deb ]]; then
  [[ $(dpkg-query -W -f='${Version}' harnass-llm) == 99.0.0 && -f /usr/lib/harnassLLM/next-version ]]
else
  cmp $program /srv/github/harnassLLM_99.0.0_amd64.AppImage
fi
wait_until 20 "the window is there again" has_window # the backend is ready before it
wmctrl -c harnassLLM
wait_until 20 "every program of the app is gone" all_gone
driver DELETE "/$session" >/dev/null || true

if [[ $package == *.deb ]]; then
  echo "=== Removing the package"
  apt-get remove -yq harnass-llm
  [[ ! -e $program && ! -e /usr/lib/harnassLLM && -f /home/student/.config/local-harness/sessions.db ]]
fi
echo "=== $(. /etc/os-release && echo "$PRETTY_NAME"): $(basename "$package") works"
