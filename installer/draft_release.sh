#!/bin/bash
# Puts the finished packages into a draft release. Publishing it is up to a person.
set -euo pipefail

version=$(jq -r .version frontend/src-tauri/tauri.conf.json)
tag="v$version"

shopt -s nullglob
packages=(*.deb *.AppImage *.dmg *.exe *.tar.gz)
if (( ${#packages[@]} == 0 )); then
  echo "No installers found to publish."
  exit 1
fi
sha256sum -- "${packages[@]}" | tee SHA256SUMS.txt
files=("${packages[@]}" SHA256SUMS.txt)
sed "s/VERSION/$version/g" installer/release-notes.md >notes.md

case $(gh release view "$tag" --json isDraft --jq .isDraft 2>/dev/null || true) in
  false)
    echo "Version $version is already published. Raise the version first."
    exit 1
    ;;
  true) # a draft from an earlier run: put the new files in and keep its text
    gh release upload "$tag" "${files[@]}" --clobber
    gh release edit "$tag" --draft --target "$GITHUB_SHA"
    ;;
  *)
    gh release create "$tag" "${files[@]}" --draft --target "$GITHUB_SHA" \
      --title "harnassLLM $version" --notes-file notes.md
    ;;
esac
