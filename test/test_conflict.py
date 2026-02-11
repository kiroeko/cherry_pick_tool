#!/usr/bin/env python3
"""
冲突场景测试：
  1. 冲突时 skip
  2. 冲突时 abort
  3. 冲突中断 → 手动解决 → 恢复运行（断点续传）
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
    if KEEP:
        kept_dirs.append(tmpdir)
        print(f"  [保留目录] {tmpdir}")
    else:
        shutil.rmtree(tmpdir, ignore_errors=True)


def create_conflict_repo(tmpdir):
    """
    创建会产生冲突的测试仓库。
    B 分支修改了 file.txt，A 分支也修改了 file.txt（不同内容）。
    A 分支还有一个不冲突的 commit (other.txt)。
    """
    repo = os.path.join(tmpdir, "repo")
    os.makedirs(repo)

    git(repo, "init")
    git(repo, "config", "user.email", "test@test.com")
    git(repo, "config", "user.name", "Test")

    with open(os.path.join(repo, "file.txt"), "w") as f:
        f.write("line1\n")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "initial commit")

    # B 分支：修改 file.txt
    git(repo, "checkout", "-b", "B")
    with open(os.path.join(repo, "file.txt"), "w") as f:
        f.write("line1-B-change\n")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "B: modify file")

    # A 分支：也修改 file.txt（冲突）+ 额外无冲突 commit
    git(repo, "checkout", "-b", "A", "main")
    with open(os.path.join(repo, "file.txt"), "w") as f:
        f.write("line1-A-fix1\n")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "A: fix part1")
    c1 = git(repo, "rev-parse", "--short", "HEAD")

    with open(os.path.join(repo, "file.txt"), "w") as f:
        f.write("line1-A-fix2\n")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "A: fix part2")
    c2 = git(repo, "rev-parse", "--short", "HEAD")

    with open(os.path.join(repo, "other.txt"), "w") as f:
        f.write("no conflict\n")
    git(repo, "add", "other.txt")
    git(repo, "commit", "-m", "A: add other file")
    c3 = git(repo, "rev-parse", "--short", "HEAD")

    git(repo, "checkout", "B")
    return repo, [c1, c2, c3]


def write_config(tmpdir, commits):
    config = {
        "source_branch": "A",
        "target_branch": "B",
        "groups": [
            {"name": "fix stuff", "commits": [commits[0], commits[1]]},
            {"name": "add other", "commits": [commits[2]]},
        ],
    }
    path = os.path.join(tmpdir, "config.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
    return path


def run_tool(repo, config, stdin_data=None):
    return run(
        [sys.executable, TOOL, "--repo", repo, "--config", config],
        stdin_data=stdin_data,
    )


def test_conflict_skip():
    """测试冲突时输入 skip 跳过"""
    print("\n[测试 1] 冲突 → skip")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_conflict_repo(tmpdir)
        config = write_config(tmpdir, commits)

        # 两次冲突都 skip
        code, out, err = run_tool(repo, config, stdin_data="skip\nskip\n")
        ok &= check("脚本执行成功", code == 0, f"exit={code}\n{out}\n{err}")
        ok &= check("提示跳过", "已跳过" in out, out)
        ok &= check("提示所有 commit 跳过", "所有 commit 均已跳过" in out, out)

        # 第二组（无冲突）应正常完成
        ok &= check("第二组正常完成", "add other" in out and "无需 squash" in out, out)

        # B 上应该有 other.txt
        files = git(repo, "ls-tree", "--name-only", "HEAD")
        ok &= check("other.txt 存在", "other.txt" in files, files)
    finally:
        cleanup(tmpdir)


def test_conflict_abort():
    """测试冲突时输入 abort"""
    print("\n[测试 2] 冲突 → abort")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_conflict_repo(tmpdir)
        config = write_config(tmpdir, commits)

        code, out, err = run_tool(repo, config, stdin_data="abort\n")
        ok &= check("脚本退出码非 0", code != 0)
        ok &= check("提示已中止", "已中止" in out, out)

        # 仓库应该恢复干净状态
        status = git(repo, "status", "--porcelain")
        ok &= check("仓库状态干净", status == "", status)
    finally:
        cleanup(tmpdir)


def test_conflict_resolve_and_resume():
    """测试冲突中断 → 手动解决 → 恢复运行"""
    print("\n[测试 3] 冲突中断 → 解决 → 恢复")
    tmpdir = tempfile.mkdtemp(prefix="cptest_")
    ok = True
    try:
        repo, commits = create_conflict_repo(tmpdir)
        config = write_config(tmpdir, commits)
        state_file = os.path.join(tmpdir, ".cherry_pick_state.json")

        # 第一次运行：遇到冲突，无 stdin，触发 EOFError 模拟中断
        code, out, err = run_tool(repo, config)
        ok &= check("脚本因无输入而中断", code != 0)
        ok &= check("状态文件已创建", os.path.exists(state_file))

        # 验证仓库处于 cherry-pick 冲突状态
        git_dir = os.path.join(repo, ".git")
        ok &= check("CHERRY_PICK_HEAD 存在",
              os.path.exists(os.path.join(git_dir, "CHERRY_PICK_HEAD")))

        # 手动解决冲突
        with open(os.path.join(repo, "file.txt"), "w") as f:
            f.write("line1-A-fix1\n")
        git(repo, "add", "file.txt")

        # 第二次运行：pipe Enter 让脚本 cherry-pick --continue
        code2, out2, err2 = run_tool(repo, config, stdin_data="\n")

        if code2 != 0:
            # 第二个 commit 也冲突了，需要再次解决
            ok &= check("第一个冲突已解决，第二个冲突触发", "冲突" in out2)

            # 检查状态：commits_applied 应该是 1 了
            with open(state_file, "r") as f:
                state = json.load(f)
            ok &= check("状态已更新到第 2 个 commit",
                  state.get("commits_applied", 0) >= 1,
                  f"state={state}")

            # 解决第二个冲突
            with open(os.path.join(repo, "file.txt"), "w") as f:
                f.write("line1-A-fix2\n")
            git(repo, "add", "file.txt")

            # 第三次运行
            code3, out3, err3 = run_tool(repo, config, stdin_data="\n")
            ok &= check("第三次运行成功", code3 == 0, f"exit={code3}\n{out3}\n{err3}")
        else:
            ok &= check("第二次运行成功", True)

        # 验证最终结果
        log = git(repo, "log", "--oneline", "B")
        lines = [l for l in log.splitlines() if l.strip()]
        ok &= check("B 分支有 4 个 commit",
              len(lines) == 4,
              f"实际 {len(lines)} 个:\n{log}")

        squash_msg = git(repo, "log", "-1", "--format=%B", "HEAD~1")
        ok &= check("squash message 包含组名", "fix stuff" in squash_msg, squash_msg)

        # 幂等性
        code_again, out_again, _ = run_tool(repo, config)
        ok &= check("重复运行跳过", code_again == 0 and "所有组均已完成" in out_again, out_again)
    finally:
        cleanup(tmpdir)


def test_conflict_skip_partial():
    """测试组内部分 skip 部分成功的场景"""
    print("\n[测试 4] 组内部分 skip + 部分成功")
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
        with open(os.path.join(repo, "file.txt"), "w") as f:
            f.write("B-change\n")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", "B: change")

        git(repo, "checkout", "-b", "A", "main")
        # commit 1: 冲突
        with open(os.path.join(repo, "file.txt"), "w") as f:
            f.write("A-conflict\n")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", "A: conflict commit")
        c1 = git(repo, "rev-parse", "--short", "HEAD")

        # commit 2: 不冲突
        with open(os.path.join(repo, "new.txt"), "w") as f:
            f.write("new\n")
        git(repo, "add", "new.txt")
        git(repo, "commit", "-m", "A: add new file")
        c2 = git(repo, "rev-parse", "--short", "HEAD")

        git(repo, "checkout", "B")

        config_data = {
            "source_branch": "A",
            "target_branch": "B",
            "groups": [
                {"name": "mixed group", "commits": [c1, c2]},
            ],
        }
        config = os.path.join(tmpdir, "config.json")
        with open(config, "w", encoding="utf-8") as f:
            json.dump(config_data, f)

        # skip 第一个冲突的，第二个正常通过
        code, out, err = run_tool(repo, config, stdin_data="skip\n")
        ok &= check("执行成功", code == 0, f"exit={code}\n{out}\n{err}")
        ok &= check("第一个被 skip", "已跳过" in out, out)
        ok &= check("只有 1 个成功，无需 squash", "无需 squash" in out, out)

        # new.txt 应该存在
        files = git(repo, "ls-tree", "--name-only", "HEAD")
        ok &= check("new.txt 已 cherry-pick", "new.txt" in files, files)
    finally:
        cleanup(tmpdir)


if __name__ == "__main__":
    import argparse as _ap
    _parser = _ap.ArgumentParser()
    _parser.add_argument("--keep", action="store_true", help="失败时保留临时目录，方便调试")
    _args = _parser.parse_args()
    KEEP = _args.keep

    print("=" * 50)
    print("Cherry-Pick Tool 冲突场景测试")
    if KEEP:
        print("  (--keep 模式: 保留临时目录)")
    print("=" * 50)

    test_conflict_skip()
    test_conflict_abort()
    test_conflict_resolve_and_resume()
    test_conflict_skip_partial()

    print(f"\n{'=' * 50}")
    print(f"结果: {passed} passed, {failed} failed")
    if kept_dirs:
        print(f"\n保留的临时目录 ({len(kept_dirs)} 个):")
        for d in kept_dirs:
            print(f"  {d}")
    print("=" * 50)
    sys.exit(1 if failed else 0)
