#!/usr/bin/env python3
"""Keep this repository on the latest release of the Metal plugin.

Run by .github/workflows/sync-metal-plugin.yml. It reads the latest
metal--vX.Y.Z release of getmetal/metal-plugins. When that release is newer
than the plugin on the default branch, it replaces .claude-plugin/marketplace.json
and plugins/metal/ with the release's copies, opens a pull request, and merges it
unless AUTO_MERGE is "false". Claude's org sync runs when a pull request that
bumps the plugin version is merged, not on a direct push, so the change always
goes through a pull request.

The commit and the merge are made through the GitHub API with the workflow's
GITHUB_TOKEN, so GitHub signs them and a "require signed commits" rule passes.

Standard library only, so it runs on a stock GitHub-hosted runner.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

UPSTREAM_REPO = "getmetal/metal-plugins"
UPSTREAM_API = "https://api.github.com"
UPSTREAM_CLONE_URL = f"https://github.com/{UPSTREAM_REPO}.git"
VERSION_PATTERN = r"(\d+)\.(\d+)\.(\d+)"
TAG_PATTERN = re.compile(rf"metal--v{VERSION_PATTERN}")

MARKETPLACE = ".claude-plugin/marketplace.json"
PLUGIN_DIR = "plugins/metal"
MANIFEST = f"{PLUGIN_DIR}/.claude-plugin/plugin.json"
PLUGIN_SOURCE = f"./{PLUGIN_DIR}"
SYNC_BRANCH_PREFIX = "metal-plugin-sync/v"


class SyncError(Exception):
    """A release or repository state that the sync refuses to act on."""


# --- Releases and versions ---------------------------------------------------


def parse_version(text: str) -> tuple[int, int, int]:
    match = re.fullmatch(VERSION_PATTERN, text)
    if not match:
        raise SyncError(f"{text!r} is not a version of the form X.Y.Z")
    return (int(match[1]), int(match[2]), int(match[3]))


def latest_release(releases: list[dict]) -> dict | None:
    """Return the published metal--vX.Y.Z release with the highest version."""
    best = None
    best_version = None
    for release in releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        try:
            version = parse_version(tag_version(release.get("tag_name", "")))
        except SyncError:
            continue
        if best_version is None or version > best_version:
            best, best_version = release, version
    return best


def tag_version(tag: str) -> str:
    match = TAG_PATTERN.fullmatch(tag)
    if not match:
        raise SyncError(f"{tag!r} is not a metal--vX.Y.Z tag")
    return tag.removeprefix("metal--v")


def read_version(root: Path) -> str:
    path = root / MANIFEST
    try:
        version = json.loads(path.read_text())["version"]
    except FileNotFoundError:
        raise SyncError(f"{MANIFEST} is missing") from None
    except (json.JSONDecodeError, KeyError, TypeError):
        raise SyncError(f"{MANIFEST} has no readable version") from None
    parse_version(version)
    return version


# --- Applying a release to the working tree -----------------------------------


@dataclass
class FileEntry:
    mode: str  # Git file mode: 100644, 100755 or 120000
    content: bytes


@dataclass
class Changes:
    old_version: str
    new_version: str
    # Paths whose content or mode differs from the repository, or that are new.
    changed: dict[str, FileEntry] = field(default_factory=dict)
    # Paths that exist in the repository but not in the release.
    deleted: list[str] = field(default_factory=list)


def snapshot(root: Path) -> dict[str, FileEntry]:
    """Read the synced paths under root as Git would store them."""
    files: dict[str, FileEntry] = {}
    candidates = [root / MARKETPLACE]
    plugin_dir = root / PLUGIN_DIR
    if plugin_dir.is_dir() and not plugin_dir.is_symlink():
        candidates += sorted(plugin_dir.rglob("*"))
    for path in candidates:
        if path.is_symlink():
            files[path.relative_to(root).as_posix()] = FileEntry("120000", os.readlink(path).encode())
        elif path.is_file():
            executable = path.stat().st_mode & stat.S_IXUSR
            files[path.relative_to(root).as_posix()] = FileEntry(
                "100755" if executable else "100644", path.read_bytes()
            )
    return files


def validate_release(upstream: Path, tag: str) -> str:
    """Check that a checkout of the release holds a complete marketplace. Returns its version."""
    if not (upstream / MARKETPLACE).is_file():
        raise SyncError(f"{tag} has no {MARKETPLACE}")
    if not (upstream / PLUGIN_DIR).is_dir():
        raise SyncError(f"{tag} has no {PLUGIN_DIR}/")
    version = read_version(upstream)
    if version != tag_version(tag):
        raise SyncError(f"{tag} holds plugin version {version}, not {tag_version(tag)}")
    try:
        plugins = json.loads((upstream / MARKETPLACE).read_text())["plugins"]
        sources = [plugin["source"] for plugin in plugins]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise SyncError(f"{MARKETPLACE} in {tag} has no readable plugin list") from None
    # The sync copies only plugins/metal, so a marketplace that lists anything
    # else would arrive incomplete.
    if sources != [PLUGIN_SOURCE]:
        raise SyncError(f"{MARKETPLACE} in {tag} lists {sources}, expected only {PLUGIN_SOURCE}")
    return version


def apply_release(upstream: Path, repo: Path, tag: str) -> Changes | None:
    """Replace the marketplace file and plugin folder in repo with the release's.

    Returns None, and changes nothing, when the release isn't newer than the
    plugin in repo. Raises SyncError, and changes nothing, when the release is
    incomplete.
    """
    new_version = validate_release(upstream, tag)
    old_version = read_version(repo)
    if parse_version(new_version) <= parse_version(old_version):
        return None

    before = snapshot(repo)
    after = snapshot(upstream)

    (repo / MARKETPLACE).unlink(missing_ok=True)
    shutil.rmtree(repo / PLUGIN_DIR, ignore_errors=True)
    (repo / MARKETPLACE).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(upstream / MARKETPLACE, repo / MARKETPLACE, follow_symlinks=False)
    shutil.copytree(upstream / PLUGIN_DIR, repo / PLUGIN_DIR, symlinks=True)

    changes = Changes(old_version=old_version, new_version=new_version)
    for path, entry in after.items():
        if before.get(path) != entry:
            changes.changed[path] = entry
    changes.deleted = sorted(set(before) - set(after))
    return changes


# --- GitHub ------------------------------------------------------------------


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API returned {status}: {message}")
        self.status = status


class GitHub:
    def __init__(self, api_url: str, token: str | None):
        self.api_url = api_url.rstrip("/")
        self.token = token

    def request(self, method: str, path: str, body: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"{self.api_url}{path}", data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            raise GitHubError(error.code, error.read().decode(errors="replace")) from None
        return json.loads(payload) if payload else None


def merge_method(repo_info: dict) -> str | None:
    # GitHub signs the commit it creates for a squash or merge commit, so both
    # work with "require signed commits". It doesn't sign rebased commits, so
    # the workflow never rebases.
    if repo_info.get("allow_squash_merge", True):
        return "squash"
    if repo_info.get("allow_merge_commit"):
        return "merge"
    return None


def find_ref(gh: GitHub, repo: str, branch: str) -> str | None:
    try:
        return gh.request("GET", f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
    except GitHubError as error:
        if error.status == 404:
            return None
        raise


def head_repo(pr: dict) -> str | None:
    # A pull request from a deleted fork has no head repository.
    return (pr["head"].get("repo") or {}).get("full_name")


def create_tree(gh: GitHub, repo: str, base_tree: str, changes: Changes) -> str:
    entries = []
    for path, entry in sorted(changes.changed.items()):
        blob = gh.request(
            "POST",
            f"/repos/{repo}/git/blobs",
            {"content": base64.b64encode(entry.content).decode(), "encoding": "base64"},
        )
        entries.append({"path": path, "mode": entry.mode, "type": "blob", "sha": blob["sha"]})
    for path in changes.deleted:
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
    return gh.request("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": entries})["sha"]


def publish(
    gh: GitHub,
    repo: str,
    base: str,
    changes: Changes,
    release_url: str,
    auto_merge: bool,
) -> str:
    """Put the changes on a pull request and merge it if auto_merge. Returns the PR URL."""
    branch = f"{SYNC_BRANCH_PREFIX}{changes.new_version}"
    title = f"chore: update the Metal plugin to v{changes.new_version}"

    base_sha = gh.request("GET", f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
    base_tree = gh.request("GET", f"/repos/{repo}/git/commits/{base_sha}")["tree"]["sha"]
    tree = create_tree(gh, repo, base_tree, changes)

    # Reuse the branch when it already holds this exact tree, so a pull request
    # that is waiting for review isn't pushed to (and its approval dismissed)
    # every day.
    branch_sha = find_ref(gh, repo, branch)
    if branch_sha is None or gh.request("GET", f"/repos/{repo}/git/commits/{branch_sha}")["tree"]["sha"] != tree:
        # No author or committer: GitHub then signs the commit as the token's bot.
        commit = gh.request(
            "POST",
            f"/repos/{repo}/git/commits",
            {"message": title, "tree": tree, "parents": [base_sha]},
        )["sha"]
        if branch_sha is None:
            gh.request("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit})
        else:
            gh.request("PATCH", f"/repos/{repo}/git/refs/heads/{branch}", {"sha": commit, "force": True})

    open_prs = []
    page = 1
    while True:
        batch = gh.request("GET", f"/repos/{repo}/pulls?state=open&base={base}&per_page=100&page={page}")
        open_prs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    pr = next((p for p in open_prs if p["head"]["ref"] == branch and head_repo(p) == repo), None)
    if pr is None:
        body = (
            f"Updates the Metal plugin from v{changes.old_version} to v{changes.new_version}, "
            f"copied from {release_url}.\n\n"
            f"Opened by the Sync Metal plugin workflow. Merging this pull request syncs the "
            f"new version to the Claude organization."
        )
        pr = gh.request("POST", f"/repos/{repo}/pulls", {"title": title, "head": branch, "base": base, "body": body})

    # Close sync pull requests for older versions that were never merged.
    for other in open_prs:
        ref = other["head"]["ref"]
        if ref.startswith(SYNC_BRANCH_PREFIX) and ref != branch and head_repo(other) == repo:
            gh.request(
                "POST",
                f"/repos/{repo}/issues/{other['number']}/comments",
                {"body": f"Superseded by {pr['html_url']}."},
            )
            gh.request("PATCH", f"/repos/{repo}/pulls/{other['number']}", {"state": "closed"})
            try:
                gh.request("DELETE", f"/repos/{repo}/git/refs/heads/{ref}")
            except GitHubError:
                pass

    if not auto_merge:
        print(f"::notice::Opened {pr['html_url']}; AUTO_MERGE is off, so it waits for a person to merge it.")
        return pr["html_url"]

    # GitHub computes mergeability in the background after a push.
    details = pr
    for _ in range(20):
        details = gh.request("GET", f"/repos/{repo}/pulls/{pr['number']}")
        if details.get("mergeable") is not None:
            break
        time.sleep(3)

    method = merge_method(gh.request("GET", f"/repos/{repo}"))
    if method is None:
        raise SyncError(
            f"Could not merge {pr['html_url']}: the repository allows neither squash merging nor "
            f"merge commits. It stays open: allow one of them in Settings > General > Pull Requests, "
            f"or merge it by hand."
        )
    try:
        gh.request(
            "PUT",
            f"/repos/{repo}/pulls/{pr['number']}/merge",
            {"merge_method": method, "sha": details["head"]["sha"]},
        )
    except GitHubError as error:
        raise SyncError(
            f"Could not merge {pr['html_url']} ({error}). It stays open: check the branch rules "
            f"on {base}, or merge it by hand."
        ) from None
    try:
        gh.request("DELETE", f"/repos/{repo}/git/refs/heads/{branch}")
    except GitHubError:
        pass
    print(f"::notice::Merged {pr['html_url']}: the Metal plugin is now v{changes.new_version}.")
    return pr["html_url"]


# --- Entry point ---------------------------------------------------------------


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SyncError(f"{name} is not set")
    return value


def clone_release(tag: str, dest: Path) -> None:
    subprocess.run(
        ["git", "-c", "advice.detachedHead=false", "clone", "--quiet", "--depth", "1", "--branch", tag, UPSTREAM_CLONE_URL, str(dest)],
        check=True,
    )


def run(repo_root: Path, upstream_gh: GitHub, gh: GitHub) -> None:
    repo = env("GITHUB_REPOSITORY")
    base = env("BASE_BRANCH")
    auto_merge = os.environ.get("AUTO_MERGE", "true").lower() != "false"

    release = latest_release(upstream_gh.request("GET", f"/repos/{UPSTREAM_REPO}/releases?per_page=100"))
    if release is None:
        raise SyncError(f"{UPSTREAM_REPO} has no published metal--vX.Y.Z release")
    tag = release["tag_name"]

    current = read_version(repo_root)
    if parse_version(tag_version(tag)) <= parse_version(current):
        print(f"::notice::Already on v{current}; the latest release is {tag}. Nothing to do.")
        return

    with tempfile.TemporaryDirectory() as temp:
        upstream = Path(temp) / "metal-plugins"
        clone_release(tag, upstream)
        changes = apply_release(upstream, repo_root, tag)
    print(
        f"Updating v{changes.old_version} -> v{changes.new_version}: "
        f"{len(changes.changed)} changed or added, {len(changes.deleted)} deleted."
    )
    publish(gh, repo, base, changes, release["html_url"], auto_merge)


def main() -> int:
    try:
        token = env("GITHUB_TOKEN")
        api_url = os.environ.get("GITHUB_API_URL", UPSTREAM_API)
        # The workflow token can read a public repository on github.com, which
        # avoids the low unauthenticated rate limit. On GitHub Enterprise Server
        # the token belongs to another host, so read anonymously.
        upstream_gh = GitHub(UPSTREAM_API, token if api_url.rstrip("/") == UPSTREAM_API else None)
        run(Path.cwd(), upstream_gh, GitHub(api_url, token))
    except (
        SyncError,
        GitHubError,
        subprocess.CalledProcessError,
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
    ) as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
