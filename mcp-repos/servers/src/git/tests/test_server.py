import pytest
from pathlib import Path
import git
from mcp_server_git.server import (
    ensure_repo_path_allowed,
    git_checkout,
    git_create_branch,
    git_diff,
    git_show,
)
import shutil

@pytest.fixture
def test_repository(tmp_path: Path):
    repo_path = tmp_path / "temp_test_repo"
    test_repo = git.Repo.init(repo_path)

    Path(repo_path / "test.txt").write_text("test")
    test_repo.index.add(["test.txt"])
    test_repo.index.commit("initial commit")

    yield test_repo

    shutil.rmtree(repo_path)

def test_git_checkout_existing_branch(test_repository):
    test_repository.git.branch("test-branch")
    result = git_checkout(test_repository, "test-branch")

    assert "Switched to branch 'test-branch'" in result
    assert test_repository.active_branch.name == "test-branch"

def test_git_checkout_nonexistent_branch(test_repository):

    with pytest.raises(git.GitCommandError):
        git_checkout(test_repository, "nonexistent-branch")

def test_ensure_repo_path_allowed_accepts_repo_and_subdirectory(tmp_path: Path):
    allowed = tmp_path / "allowed"
    nested = allowed / "nested"
    nested.mkdir(parents=True)

    assert ensure_repo_path_allowed(allowed, [allowed]) == allowed.resolve()
    assert ensure_repo_path_allowed(nested, [str(allowed)]) == nested.resolve()

def test_ensure_repo_path_allowed_rejects_outside_and_prefix_sibling(tmp_path: Path):
    allowed = tmp_path / "project"
    sibling = tmp_path / "project-secrets"
    allowed.mkdir()
    sibling.mkdir()

    with pytest.raises(ValueError, match="outside the allowed repositories"):
        ensure_repo_path_allowed(sibling, [allowed])

    traversal = allowed / ".." / "project-secrets"
    with pytest.raises(ValueError, match="outside the allowed repositories"):
        ensure_repo_path_allowed(traversal, [allowed])

def test_ensure_repo_path_allowed_rejects_symlink_escape(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    link = allowed / "escape"
    link.symlink_to(outside)

    with pytest.raises(ValueError, match="outside the allowed repositories"):
        ensure_repo_path_allowed(link, [allowed])

def test_ensure_repo_path_allowed_requires_configured_roots(tmp_path: Path):
    with pytest.raises(ValueError, match="no allowed repositories are configured"):
        ensure_repo_path_allowed(tmp_path, [])

def test_git_diff_rejects_option_injection(test_repository, tmp_path: Path):
    output_file = tmp_path / "pwned.txt"
    with pytest.raises(ValueError, match="cannot start with '-'"):
        git_diff(test_repository, f"--output={output_file}")
    assert not output_file.exists()

def test_git_checkout_rejects_option_injection(test_repository):
    with pytest.raises(ValueError, match="cannot start with '-'"):
        git_checkout(test_repository, "--orphan=injected-branch")
    assert test_repository.active_branch.name != "injected-branch"

def test_git_create_branch_rejects_option_injection(test_repository):
    with pytest.raises(ValueError, match="cannot start with '-'"):
        git_create_branch(test_repository, "--orphan")
    with pytest.raises(ValueError, match="cannot start with '-'"):
        git_create_branch(test_repository, "ok-branch", base_branch="-f")

def test_git_show_rejects_option_injection(test_repository):
    with pytest.raises(ValueError, match="cannot start with '-'"):
        git_show(test_repository, "--output=/tmp/showpwn")
