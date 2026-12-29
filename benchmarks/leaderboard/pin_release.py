"""Writes a published version into the files for coding benchmarks, so that none of them tests an old one.

    python3 benchmarks/leaderboard/pin_release.py <version>

The description for the Harness Leaderboard also gets the checksum, and the agent for Harbor its version.
"""

from pathlib import Path
import re
import sys
import urllib.request

MANIFEST = Path(__file__).parent / "harnassllm" / "manifest.json"
HARBOR_AGENT = Path(__file__).parents[1] / "harbor_agent.py"


def with_version(text: str, version: str) -> str:
    """Name another version in the agent for Harbor."""
    text, places = re.subn(r'(?m)^(VERSION = ")[^"]+', rf"\g<1>{version}", text)
    assert places == 1, f"{HARBOR_AGENT.name} has {places} lines with a version"
    return text


def main(version: str) -> None:
    """The checksum is the one on the release page, so an unpublished version cannot be named."""
    url = f"https://github.com/Arpit104147/harnassLLM/releases/download/v{version}/SHA256SUMS.txt"
    with urllib.request.urlopen(url, timeout=30) as page:
        sums = dict(reversed(line.split()) for line in page.read().decode().splitlines() if line.strip())
    checksum = sums[f"harnassllm-cli-{version}-linux-x86_64.tar.gz"]
    text = MANIFEST.read_text(encoding="utf-8")
    text = re.sub(r'("version": ")[^"]+', rf"\g<1>{version}", text)
    text = re.sub(r'("sha256": ")[^"]+', rf"\g<1>{checksum}", text)
    text = re.sub(r'"v\d+\.\d+\.\d+ backend/', f'"v{version} backend/', text)
    MANIFEST.write_text(text, encoding="utf-8")
    HARBOR_AGENT.write_text(with_version(HARBOR_AGENT.read_text(encoding="utf-8"), version), encoding="utf-8")
    print(f"{MANIFEST.name} and {HARBOR_AGENT.name}: version {version}, {checksum}")


if __name__ == "__main__":
    main(sys.argv[1].removeprefix("v"))
