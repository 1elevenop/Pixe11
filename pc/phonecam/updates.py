"""Update check: is a newer GitHub Release out than this build?

Reads `releases/latest` of the public repo (no token: GitHub allows 60 such calls an hour per IP, and the
app asks at most once per CHECK_EVERY_S). Drafts and pre-releases are never "latest", so publishing a
pre-release does not notify anyone. The tag (`v0.3.0`) is the release's version. Nothing here touches Qt:
ui.MainWindow runs `fetch_latest` on a worker thread and shows the result.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import asdict, dataclass

from .version import __version__

REPO = "1elevenop/Pixe11"
# PIXE11_UPDATE_URL points the check at another releases/latest JSON (testing the updater against a local
# server); the installer then also accepts downloads from that server's host.
API_URL = os.environ.get("PIXE11_UPDATE_URL") or f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{REPO}/releases/latest"
WINDOWS_ASSET = "Pixe11-windows-x64.zip"
CHECK_EVERY_S = 6 * 3600
ENABLED = True  # tests switch the network check off (conftest.py)

_VERSION_RE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


@dataclass(frozen=True)
class Release:
    version: str        # "0.3.0" (the tag without its v)
    notes: str          # the release text, Markdown
    page_url: str       # the release on GitHub
    download_url: str   # the Windows zip, or the release page when it has none
    size: int = 0       # the zip's size in bytes (0: unknown, no zip)
    sha256: str = ""    # the zip's SHA-256 as GitHub reports it (its asset "digest"), "" when it gives none


def parse_version(text: str) -> tuple[int, int, int] | None:
    """`v0.3.0`, `0.3` or `1` as a comparable tuple; None for anything else (`nightly`, `v1.0-beta`)."""
    m = _VERSION_RE.fullmatch(text.strip())
    if m is None:
        return None
    return tuple(int(g or 0) for g in m.groups())  # type: ignore[return-value]


def is_newer(remote: str, local: str = __version__) -> bool:
    r, l = parse_version(remote), parse_version(local)
    return r is not None and l is not None and r > l


def release_from_api(data: dict) -> Release | None:
    """The GitHub API's release JSON as a Release; None for a draft, pre-release or unversioned tag."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = data.get("tag_name")
    if not isinstance(tag, str) or parse_version(tag) is None:
        return None
    page = data.get("html_url") if isinstance(data.get("html_url"), str) else RELEASES_URL
    download, size, sha256 = page, 0, ""
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == WINDOWS_ASSET and asset.get("browser_download_url"):
            download = asset["browser_download_url"]
            size = asset.get("size") if isinstance(asset.get("size"), int) else 0
            digest = asset.get("digest")
            if isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
                sha256 = digest[7:].lower()
    body = data.get("body")
    return Release(version=tag.strip().lstrip("v"), notes=body if isinstance(body, str) else "",
                   page_url=page, download_url=download, size=size, sha256=sha256)


def fetch_latest(timeout: float = 10.0, opener=urllib.request.urlopen) -> Release | None:
    """One request to GitHub. Raises OSError (offline, timeout, HTTP error) or ValueError (bad JSON)."""
    req = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"Pixe11/{__version__}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with opener(req, timeout=timeout) as resp:
        return release_from_api(json.loads(resp.read().decode("utf-8")))


def to_json(release: Release | None) -> str:
    return json.dumps(asdict(release)) if release is not None else ""


def from_json(text: str) -> Release | None:
    """A Release saved by `to_json` (QSettings `updates/latest`); None if empty or unreadable."""
    try:
        data = json.loads(text) if text else None
        return Release(**{k: str(data[k]) for k in ("version", "notes", "page_url", "download_url")},
                       size=int(data.get("size") or 0), sha256=str(data.get("sha256") or ""))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
