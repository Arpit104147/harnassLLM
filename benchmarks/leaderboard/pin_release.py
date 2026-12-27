"""Writes a published version and its checksum into the description for the Harness Leaderboard.

    python3 benchmarks/leaderboard/pin_release.py 0.6.6
"""

from pathlib import Path
import re
import sys
import urllib.request

MANIFEST = Path(__file__).parent / "harnassllm" / "manifest.json"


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
    print(f"{MANIFEST.name}: version {version}, {checksum}")


if __name__ == "__main__":
    main(sys.argv[1].removeprefix("v"))
