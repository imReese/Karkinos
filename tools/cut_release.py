#!/usr/bin/env python3
"""Safely verify release readiness and publish an immutable release tag.

This tool guarantees that a release tag is never created or pushed unless:
1. Local git working tree is clean;
2. Codebase versions in server, web, and the npm lockfile match the target tag exactly;
3. The target commit has already been promoted to and merged into origin/main;
4. The Release Candidate workflow has completed successfully on main with
   attested candidate artifacts (Docker image + macOS native bundles);
5. The tag does not already exist on remote.

This fail-closed design prevents deadlocks caused by GitHub's immutable tag ruleset.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import download_candidate

_SEMVER_TAG = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_DEFAULT_REPO = "imReese/Karkinos"


class CutReleaseError(RuntimeError):
    """Raised when release pre-conditions are not met or release fails."""


def validate_version(tag: str) -> str:
    """Validate that tag is a strict SemVer tag (e.g. 'v0.4.0') and return version."""
    match = _SEMVER_TAG.match(tag)
    if not match:
        raise CutReleaseError(
            f"invalid_tag_format: tag '{tag}' must match format vMAJOR.MINOR.PATCH (e.g. v0.4.0)"
        )
    return tag[1:]


def check_working_tree_clean(repo_root: Path) -> None:
    """Ensure git working directory has no uncommitted changes or untracked files."""
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CutReleaseError("failed_to_check_git_status") from exc

    if proc.stdout.strip():
        raise CutReleaseError(
            "working_tree_dirty: uncommitted changes detected. "
            "Please commit, stash, or clean working tree before cutting a release."
        )


def _read_commit_metadata(repo_root: Path, commit_sha: str, relative: str) -> str:
    try:
        result = subprocess.run(
            ["git", "show", f"{commit_sha}:{relative}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
    except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
        raise CutReleaseError(f"release_metadata_unreadable: {relative}") from exc
    return result.stdout


def check_codebase_versions(
    repo_root: Path, expected_version: str, *, commit_sha: str
) -> None:
    """Verify package metadata in the exact target commit without executing it."""
    server_content = _read_commit_metadata(repo_root, commit_sha, "server/__init__.py")
    server_match = re.search(
        r'^__version__\s*=\s*"([^"]+)"\s*$', server_content, re.MULTILINE
    )
    if not server_match or server_match.group(1) != expected_version:
        found = server_match.group(1) if server_match else "missing"
        raise CutReleaseError(
            f"version_mismatch: server/__init__.py has version '{found}', expected '{expected_version}'"
        )

    for relative in ("web/package.json", "web/package-lock.json"):
        content = _read_commit_metadata(repo_root, commit_sha, relative)
        try:
            package = json.loads(content)
        except json.JSONDecodeError as exc:
            raise CutReleaseError(f"invalid_package_json: {relative}") from exc
        if not isinstance(package, dict):
            raise CutReleaseError(f"invalid_package_json: {relative}")
        version = package.get("version")
        if version != expected_version:
            raise CutReleaseError(
                f"version_mismatch: {relative} has version '{version}', expected '{expected_version}'"
            )


def resolve_commit_sha(repo_root: Path, ref: str = "HEAD") -> str:
    """Resolve a git ref to its full 40-character commit SHA."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        sha = proc.stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CutReleaseError(
            f"failed_to_resolve_ref: unable to resolve '{ref}'"
        ) from exc

    if not _FULL_SHA.match(sha):
        raise CutReleaseError(f"invalid_commit_sha: '{sha}' is not a valid 40-char SHA")
    return sha


