"""Tests for sync_metal_plugin.py. Run: python3 -m unittest discover -s .github/scripts"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import sync_metal_plugin as sync


def write(root: Path, path: str, content: str | bytes) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        target.write_bytes(content)
    else:
        target.write_text(content)


def marketplace(source: str = "./plugins/metal") -> str:
    return json.dumps({"name": "metal", "plugins": [{"name": "metal", "source": source}]})


def manifest(version: str) -> str:
    return json.dumps({"name": "metal", "version": version})


def make_plugin(root: Path, version: str, files: dict[str, str | bytes]) -> None:
    write(root, sync.MARKETPLACE, marketplace())
    write(root, sync.MANIFEST, manifest(version))
    for path, content in files.items():
        write(root, path, content)


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class ApplyReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.upstream = Path(temp.name) / "upstream"
        self.repo = Path(temp.name) / "repo"
        make_plugin(
            self.repo,
            "0.2.9",
            {
                "plugins/metal/skills/kept/SKILL.md": "old kept",
                "plugins/metal/skills/unchanged/SKILL.md": "same",
                "plugins/metal/skills/removed/SKILL.md": "removed upstream",
                "plugins/metal/assets/icon.png": b"\x89PNG old",
            },
        )
        # Files outside the synced paths belong to the copy and must survive.
        write(self.repo, "README.md", "customer readme")
        write(self.repo, ".github/workflows/sync-metal-plugin.yml", "workflow")
        write(self.repo, ".claude-plugin/other.json", "{}")
        write(self.repo, "plugins/other/README.md", "another plugin")

    def make_upstream(self, version: str = "0.2.10") -> None:
        make_plugin(
            self.upstream,
            version,
            {
                "plugins/metal/skills/kept/SKILL.md": "new kept",
                "plugins/metal/skills/unchanged/SKILL.md": "same",
                "plugins/metal/skills/added/SKILL.md": "added upstream",
                "plugins/metal/assets/icon.png": b"\x89PNG new",
                "plugins/metal/.codex-plugin/plugin.json": manifest(version),
            },
        )
        # Upstream files the sync must not bring over.
        write(self.upstream, ".github/workflows/release.yml", "release")
        write(self.upstream, "scripts/check.py", "check")
        write(self.upstream, ".agents/plugins/marketplace.json", "{}")
        write(self.upstream, "README.md", "upstream readme")

    def test_newer_release_replaces_exactly_the_marketplace_and_plugin_folder(self):
        self.make_upstream("0.2.10")
        upstream_write = tree(self.upstream)
        before = tree(self.repo)

        changes = sync.apply_release(self.upstream, self.repo, "metal--v0.2.10")

        after = tree(self.repo)
        synced = {p: c for p, c in upstream_write.items() if p == sync.MARKETPLACE or p.startswith("plugins/metal/")}
        self.assertEqual(
            {p: c for p, c in after.items() if p == sync.MARKETPLACE or p.startswith("plugins/metal/")},
            synced,
        )
        for path in ["README.md", ".github/workflows/sync-metal-plugin.yml", ".claude-plugin/other.json", "plugins/other/README.md"]:
            self.assertEqual(after[path], before[path], path)
        for path in [".github/workflows/release.yml", "scripts/check.py", ".agents/plugins/marketplace.json"]:
            self.assertNotIn(path, after)
        self.assertNotIn("plugins/metal/skills/removed/SKILL.md", after)

        self.assertEqual((changes.old_version, changes.new_version), ("0.2.9", "0.2.10"))
        self.assertEqual(
            sorted(changes.changed),
            [
                "plugins/metal/.claude-plugin/plugin.json",
                "plugins/metal/.codex-plugin/plugin.json",
                "plugins/metal/assets/icon.png",
                "plugins/metal/skills/added/SKILL.md",
                "plugins/metal/skills/kept/SKILL.md",
            ],
        )
        self.assertEqual(changes.changed["plugins/metal/assets/icon.png"], sync.FileEntry("100644", b"\x89PNG new"))
        self.assertEqual(changes.deleted, ["plugins/metal/skills/removed/SKILL.md"])

    def test_executable_and_symlinked_files_keep_their_git_modes(self):
        self.make_upstream("0.2.10")
        script = self.upstream / "plugins/metal/scripts/run.sh"
        write(self.upstream, "plugins/metal/scripts/run.sh", "#!/bin/sh\n")
        script.chmod(0o755)
        os.symlink("run.sh", self.upstream / "plugins/metal/scripts/link.sh")

        changes = sync.apply_release(self.upstream, self.repo, "metal--v0.2.10")

        self.assertEqual(changes.changed["plugins/metal/scripts/run.sh"].mode, "100755")
        self.assertEqual(changes.changed["plugins/metal/scripts/link.sh"], sync.FileEntry("120000", b"run.sh"))
        self.assertTrue((self.repo / "plugins/metal/scripts/link.sh").is_symlink())

    def test_same_release_changes_nothing(self):
        self.make_upstream("0.2.9")
        before = tree(self.repo)
        self.assertIsNone(sync.apply_release(self.upstream, self.repo, "metal--v0.2.9"))
        self.assertEqual(tree(self.repo), before)

    def test_older_release_changes_nothing(self):
        self.make_upstream("0.2.8")
        before = tree(self.repo)
        self.assertIsNone(sync.apply_release(self.upstream, self.repo, "metal--v0.2.8"))
        self.assertEqual(tree(self.repo), before)

    def test_versions_compare_numerically(self):
        # 0.2.10 sorts before 0.2.9 as text.
        self.make_upstream("0.2.10")
        self.assertIsNotNone(sync.apply_release(self.upstream, self.repo, "metal--v0.2.10"))

    def assert_fails_unchanged(self, tag: str, message: str):
        before = tree(self.repo)
        with self.assertRaisesRegex(sync.SyncError, message):
            sync.apply_release(self.upstream, self.repo, tag)
        self.assertEqual(tree(self.repo), before)

    def test_release_without_marketplace_fails_without_changes(self):
        self.make_upstream("0.2.10")
        (self.upstream / sync.MARKETPLACE).unlink()
        self.assert_fails_unchanged("metal--v0.2.10", r"metal--v0\.2\.10 has no \.claude-plugin/marketplace\.json")

    def test_release_without_plugin_folder_fails_without_changes(self):
        self.make_upstream("0.2.10")
        import shutil

        shutil.rmtree(self.upstream / "plugins/metal")
        self.assert_fails_unchanged("metal--v0.2.10", r"metal--v0\.2\.10 has no plugins/metal/")

    def test_release_without_manifest_fails_without_changes(self):
        self.make_upstream("0.2.10")
        (self.upstream / sync.MANIFEST).unlink()
        self.assert_fails_unchanged("metal--v0.2.10", r"plugins/metal/\.claude-plugin/plugin\.json is missing")

    def test_release_whose_manifest_disagrees_with_its_tag_fails_without_changes(self):
        self.make_upstream("0.2.11")
        self.assert_fails_unchanged("metal--v0.2.10", r"metal--v0\.2\.10 holds plugin version 0\.2\.11, not 0\.2\.10")

    def test_marketplace_listing_another_plugin_fails_without_changes(self):
        self.make_upstream("0.2.10")
        write(
            self.upstream,
            sync.MARKETPLACE,
            json.dumps({"plugins": [{"source": "./plugins/metal"}, {"source": "./plugins/extra"}]}),
        )
        self.assert_fails_unchanged("metal--v0.2.10", r"lists \['\./plugins/metal', '\./plugins/extra'\], expected only \./plugins/metal")

    def test_unreadable_marketplace_fails_without_changes(self):
        self.make_upstream("0.2.10")
        write(self.upstream, sync.MARKETPLACE, "not json")
        self.assert_fails_unchanged("metal--v0.2.10", r"has no readable plugin list")


class LatestReleaseTest(unittest.TestCase):
    def test_picks_the_highest_published_metal_release(self):
        releases = [
            {"tag_name": "metal--v0.2.9"},
            {"tag_name": "metal--v0.2.10"},
            {"tag_name": "metal--v0.3.0", "draft": True},
            {"tag_name": "metal--v0.4.0", "prerelease": True},
            {"tag_name": "other--v9.9.9"},
            {"tag_name": "metal--v1.0"},
        ]
        self.assertEqual(sync.latest_release(releases)["tag_name"], "metal--v0.2.10")

    def test_no_metal_release(self):
        self.assertIsNone(sync.latest_release([{"tag_name": "v1.0.0"}]))
        self.assertIsNone(sync.latest_release([]))

    def test_tag_version_rejects_other_tags(self):
        with self.assertRaisesRegex(sync.SyncError, r"'v1\.0\.0' is not a metal--vX\.Y\.Z tag"):
            sync.tag_version("v1.0.0")

    def test_read_version_rejects_a_bad_version(self):
        with tempfile.TemporaryDirectory() as temp:
            write(Path(temp), sync.MANIFEST, manifest("1.0"))
            with self.assertRaisesRegex(sync.SyncError, r"'1\.0' is not a version of the form X\.Y\.Z"):
                sync.read_version(Path(temp))
            write(Path(temp), sync.MANIFEST, "{}")
            with self.assertRaisesRegex(sync.SyncError, r"has no readable version"):
                sync.read_version(Path(temp))


class FakeGitHub:
    """Answers the calls publish() makes and records them."""

    def __init__(self, open_prs=None, branch_tree=None, merge_error=None, mergeable_after=0, repo_info=None):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.open_prs = open_prs or []
        self.branch_tree = branch_tree  # tree of the existing sync branch, or None if it doesn't exist
        self.merge_error = merge_error
        self.mergeable_after = mergeable_after
        self.repo_info = repo_info or {"allow_squash_merge": True}
        self.pr_polls = 0

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET" and path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "base-sha"}}
        if method == "GET" and "/git/ref/heads/metal-plugin-sync/" in path:
            if self.branch_tree is None:
                raise sync.GitHubError(404, "Not Found")
            return {"object": {"sha": "branch-sha"}}
        if method == "GET" and path.endswith("/git/commits/base-sha"):
            return {"tree": {"sha": "base-tree"}}
        if method == "GET" and path.endswith("/git/commits/branch-sha"):
            return {"tree": {"sha": self.branch_tree}}
        if method == "POST" and path.endswith("/git/blobs"):
            return {"sha": f"blob-{len(self.calls)}"}
        if method == "POST" and path.endswith("/git/trees"):
            return {"sha": "new-tree"}
        if method == "POST" and path.endswith("/git/commits"):
            return {"sha": "new-commit"}
        if path.endswith("/git/refs") or "/git/refs/heads/" in path:
            return {}
        if method == "GET" and "/pulls?" in path:
            return self.open_prs
        if method == "POST" and path.endswith("/pulls"):
            return pr(7, body["head"])
        if method == "GET" and path.endswith("/pulls/7"):
            self.pr_polls += 1
            details = pr(7, "metal-plugin-sync/v0.2.10")
            details["mergeable"] = True if self.pr_polls > self.mergeable_after else None
            return details
        if method == "GET" and path == "/repos/acme/plugins":
            return self.repo_info
        if method == "PUT" and path.endswith("/merge"):
            if self.merge_error:
                raise self.merge_error
            return {"merged": True}
        if path.endswith("/comments") or (method == "PATCH" and "/pulls/" in path):
            return {}
        raise AssertionError(f"unexpected call {method} {path}")

    def find(self, method, suffix):
        return [c for c in self.calls if c[0] == method and c[1].endswith(suffix)]


def pr(number: int, ref: str) -> dict:
    return {
        "number": number,
        "html_url": f"https://github.com/acme/plugins/pull/{number}",
        "head": {"ref": ref, "sha": f"head-{number}", "repo": {"full_name": "acme/plugins"}},
    }


def changes() -> sync.Changes:
    return sync.Changes(
        old_version="0.2.9",
        new_version="0.2.10",
        changed={"plugins/metal/a.md": sync.FileEntry("100644", b"a"), "plugins/metal/run.sh": sync.FileEntry("100755", b"#!")},
        deleted=["plugins/metal/gone.md"],
    )


def publish(gh: FakeGitHub, auto_merge: bool = True) -> str:
    return sync.publish(gh, "acme/plugins", "main", changes(), "https://example.test/release", auto_merge, sleep=lambda _: None)


class PublishTest(unittest.TestCase):
    def test_opens_and_merges_a_signed_commit_on_a_new_branch(self):
        gh = FakeGitHub()
        self.assertEqual(publish(gh), "https://github.com/acme/plugins/pull/7")

        tree_body = gh.find("POST", "/git/trees")[0][2]
        self.assertEqual(tree_body["base_tree"], "base-tree")
        self.assertEqual(
            [(e["path"], e["mode"], e["sha"] is None) for e in tree_body["tree"]],
            [("plugins/metal/a.md", "100644", False), ("plugins/metal/run.sh", "100755", False), ("plugins/metal/gone.md", "100644", True)],
        )
        commit_body = gh.find("POST", "/git/commits")[0][2]
        # No author or committer, so GitHub signs the commit.
        self.assertEqual(set(commit_body), {"message", "tree", "parents"})
        self.assertEqual(commit_body["message"], "chore: update the Metal plugin to v0.2.10")
        self.assertEqual(gh.find("POST", "/git/refs")[0][2], {"ref": "refs/heads/metal-plugin-sync/v0.2.10", "sha": "new-commit"})
        pr_body = gh.find("POST", "/pulls")[0][2]
        self.assertEqual((pr_body["head"], pr_body["base"]), ("metal-plugin-sync/v0.2.10", "main"))
        self.assertIn("from v0.2.9 to v0.2.10, copied from https://example.test/release", pr_body["body"])
        self.assertEqual(gh.find("PUT", "/pulls/7/merge")[0][2], {"merge_method": "squash", "sha": "head-7"})
        self.assertEqual(len(gh.find("DELETE", "/git/refs/heads/metal-plugin-sync/v0.2.10")), 1)

    def test_without_auto_merge_opens_the_pull_request_only(self):
        gh = FakeGitHub()
        publish(gh, auto_merge=False)
        self.assertEqual(len(gh.find("POST", "/pulls")), 1)
        self.assertEqual(gh.find("PUT", "/merge"), [])
        self.assertEqual(gh.find("DELETE", "/git/refs/heads/metal-plugin-sync/v0.2.10"), [])

    def test_reuses_an_open_pull_request_whose_branch_already_holds_the_tree(self):
        gh = FakeGitHub(open_prs=[pr(7, "metal-plugin-sync/v0.2.10")], branch_tree="new-tree")
        publish(gh, auto_merge=False)
        self.assertEqual(gh.find("POST", "/git/commits"), [])
        self.assertEqual(gh.find("PATCH", "/git/refs/heads/metal-plugin-sync/v0.2.10"), [])
        self.assertEqual(gh.find("POST", "/pulls"), [])

    def test_force_updates_a_branch_whose_tree_is_out_of_date(self):
        gh = FakeGitHub(open_prs=[pr(7, "metal-plugin-sync/v0.2.10")], branch_tree="stale-tree")
        publish(gh)
        self.assertEqual(
            gh.find("PATCH", "/git/refs/heads/metal-plugin-sync/v0.2.10")[0][2], {"sha": "new-commit", "force": True}
        )
        self.assertEqual(gh.find("POST", "/pulls"), [])
        self.assertEqual(len(gh.find("PUT", "/pulls/7/merge")), 1)

    def test_closes_older_sync_pull_requests(self):
        older = pr(5, "metal-plugin-sync/v0.2.9")
        unrelated = pr(6, "feature/readme")
        gh = FakeGitHub(open_prs=[older, unrelated])
        publish(gh)
        self.assertEqual(gh.find("POST", "/issues/5/comments")[0][2], {"body": "Superseded by https://github.com/acme/plugins/pull/7."})
        self.assertEqual(gh.find("PATCH", "/pulls/5")[0][2], {"state": "closed"})
        self.assertEqual(len(gh.find("DELETE", "/git/refs/heads/metal-plugin-sync/v0.2.9")), 1)
        self.assertEqual(gh.find("PATCH", "/pulls/6"), [])

    def test_waits_for_mergeability_before_merging(self):
        gh = FakeGitHub(mergeable_after=2)
        publish(gh)
        self.assertEqual(gh.pr_polls, 3)
        self.assertEqual(len(gh.find("PUT", "/pulls/7/merge")), 1)

    def test_blocked_merge_leaves_the_pull_request_open_and_fails(self):
        gh = FakeGitHub(merge_error=sync.GitHubError(405, "At least 1 approving review is required"))
        with self.assertRaisesRegex(
            sync.SyncError,
            r"Could not merge https://github.com/acme/plugins/pull/7 \(GitHub API returned 405: At least 1 approving review is required\)\. "
            r"It stays open: check the branch rules on main, or merge it by hand\.",
        ):
            publish(gh)
        self.assertEqual(gh.find("PATCH", "/pulls/7"), [])
        self.assertEqual(gh.find("DELETE", "/git/refs/heads/metal-plugin-sync/v0.2.10"), [])

    def test_merge_method_follows_the_repository_settings(self):
        cases = [
            ({"allow_squash_merge": True, "allow_merge_commit": True}, "squash"),
            ({"allow_squash_merge": False, "allow_merge_commit": True}, "merge"),
            ({"allow_squash_merge": False, "allow_merge_commit": False}, "rebase"),
        ]
        for info, method in cases:
            with self.subTest(info=info):
                gh = FakeGitHub(repo_info=info)
                publish(gh)
                self.assertEqual(gh.find("PUT", "/pulls/7/merge")[0][2]["merge_method"], method)


class FakeUpstream:
    def __init__(self, releases):
        self.releases = releases

    def request(self, method, path, body=None):
        assert (method, path) == ("GET", "/repos/getmetal/metal-plugins/releases?per_page=100"), path
        return self.releases


class RunTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        make_plugin(self.repo, "0.2.9", {"plugins/metal/skills/a/SKILL.md": "a"})
        self.set_env({"GITHUB_REPOSITORY": "acme/plugins", "BASE_BRANCH": "main", "AUTO_MERGE": None})
        self.cloned = []

    def set_env(self, values):
        for key, value in values.items():
            saved = os.environ.get(key)
            self.addCleanup(lambda k=key, v=saved: os.environ.__setitem__(k, v) if v is not None else os.environ.pop(k, None))
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def clone(self, tag, dest):
        self.cloned.append(tag)
        make_plugin(dest, sync.tag_version(tag), {"plugins/metal/skills/a/SKILL.md": "a2"})

    def run_sync(self, releases, gh):
        sync.run(self.repo, FakeUpstream(releases), gh, clone=self.clone)

    def release(self, version):
        return {"tag_name": f"metal--v{version}", "html_url": f"https://example.test/{version}"}

    def test_no_release_fails(self):
        with self.assertRaisesRegex(sync.SyncError, r"getmetal/metal-plugins has no published metal--vX\.Y\.Z release"):
            self.run_sync([], FakeGitHub())

    def test_up_to_date_does_not_clone_or_publish(self):
        gh = FakeGitHub()
        self.run_sync([self.release("0.2.9"), self.release("0.2.8")], gh)
        self.assertEqual(self.cloned, [])
        self.assertEqual(gh.calls, [])

    def test_newer_release_is_published_and_merged(self):
        gh = FakeGitHub()
        self.run_sync([self.release("0.2.10")], gh)
        self.assertEqual(self.cloned, ["metal--v0.2.10"])
        self.assertEqual(sync.read_version(self.repo), "0.2.10")
        self.assertIn("copied from https://example.test/0.2.10", gh.find("POST", "/pulls")[0][2]["body"])
        self.assertEqual(len(gh.find("PUT", "/pulls/7/merge")), 1)

    def test_auto_merge_false_only_opens_the_pull_request(self):
        # The workflow sets AUTO_MERGE=false in getmetal, whose ruleset requires a human approval.
        self.set_env({"AUTO_MERGE": "false"})
        gh = FakeGitHub()
        self.run_sync([self.release("0.2.10")], gh)
        self.assertEqual(len(gh.find("POST", "/pulls")), 1)
        self.assertEqual(gh.find("PUT", "/merge"), [])


class MainTest(unittest.TestCase):
    def test_reports_errors_as_a_failed_run(self):
        saved = {k: os.environ.pop(k, None) for k in ["GITHUB_REPOSITORY", "BASE_BRANCH", "GITHUB_TOKEN"]}
        self.addCleanup(lambda: os.environ.update({k: v for k, v in saved.items() if v is not None}))
        self.assertEqual(sync.main(), 1)


if __name__ == "__main__":
    unittest.main()
