from __future__ import annotations

import json
import subprocess
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tools import cut_release


def _commit_version(
    root: Path,
    version: str,
    *,
    web_version: str | None = None,
    lock_version: str | None = None,
) -> str:
    (root / "server").mkdir(exist_ok=True)
    (root / "server/__init__.py").write_text(
        f'__version__ = "{version}"\nraise AssertionError("source must not execute")\n'
    )
    (root / "web").mkdir(exist_ok=True)
    (root / "web/package.json").write_text(
        json.dumps({"version": web_version or version})
    )
    (root / "web/package-lock.json").write_text(
        json.dumps({"version": lock_version or version})
    )
    subprocess.run(["git", "add", "server", "web"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Synthetic Release",
            "-c",
            "user.email=release@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-qm",
            f"Version {version}",
        ],
        cwd=root,
        check=True,
    )
    return cut_release.resolve_commit_sha(root)


@pytest.fixture
def release_history(tmp_path):
    subprocess.run(
        ["git", "init", "-q", "--initial-branch=main"], cwd=tmp_path, check=True
    )
    old = _commit_version(tmp_path, "0.4.0")
    current = _commit_version(tmp_path, "0.4.1")
    return tmp_path, old, current


@pytest.fixture
def published_candidate(monkeypatch):
    """Keep local Git reads real, but never contact or mutate any remote/tag."""
    run = subprocess.run
    writes = []

    def run_without_publication(command, **kwargs):
        if command[:2] in (["git", "tag"], ["git", "push"]):
            writes.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return run(command, **kwargs)

    monkeypatch.setattr(cut_release.subprocess, "run", run_without_publication)
    monkeypatch.setattr(cut_release, "get_github_token", lambda: None)
    monkeypatch.setattr(
        cut_release, "verify_origin_main_ancestry", lambda *a, **k: None
    )
    monkeypatch.setattr(cut_release, "check_remote_tag", lambda *a, **k: None)
    monkeypatch.setattr(
        cut_release,
        "query_candidate_workflow",
        MagicMock(
            return_value={"run_id": 123, "run_url": "https://example.invalid/candidate"}
        ),
    )
    return writes


@pytest.mark.parametrize(("tag", "success"), [("v0.4.1", False), ("v0.4.0", True)])
def test_explicit_commit_checks_target_version_before_publication(
    release_history, published_candidate, capsys, tag, success
):
    root, old, current = release_history
    assert old != current

    status = cut_release.main(
        [tag, "--commit", old, "--repo-root", str(root), "--no-fetch"]
    )

    assert status == (0 if success else 1)
    if success:
        assert cut_release.query_candidate_workflow.call_args.kwargs["prepare"] is True
        assert published_candidate == [
            ["git", "tag", "-a", tag, old, "-m", f"Release version {tag[1:]}"],
            ["git", "push", "origin", tag],
        ]
    else:
        assert "version_mismatch: server/__init__.py" in capsys.readouterr().err
        assert published_candidate == []


def test_target_lock_version_must_match_before_publication(
    release_history, published_candidate, capsys
):
    root, _, _ = release_history
    target = _commit_version(root, "0.4.1", lock_version="0.4.0")

    status = cut_release.main(
        ["v0.4.1", "--commit", target, "--repo-root", str(root), "--no-fetch"]
    )

    assert status == 1
    assert "version_mismatch: web/package-lock.json" in capsys.readouterr().err
    assert published_candidate == []


def test_default_head_dry_run_keeps_publication_disabled(
    release_history, published_candidate, capsys
):
    root, _, current = release_history

    status = cut_release.main(
        ["v0.4.1", "--repo-root", str(root), "--no-fetch", "--dry-run"]
    )

    assert status == 0
    result = json.loads(capsys.readouterr().out)
    assert result["commit_sha"] == current
    assert result["dry_run"] is True
    assert cut_release.query_candidate_workflow.call_args.kwargs["prepare"] is False
    assert published_candidate == []


def test_validate_version_accepts_valid_semver():
    assert cut_release.validate_version("v0.4.0") == "0.4.0"
    assert cut_release.validate_version("v1.0.0") == "1.0.0"
    assert cut_release.validate_version("v12.34.56") == "12.34.56"


@pytest.mark.parametrize(
    "invalid_tag",
    [
        "0.4.0",
        "v0.4",
        "v0.4.0.0",
        "v0.4.0-rc1",
        "v01.2.3",
        "v1.02.3",
        "v1.2.03",
        "release-0.4.0",
        "",
    ],
)
def test_validate_version_rejects_invalid_semver(invalid_tag):
    with pytest.raises(cut_release.CutReleaseError, match="invalid_tag_format"):
        cut_release.validate_version(invalid_tag)


