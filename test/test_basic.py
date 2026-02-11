#!/usr/bin/env python3
"""
基本功能测试：
  1. 正常 cherry-pick + squash
  2. 单 commit 组不 squash
  3. 幂等性（重复运行跳过已完成）
  4. --status 查看进度
  5. --reset 清除状态
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(__file__), "..", "cherry_pick_tool.py")

passed = 0
failed = 0
KEEP = False
kept_dirs = []


def run(cmd, cwd=None, stdin_data=None):
    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8",
        cwd=cwd, input=stdin_data,
    )
    return result.returncode, result.stdout, result.stderr


def git(repo, *args):
    code, out, err = run(["git"] + list(args), cwd=repo)
    if code != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {err}")
    return out.strip()


def check(name, condition, detail=""):
    global passed, failed
    if condition:
        print(f"  PASS: {name}")
        passed += 1
    else:
        print(f"  FAIL: {name}  {detail}")
        failed += 1
    return condition


def cleanup(tmpdir):
    """清理临时目录，--keep 模式下保留"""
    if KEEP:
        kept_dirs.append(tmpdir)
        print(f"  [保留目录] {tmpdir}")
    else:
        shutil.rmtree(tmpdir, ignore_errors=True)


def create_test_repo(tmpdir):
    """创建测试仓库，返回 (repo_path, commit_hashes)"""
    repo = os.path.join(tmpdir, "repo")
    os.makedirs(repo)

    git(repo, "init")
    git(repo, "config", "user.email", "test@test.com")
    git(repo, "config", "user.name", "Test")

    # initial commit
    with open(os.path.join(repo, "file.txt"), "w") as f:
        f.write("initial\n")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "initial commit")

    # 创建 B 分支
    git(repo, "checkout", "-b", "B")

    # 在 A 分支上创建 commits
    git(repo, "checkout", "-b", "A")

    commits = []
    for i in range(1, 4):
        with open(os.path.join(repo, "file.txt"), "a") as f:
            f.write(f"fix{i}\n")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", f"bug B1: part {i}")
        h = git(repo, "rev-parse", "--short", "HEAD")
        commits.append(h)

    with open(os.path.join(repo, "feature.txt"), "w") as f:
        f.write("featureX\n")
    git(repo, "add", "feature.txt")
    git(repo, "commit", "-m", "add feature X")
    commits.append(git(repo, "rev-parse", "--short", "HEAD"))

    git(repo, "checkout", "B")
    return repo, commits


def write_config(tmpdir, commits):
    config = {
        "source_branch": "A",
        "target_branch": "B",
        "groups": [
            {"name": "fix bug B1", "commits": commits[:3]},
            {"name": "add feature X", "commits": [commits[3]]},
        ],
    }
    config_path = os.path.join(tmpdir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
    return config_path


def run_tool(repo, config, stdin_data=None):
    return run(
        [sys.executable, TOOL, "--repo", repo, "--config", config],
        stdin_data=stdin_data,
    )


def test_normal_cherry_pick():
    """测试正常 cherry-pick + squash"""
    print("\n[测试 1] 正常 cherry-pick + squash")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_test_repo(tmpdir)
        config = write_config(tmpdir, commits)

        code, out, err = run_tool(repo, config)
        ok &= check("脚本执行成功", code == 0, f"exit={code}\n{out}\n{err}")

        # 检查 B 分支 commit 数量
        log = git(repo, "log", "--oneline", "B")
        lines = [l for l in log.splitlines() if l.strip()]
        ok &= check("B 分支有 3 个 commit (initial + squashed + feature)",
              len(lines) == 3, f"实际: {len(lines)} 个\n{log}")

        # 检查 squash commit message
        msg = git(repo, "log", "-1", "--format=%B", "HEAD~1")
        ok &= check("squash message 包含组名", "fix bug B1" in msg, msg)
        ok &= check("squash message 包含子 commit", "bug B1: part 1" in msg, msg)
        ok &= check("squash message 包含所有 3 个子 commit",
              msg.count("- ") == 3, msg)

        # 检查 feature X 独立
        feature_msg = git(repo, "log", "-1", "--format=%s", "HEAD")
        ok &= check("feature X commit 独立保留", "add feature X" in feature_msg, feature_msg)
    finally:
        cleanup(tmpdir)


def test_idempotency():
    """测试幂等性"""
    print("\n[测试 2] 幂等性")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_test_repo(tmpdir)
        config = write_config(tmpdir, commits)

        # 第一次运行
        run_tool(repo, config)
        log_before = git(repo, "log", "--oneline", "B")

        # 第二次运行
        code, out, err = run_tool(repo, config)
        ok &= check("第二次运行成功", code == 0, f"exit={code}\n{err}")
        ok &= check("输出提示已完成", "所有组均已完成" in out, out)

        # commit 历史没变
        log_after = git(repo, "log", "--oneline", "B")
        ok &= check("commit 历史未变化", log_before == log_after,
              f"before:\n{log_before}\nafter:\n{log_after}")
    finally:
        cleanup(tmpdir)


def test_status():
    """测试 --status"""
    print("\n[测试 3] --status")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_test_repo(tmpdir)
        config = write_config(tmpdir, commits)

        run_tool(repo, config)

        code, out, err = run(
            [sys.executable, TOOL, "--repo", repo, "--config", config, "--status"]
        )
        ok &= check("--status 执行成功", code == 0, err)
        ok &= check("显示已完成", "[完成]" in out, out)
        ok &= check("显示所有组", "fix bug B1" in out and "add feature X" in out, out)
    finally:
        cleanup(tmpdir)


def test_reset():
    """测试 --reset"""
    print("\n[测试 4] --reset")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_test_repo(tmpdir)
        config = write_config(tmpdir, commits)

        run_tool(repo, config)

        state_file = os.path.join(tmpdir, ".cherry_pick_state.json")
        ok &= check("运行后状态文件存在", os.path.exists(state_file))

        code, out, err = run(
            [sys.executable, TOOL, "--repo", repo, "--config", config, "--reset"]
        )
        ok &= check("--reset 执行成功", code == 0, err)
        ok &= check("状态文件已删除", not os.path.exists(state_file))
    finally:
        cleanup(tmpdir)


def test_single_commit_group():
    """测试单 commit 组不 squash"""
    print("\n[测试 5] 单 commit 组不 squash")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo = os.path.join(tmpdir, "repo")
        os.makedirs(repo)
        git(repo, "init")
        git(repo, "config", "user.email", "test@test.com")
        git(repo, "config", "user.name", "Test")

        with open(os.path.join(repo, "file.txt"), "w") as f:
            f.write("init\n")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", "initial")
        git(repo, "checkout", "-b", "B")
        git(repo, "checkout", "-b", "A")

        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("a\n")
        git(repo, "add", "a.txt")
        git(repo, "commit", "-m", "commit A1")
        h1 = git(repo, "rev-parse", "--short", "HEAD")

        with open(os.path.join(repo, "b.txt"), "w") as f:
            f.write("b\n")
        git(repo, "add", "b.txt")
        git(repo, "commit", "-m", "commit A2")
        h2 = git(repo, "rev-parse", "--short", "HEAD")

        git(repo, "checkout", "B")

        config_data = {
            "source_branch": "A",
            "target_branch": "B",
            "groups": [
                {"name": "task1", "commits": [h1]},
                {"name": "task2", "commits": [h2]},
            ],
        }
        config = os.path.join(tmpdir, "config.json")
        with open(config, "w", encoding="utf-8") as f:
            json.dump(config_data, f)

        code, out, err = run_tool(repo, config)
        ok &= check("执行成功", code == 0, f"{out}\n{err}")
        ok &= check("提示无需 squash", out.count("无需 squash") == 2, out)

        # 两个 commit 各自独立
        log = git(repo, "log", "--oneline", "B")
        lines = [l for l in log.splitlines() if l.strip()]
        ok &= check("B 分支有 3 个 commit (initial + 2)", len(lines) == 3, log)

        msg1 = git(repo, "log", "-1", "--format=%s", "HEAD~1")
        msg2 = git(repo, "log", "-1", "--format=%s", "HEAD")
        ok &= check("commit message 保持原样", "commit A1" in msg1 and "commit A2" in msg2,
              f"msg1={msg1}, msg2={msg2}")
    finally:
        cleanup(tmpdir)


def test_merge_commit():
    """测试 cherry-pick merge commit（自动加 -m 1）"""
    print("\n[测试 6] merge commit")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo = os.path.join(tmpdir, "repo")
        os.makedirs(repo)
        git(repo, "init")
        git(repo, "config", "user.email", "test@test.com")
        git(repo, "config", "user.name", "Test")

        # initial commit on main
        with open(os.path.join(repo, "file.txt"), "w") as f:
            f.write("init\n")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", "initial")

        # 创建 B 分支（目标）
        git(repo, "checkout", "-b", "B")
        git(repo, "checkout", "-b", "A")

        # A 分支上制造一个 merge commit：
        # 先建一个 feature 分支，再合并回 A
        git(repo, "checkout", "-b", "feature-branch")
        with open(os.path.join(repo, "feat.txt"), "w") as f:
            f.write("feature\n")
        git(repo, "add", "feat.txt")
        git(repo, "commit", "-m", "feature work")

        git(repo, "checkout", "A")
        with open(os.path.join(repo, "a-work.txt"), "w") as f:
            f.write("a-work\n")
        git(repo, "add", "a-work.txt")
        git(repo, "commit", "-m", "A: some work")

        # merge feature-branch into A → 产生 merge commit
        git(repo, "merge", "feature-branch", "--no-ff", "-m", "Merge feature-branch into A")
        merge_hash = git(repo, "rev-parse", "--short", "HEAD")

        # 再加一个普通 commit
        with open(os.path.join(repo, "extra.txt"), "w") as f:
            f.write("extra\n")
        git(repo, "add", "extra.txt")
        git(repo, "commit", "-m", "A: extra commit")
        extra_hash = git(repo, "rev-parse", "--short", "HEAD")

        git(repo, "checkout", "B")

        config_data = {
            "source_branch": "A",
            "target_branch": "B",
            "groups": [
                {"name": "merge + extra", "commits": [merge_hash, extra_hash]},
            ],
        }
        config = os.path.join(tmpdir, "config.json")
        with open(config, "w", encoding="utf-8") as f:
            json.dump(config_data, f)

        code, out, err = run_tool(repo, config)
        ok &= check("执行成功", code == 0, f"exit={code}\n{out}\n{err}")
        ok &= check("检测到 merge commit", "merge commit" in out, out)
        ok &= check("squash 成功", "squash" in out, out)

        # 验证文件都存在
        files = git(repo, "ls-tree", "--name-only", "-r", "HEAD")
        ok &= check("feat.txt 已合入", "feat.txt" in files, files)
        ok &= check("extra.txt 已合入", "extra.txt" in files, files)
    finally:
        cleanup(tmpdir)


if __name__ == "__main__":
    import argparse as _ap
    _parser = _ap.ArgumentParser()
    _parser.add_argument("--keep", action="store_true", help="保留临时目录，方便调试")
    _args = _parser.parse_args()
    KEEP = _args.keep

    print("=" * 50)
    print("Cherry-Pick Tool 基本功能测试")
    if KEEP:
        print("  (--keep 模式: 保留临时目录)")
    print("=" * 50)

    test_normal_cherry_pick()
    test_idempotency()
    test_status()
    test_reset()
    test_single_commit_group()
    test_merge_commit()

    print(f"\n{'=' * 50}")
    print(f"结果: {passed} passed, {failed} failed")
    if kept_dirs:
        print(f"\n保留的临时目录 ({len(kept_dirs)} 个):")
        for d in kept_dirs:
            print(f"  {d}")
    print("=" * 50)
    sys.exit(1 if failed else 0)
