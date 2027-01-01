#!/bin/bash
# Lets a draft release only be made when the tests of the same commit have passed.
set -euo pipefail

commit=${GITHUB_SHA:?}
for _ in $(seq 100); do # at most 50 minutes. The tests need about ten, and sometimes wait for a free Mac
  result=$(gh run list --workflow ci.yml --commit "$commit" --limit 1 --json status,conclusion \
    --jq '.[0] | if . == null then "none" elif .status == "completed" then .conclusion else "running" end')
  case $result in
    success)
      echo "The tests of $commit have passed."
      exit 0
      ;;
    running | none) sleep "${SECONDS_BETWEEN_LOOKS:-30}" ;;
    *)
      echo "The tests of $commit ended with: $result. Repair them, push, and start the release again."
      exit 1
      ;;
  esac
done
echo "No finished tests of $commit were found."
exit 1