def test_check_working_tree_clean_passes_when_status_empty():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        cut_release.check_working_tree_clean(Path("/tmp"))
        mock_run.assert_called_once_with(
            ["git", "status", "--porcelain"],
            cwd=Path("/tmp"),
            capture_output=True,
            text=True,
            check=True,
        )


def test_check_working_tree_clean_fails_when_dirty():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(
            stdout=" M server/__init__.py\n", returncode=0
        )
        with pytest.raises(cut_release.CutReleaseError, match="working_tree_dirty"):
            cut_release.check_working_tree_clean(Path("/tmp"))


def test_check_codebase_versions_passes_when_in_sync(release_history):
    root, old, _ = release_history
    cut_release.check_codebase_versions(root, "0.4.0", commit_sha=old)


def test_check_codebase_versions_fails_on_server_mismatch(release_history):
    root, old, _ = release_history
    with pytest.raises(
        cut_release.CutReleaseError, match="version_mismatch: server/__init__.py"
    ):
        cut_release.check_codebase_versions(root, "0.4.1", commit_sha=old)


def test_check_codebase_versions_fails_on_web_mismatch(release_history):
    root, _, _ = release_history
    target = _commit_version(root, "0.4.0", web_version="0.3.9")
    with pytest.raises(
        cut_release.CutReleaseError, match="version_mismatch: web/package.json"
    ):
        cut_release.check_codebase_versions(root, "0.4.0", commit_sha=target)


def test_verify_origin_main_ancestry_passes_when_ancestor():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        cut_release.verify_origin_main_ancestry(Path("/tmp"), "a" * 40, fetch=False)
        mock_run.assert_called_once_with(
            ["git", "merge-base", "--is-ancestor", "a" * 40, "origin/main"],
            cwd=Path("/tmp"),
            capture_output=True,
            text=True,
        )


def test_verify_origin_main_ancestry_fails_when_not_ancestor():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=1)
        with pytest.raises(
            cut_release.CutReleaseError, match="commit_not_in_origin_main"
        ):
            cut_release.verify_origin_main_ancestry(Path("/tmp"), "a" * 40, fetch=False)


def _candidate(run_id=12345, **extra):
    return {
        "id": run_id,
        "name": "Release Candidate",
        "path": ".github/workflows/candidate.yml",
        "event": "workflow_dispatch",
        "head_sha": "a" * 40,
        "head_branch": "main",
        "head_repository": {"full_name": "test/repo"},
        "repository": {"full_name": "test/repo"},
        "status": "completed",
        "conclusion": "success",
        "updated_at": "2026-09-01T01:00:00Z",
        "html_url": f"https://github.com/test/repo/actions/runs/{run_id}",
        **extra,
    }


def _runs(*runs):
    return {"workflow_runs": list(runs), "total_count": len(runs)}


def _bundle(**extra):
    return {
        "total_count": 1,
        "artifacts": [
            {
                "id": 456,
                "name": "karkinos-candidate-" + "a" * 40,
                "expired": False,
                "size_in_bytes": 101,
                "digest": "sha256:" + "b" * 64,
                "workflow_run": {
                    "id": 12345,
                    "head_sha": "a" * 40,
                    "head_branch": "main",
                },
                **extra,
            }
        ],
    }


def _query(*, prepare=False):
    return cut_release.query_candidate_workflow(
        "test/repo", "a" * 40, token="fixture", prepare=prepare
    )


@pytest.mark.parametrize(
    ("responses", "reason"),
    [
        ([_runs()], "candidate_workflow_not_found"),
        (
            [_runs(_candidate(status="in_progress", conclusion=None))],
            "candidate_workflow_in_progress",
        ),
        ([_runs(_candidate(conclusion="failure"))], "candidate_workflow_failed"),
        (
            [_runs(_candidate()), {"total_count": 0, "artifacts": []}],
            "candidate_artifacts_missing",
        ),
        ([_runs(_candidate()), _bundle(expired=True)], "candidate_artifacts_missing"),
    ],
)
def test_read_only_check_never_builds_or_waits(responses, reason):
    with (
        patch.object(cut_release.download_candidate, "_request", side_effect=responses),
        patch.object(cut_release, "_dispatch_candidate") as dispatch,
        patch.object(cut_release, "_wait_for_candidate") as wait,
    ):
        with pytest.raises(cut_release.CutReleaseError, match=reason):
            _query()
        dispatch.assert_not_called()
        wait.assert_not_called()


