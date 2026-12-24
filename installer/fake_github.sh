#!/bin/bash
# Takes GitHub's place on this system and offers the package as version 99.0.0 of the app:
#   fake_github.sh FILE
# The app and apt believe it, because the system trusts its certificate from now on. This changes
# the system, so it belongs in a container.
set -euo pipefail

package=$1
name=harnassLLM_99.0.0_amd64.${package##*.}
page=Arpit104147/harnassLLM/releases
mkdir -p /srv/github/www
cd /srv/github

if [[ $package == *.deb ]]; then
  dpkg-deb --raw-extract "$package" next
  sed -i 's/^Version: .*/Version: 99.0.0/' next/DEBIAN/control
  touch next/usr/lib/harnassLLM/next-version
  dpkg-deb --root-owner-group -Zgzip -z1 --build next "$name" >/dev/null
else
  { cat "$package" && echo 99.0.0; } >"$name" # it still runs with something behind its end
fi
sha256sum "$name" >SHA256SUMS.txt
jq -n --arg name "$name" --arg page "https://github.com/$page" --argjson size "$(stat -c %s "$name")" \
  --arg digest "sha256:$(cut -d' ' -f1 SHA256SUMS.txt)" \
  '{tag_name: "v99.0.0", html_url: "\($page)/tag/v99.0.0",
    assets: [{$name, $size, $digest, browser_download_url: "\($page)/download/v99.0.0/\($name)"}]}' >latest

answer() { # file, address: the server sends files that hold a whole answer
  mkdir -p "www/$(dirname "$2")"
  { printf 'HTTP/1.1 200 OK\r\nContent-Length: %s\r\nConnection: close\r\n\r\n' "$(stat -c %s "$1")" && cat "$1"; } >"www/$2"
}
answer latest "repos/$page/latest"
answer SHA256SUMS.txt "$page/download/v99.0.0/SHA256SUMS.txt"
answer "$name" "$page/download/v99.0.0/$name"

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=github.com -keyout key.pem -out certificate.pem \
  -addext "subjectAltName=DNS:github.com,DNS:api.github.com" -addext "keyUsage=critical,digitalSignature,keyCertSign" 2>/dev/null
cp certificate.pem /usr/local/share/ca-certificates/fake-github.crt
update-ca-certificates >/dev/null
echo "127.0.0.1 github.com api.github.com" >>/etc/hosts
cd www
openssl s_server -accept 443 -cert ../certificate.pem -key ../key.pem -HTTP -quiet </dev/null >/dev/null 2>&1 &
