"""Download official SKAB v0.9.0 CSV files into data_external/ and verify SHA-256.

Downloads only CSV data files and upstream README/LICENSE text. Copies zero
GPL-licensed Python or notebook code into the repository.
"""

import json
import os
import sys
import urllib.request

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

from config import MANIFEST_DIR, SKAB_COMMIT, SKAB_DIR
from datasets import sha256_file

RAW_BASE = f"https://raw.githubusercontent.com/waico/SKAB/{SKAB_COMMIT}"


def _download(url: str, dest: str) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "DePIN-Guard-SKAB-Fetcher"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    with open(dest, "wb") as f:
        f.write(data)


def main(target_dir: str = SKAB_DIR) -> None:
    manifest_path = os.path.join(MANIFEST_DIR, "skab_v0_9_manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    expected_commit = manifest["provenance"]["pinned_commit"]
    if expected_commit != SKAB_COMMIT:
        raise ValueError(f"Commit mismatch: {expected_commit} != {SKAB_COMMIT}")

    # Reference metadata only (zero code files)
    for remote, local in (
        ("README.md", "UPSTREAM_README.md"),
        ("LICENSE", "UPSTREAM_LICENSE.txt"),
        ("data/README.md", "DATA_README.md"),
    ):
        dest = os.path.join(target_dir, local)
        if not os.path.exists(dest):
            _download(f"{RAW_BASE}/{remote}", dest)

    verified = 0
    downloaded = 0
    for run_id, meta in sorted(manifest["runs"].items()):
        dest = os.path.join(target_dir, *run_id.split("/"))
        expected_sha = meta["sha256"].lower()
        if not os.path.exists(dest) or sha256_file(dest).lower() != expected_sha:
            _download(f"{RAW_BASE}/data/{run_id}", dest)
            downloaded += 1
        actual_sha = sha256_file(dest).lower()
        if actual_sha != expected_sha:
            raise ValueError(f"SHA-256 mismatch for {run_id}: {actual_sha} != {expected_sha}")
        verified += 1

    print(f"SKAB v0.9.0 ready in {target_dir} (verified={verified}, downloaded={downloaded})")


if __name__ == "__main__":
    main()