def test_reuse_matches_publisher_even_with_newer_skipped_run():
    runs = _runs(
        _candidate(12346, conclusion="skipped"), _candidate(event="workflow_run")
    )
    with (
        patch.object(
            cut_release.download_candidate, "_request", side_effect=[runs, _bundle()]
        ),
        patch.object(cut_release, "_dispatch_candidate") as dispatch,
    ):
        info = _query(prepare=True)
        assert info["run_id"] == 12345
        assert info["run_url"] == "https://github.com/test/repo/actions/runs/12345"
        dispatch.assert_not_called()


@pytest.mark.parametrize(
    "initial",
    [
        [_runs()],
        [
            _runs(_candidate(42)),
            _bundle(
                expired=True,
                workflow_run={"id": 42, "head_sha": "a" * 40, "head_branch": "main"},
            ),
        ],
    ],
)
def test_missing_bundle_builds_once_and_validates_completed_run(initial):
    responses = [
        *initial,
        {"object": {"sha": "a" * 40}},
        _candidate(status="queued", conclusion=None),
        _candidate(),
        _runs(_candidate()),
        _bundle(),
    ]
    with (
        patch.object(
            cut_release.download_candidate, "_request", side_effect=responses
        ) as read,
        patch.object(
            cut_release.download_candidate,
            "_open",
            return_value=BytesIO(b'{"workflow_run_id":12345}'),
        ) as dispatch,
        patch.object(cut_release.time, "sleep") as sleep,
    ):
        assert _query(prepare=True)["run_id"] == 12345
        dispatch.assert_called_once()
        request = dispatch.call_args.args[0]
        assert request.get_method() == "POST"
        assert request.full_url.endswith(
            "/test/repo/actions/workflows/candidate.yml/dispatches"
        )
        assert json.loads(request.data) == {
            "ref": "main",
            "inputs": {"commit_sha": "a" * 40},
        }
        assert read.call_args_list[-3].args[0].endswith("/actions/runs/12345")
        sleep.assert_called_once()


@pytest.mark.parametrize(
    ("responses", "reason"),
    [
        ([_runs(), {"object": {"sha": "b" * 40}}], "candidate_requires_current_main"),
        (
            [_runs(_candidate(status="queued")), _candidate(conclusion="failure")],
            "candidate_workflow_failed",
        ),
        (
            [_runs(_candidate(status="queued")), _candidate(head_sha="b" * 40)],
            "candidate_workflow_identity_mismatch",
        ),
        (
            [
                _runs(_candidate(status="queued")),
                _candidate(),
                _runs(_candidate(12346)),
            ],
            "candidate_workflow_identity_mismatch",
        ),
        (
            [_runs(_candidate()), _bundle(digest="bad")],
            "candidate_artifact_expired_or_invalid",
        ),
    ],
)
def test_conflicts_and_failed_builds_do_not_start_another_build(responses, reason):
    with (
        patch.object(cut_release.download_candidate, "_request", side_effect=responses),
        patch.object(cut_release.download_candidate, "_open") as dispatch,
    ):
        with pytest.raises(cut_release.CutReleaseError, match=reason):
            _query(prepare=True)
        dispatch.assert_not_called()


def test_existing_candidate_wait_is_bounded():
    with (
        patch.object(
            cut_release.download_candidate,
            "_request",
            return_value=_runs(_candidate(status="queued")),
        ),
        patch.object(cut_release.time, "monotonic", side_effect=[0, 10000]),
        patch.object(cut_release, "_dispatch_candidate") as dispatch,
    ):
        with pytest.raises(
            cut_release.CutReleaseError, match="candidate_workflow_timeout"
        ):
            _query(prepare=True)
        dispatch.assert_not_called()


def test_tag_created_while_waiting_blocks_publication(
    release_history, published_candidate
):
    root, _, _ = release_history
    with patch.object(
        cut_release,
        "check_remote_tag",
        side_effect=[None, cut_release.CutReleaseError("remote_tag_exists")],
    ):
        with pytest.raises(cut_release.CutReleaseError, match="remote_tag_exists"):
            cut_release.cut_release(root, "v0.4.1")
    assert published_candidate == []


def test_check_remote_tag_fails_if_tag_exists():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(
            stdout="abc1234567890\trefs/tags/v0.4.0\n", returncode=0
        )
        with pytest.raises(cut_release.CutReleaseError, match="remote_tag_exists"):
            cut_release.check_remote_tag(Path("/tmp"), "v0.4.0")


def test_check_remote_tag_passes_if_tag_absent():
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        cut_release.check_remote_tag(Path("/tmp"), "v0.4.0")