def verify_origin_main_ancestry(
    repo_root: Path, commit_sha: str, *, fetch: bool = True
) -> None:
    """Verify that commit_sha is an ancestor of origin/main."""
    if fetch:
        try:
            subprocess.run(
                ["git", "fetch", "--no-tags", "origin", "main"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise CutReleaseError("failed_to_fetch_origin_main") from exc

    try:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit_sha, "origin/main"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise CutReleaseError("failed_to_check_merge_base") from exc

    if proc.returncode != 0:
        raise CutReleaseError(
            f"commit_not_in_origin_main: Commit {commit_sha[:8]} is not an ancestor of origin/main.\n"
            "The release pipeline requires the commit to be promoted to 'main' first.\n"
            "Ensure dev CI is green and 'promote-dev' workflow has completed."
        )


def get_github_token() -> str | None:
    """Obtain GitHub token from environment or gh CLI."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token.strip()
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _dispatch_candidate(base: str, commit_sha: str, token: str) -> int:
    if not token:
        raise CutReleaseError(
            "candidate_token_missing: authenticate with gh or set GH_TOKEN"
        )
    # Dispatch uses a branch ref. The workflow also checks github.sha against
    # the input in case main advances between this read and the dispatch.
    ref = download_candidate._request(f"{base}/git/ref/heads/main", token)
    target = ref.get("object") if isinstance(ref, dict) else None
    if not isinstance(target, dict) or target.get("sha") != commit_sha:
        raise CutReleaseError(
            "candidate_requires_current_main: cannot build a different SHA"
        )
    request = urllib.request.Request(
        f"{base}/actions/workflows/candidate.yml/dispatches",
        data=json.dumps({"ref": "main", "inputs": {"commit_sha": commit_sha}}).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2026-03-10",
        },
    )
    with download_candidate._open(request, timeout=30) as response:
        result = json.load(response)
    run_id = result.get("workflow_run_id") if isinstance(result, dict) else None
    if type(run_id) is not int or run_id <= 0:
        raise CutReleaseError(
            "candidate_dispatch_unconfirmed: check Actions before retrying"
        )
    return run_id


def _wait_for_candidate(base: str, commit_sha: str, token: str, run_id: int) -> None:
    print(
        f"Waiting for Release Candidate run {run_id} at {commit_sha}", file=sys.stderr
    )
    deadline = time.monotonic() + 90 * 60
    while time.monotonic() < deadline:
        run = download_candidate._request(f"{base}/actions/runs/{run_id}", token)
        if (
            not isinstance(run, dict)
            or run.get("id") != run_id
            or run.get("head_branch") != "main"
            or run.get("head_sha") != commit_sha
        ):
            raise CutReleaseError("candidate_workflow_identity_mismatch")
        if run.get("status") == "completed":
            if run.get("conclusion") != "success":
                raise CutReleaseError(f"candidate_workflow_failed: run {run_id}")
            return
        time.sleep(20)
    raise CutReleaseError(f"candidate_workflow_timeout: run {run_id}")


def query_candidate_workflow(
    repository: str,
    commit_sha: str,
    token: str | None = None,
    api_url: str = "https://api.github.com",
    *,
    prepare: bool = False,
) -> dict[str, Any]:
    """Reuse the publisher's exact bundle, or prepare it once before tagging."""
    token = token or ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise CutReleaseError("candidate_repository_invalid")
    base = f"{api_url}/repos/{repository}"
    waiting_for = None
    try:
        while True:
            runs = download_candidate._workflow_run_pages(
                api_url=api_url,
                repository=repository,
                commit_sha=commit_sha,
                token=token,
            )
            selected = download_candidate.select_workflow_run(
                runs, repository=repository, commit_sha=commit_sha
            )
            if waiting_for is not None and (
                not selected or selected["id"] != waiting_for
            ):
                raise CutReleaseError("candidate_workflow_identity_mismatch")
            reason = "candidate_workflow_not_found"
            if selected:
                run_id = selected["id"]
                assert isinstance(run_id, int)
                try:
                    artifact = download_candidate.candidate_artifact(
                        api_url=api_url,
                        repository=repository,
                        commit_sha=commit_sha,
                        token=token,
                        run_id=run_id,
                    )
                except download_candidate.CandidateUnavailable:
                    reason = "candidate_artifacts_missing"
                else:
                    return {
                        "run_id": run_id,
                        "run_url": selected.get("html_url"),
                        "artifacts": [artifact["name"]],
                    }
            elif runs:
                reason = "candidate_workflow_failed"

            pending = next(
                (
                    r["id"]
                    for r in runs
                    if isinstance(r, dict) and r.get("status") != "completed"
                ),
                None,
            )
            if pending:
                reason = "candidate_workflow_in_progress"
            if not prepare or waiting_for is not None:
                raise CutReleaseError(f"{reason}: no usable candidate for {commit_sha}")
            waiting_for = pending or _dispatch_candidate(base, commit_sha, token)
            _wait_for_candidate(base, commit_sha, token, waiting_for)
    except (ValueError, OSError) as exc:
        raise CutReleaseError(f"candidate_check_failed: {exc}") from exc


def check_remote_tag(repo_root: Path, tag: str) -> None:
    """Ensure tag does not already exist on remote."""
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CutReleaseError(f"failed_to_check_remote_tag: {tag}") from exc

    if proc.stdout.strip():
        raise CutReleaseError(
            f"remote_tag_exists: Tag '{tag}' already exists on origin.\n"
            "Repository rules prohibit deleting or updating existing release tags."
        )


def cut_release(
    repo_root: Path,
    tag: str,
    commit_ref: str = "HEAD",
    repository: str = _DEFAULT_REPO,
    *,
    dry_run: bool = False,
    fetch: bool = True,
) -> dict[str, Any]:
    """Execute full pre-flight verification and safely create and push release tag."""
    version = validate_version(tag)
    check_working_tree_clean(repo_root)
    commit_sha = resolve_commit_sha(repo_root, commit_ref)
    check_codebase_versions(repo_root, version, commit_sha=commit_sha)
    verify_origin_main_ancestry(repo_root, commit_sha, fetch=fetch)

    check_remote_tag(repo_root, tag)
    candidate_info = query_candidate_workflow(
        repository, commit_sha, token=get_github_token(), prepare=not dry_run
    )

    result = {
        "tag": tag,
        "version": version,
        "commit_sha": commit_sha,
        "candidate_run_id": candidate_info["run_id"],
        "candidate_run_url": candidate_info["run_url"],
        "dry_run": dry_run,
    }

    if dry_run:
        return result

    # The build may have queued for a long time. Recheck mutable inputs.
    check_working_tree_clean(repo_root)
    verify_origin_main_ancestry(repo_root, commit_sha, fetch=fetch)
    check_remote_tag(repo_root, tag)

    # Create annotated tag locally
    try:
        subprocess.run(
            ["git", "tag", "-a", tag, commit_sha, "-m", f"Release version {version}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CutReleaseError(f"failed_to_create_tag: {exc}") from exc

    # Push tag to origin
    try:
        subprocess.run(
            ["git", "push", "origin", tag],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CutReleaseError(f"failed_to_push_tag: {exc}") from exc

    result["pushed"] = True
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify release readiness and publish an immutable release tag safely."
    )
    parser.add_argument(
        "tag",
        nargs="?",
        help="SemVer release tag to publish (e.g. v0.4.0). If omitted, reads from server/__init__.py.",
    )
    parser.add_argument(
        "--commit",
        default="HEAD",
        help="Commit reference to tag (default: HEAD).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory.",
    )
    parser.add_argument(
        "--repository",
        default=os.environ.get("GITHUB_REPOSITORY", _DEFAULT_REPO),
        help="GitHub repository in 'owner/repo' format.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check readiness without dispatching a build or creating or pushing a tag.",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip 'git fetch origin main' during ancestry verification.",
    )

    args = parser.parse_args(argv)

    tag = args.tag
    if not tag:
        # Default tag from server/__init__.py
        init_file = args.repo_root / "server" / "__init__.py"
        if init_file.is_file():
            m = re.search(
                r'__version__\s*=\s*"([^"]+)"', init_file.read_text(encoding="utf-8")
            )
            if m:
                tag = f"v{m.group(1)}"
    if not tag:
        print(
            "Error: Tag not provided and could not be inferred from server/__init__.py",
            file=sys.stderr,
        )
        return 1

    try:
        result = cut_release(
            repo_root=args.repo_root,
            tag=tag,
            commit_ref=args.commit,
            repository=args.repository,
            dry_run=args.dry_run,
            fetch=not args.no_fetch,
        )
    except CutReleaseError as exc:
        print(f"Pre-flight failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    if not args.dry_run:
        print(
            f"\nSuccessfully verified and published release tag {tag} -> commit {result['commit_sha'][:8]}"
        )
        print(f"Candidate provenance: {result['candidate_run_url']}")
        print(
            f"Follow Release workflow: https://github.com/{args.repository}/actions/workflows/release.yml"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
