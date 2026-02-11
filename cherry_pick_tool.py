#!/usr/bin/env python3
"""
批量 Cherry-Pick 工具

从配置文件读取 commit 列表，按组自动 cherry-pick 到目标分支。
支持：
  - 分组 cherry-pick + 自动 squash
  - 冲突时交互式暂停
  - 幂等执行（断点续传）

用法：
  python cherry_pick_tool.py --repo /path/to/repo --config cherry_pick_config.json
  配置文件和状态文件均存放在脚本外部，不会进入 git 仓库。
"""

import argparse
import io
import json
import os
import subprocess
import sys

# Windows 控制台 UTF-8 输出
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# 全局：git 仓库路径和状态文件路径，由 main() 初始化
REPO_DIR = None
STATE_FILE = None


def git(*args):
    """在 REPO_DIR 中执行 git 命令，返回 (returncode, stdout, stderr)"""
    result = subprocess.run(
        ["git"] + list(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=REPO_DIR,
    )
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def git_check(*args):
    """执行 git 命令，失败则抛异常"""
    code, out, err = git(*args)
    if code != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败:\n{err}")
    return out


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        config = json.load(f)
    if "target_branch" not in config:
        raise ValueError("配置文件缺少 target_branch")
    if "groups" not in config or not config["groups"]:
        raise ValueError("配置文件缺少 groups 或 groups 为空")
    for i, g in enumerate(config["groups"]):
        if "name" not in g:
            raise ValueError(f"第 {i+1} 组缺少 name")
        if "commits" not in g or not g["commits"]:
            raise ValueError(f"第 {i+1} 组 ({g['name']}) 缺少 commits")
    return config


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "completed_groups": [],
        "current_group": None,
        "commits_applied": 0,
        "pending_squash": False,
    }


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)
    os.rename(tmp, STATE_FILE)


def is_working_tree_clean():
    """检查是否有未提交的修改（忽略未跟踪文件）"""
    code1, _, _ = git("diff", "--quiet")
    code2, _, _ = git("diff", "--cached", "--quiet")
    return code1 == 0 and code2 == 0


def current_branch():
    return git_check("rev-parse", "--abbrev-ref", "HEAD")


def is_in_cherry_pick():
    """检查是否处于 cherry-pick 冲突状态"""
    git_dir = git_check("rev-parse", "--git-dir")
    if not os.path.isabs(git_dir):
        git_dir = os.path.join(REPO_DIR, git_dir)
    return os.path.exists(os.path.join(git_dir, "CHERRY_PICK_HEAD"))


def is_merge_commit(commit_hash):
    """检查是否为 merge commit（有两个以上 parent）"""
    code, _, _ = git("rev-parse", "--verify", f"{commit_hash}^2")
    return code == 0


def get_commit_message(commit_hash):
    code, out, _ = git("log", "-1", "--format=%s", commit_hash)
    return out if code == 0 else "<unknown>"


def get_commit_short_hash(commit_hash):
    code, out, _ = git("rev-parse", "--short", commit_hash)
    return out if code == 0 else commit_hash[:7]


def handle_conflict(group_name, commit_hash, commit_idx, total):
    """处理 cherry-pick 冲突，等待用户解决"""
    msg = get_commit_message(commit_hash)
    short = get_commit_short_hash(commit_hash)

    print(f"\n{'='*50}")
    print(f"  冲突!")
    print(f"  组: {group_name} ({commit_idx+1}/{total})")
    print(f"  Commit: {short} - {msg}")
    print(f"{'='*50}")
    print(f"请在仓库目录中解决冲突并 git add:")
    print(f"  {REPO_DIR}")
    print("然后回到这里：")
    print("  按 Enter  — 继续 (执行 git cherry-pick --continue)")
    print("  输入 skip  — 跳过此 commit")
    print("  输入 abort — 中止并退出脚本")

    while True:
        user_input = input("\n> ").strip().lower()

        if user_input == "abort":
            git("cherry-pick", "--abort")
            print("已中止 cherry-pick，脚本退出。")
            sys.exit(1)

        if user_input == "skip":
            git("cherry-pick", "--abort")
            print(f"已跳过 commit {short}。")
            return False

        code, out, err = git("cherry-pick", "--continue", "--no-edit")
        if code == 0:
            print("冲突已解决，继续。")
            return True

        print(f"cherry-pick --continue 失败: {err}")
        print("请确认已解决所有冲突并 git add，然后重试。")


def do_squash(group, num_commits, state):
    """将最近 num_commits 个 cherry-pick 的 commit 合并为一个"""
    state["pending_squash"] = True
    save_state(state)

    messages = []
    for i in range(num_commits, 0, -1):
        ref = f"HEAD~{i-1}" if i > 1 else "HEAD"
        code, short_hash, _ = git("log", "-1", "--format=%h", ref)
        code2, subject, _ = git("log", "-1", "--format=%s", ref)
        if code == 0 and code2 == 0:
            messages.append(f"- {short_hash} {subject}")

    squash_msg = group["name"] + "\n\n" + "\n".join(messages)

    git_check("reset", "--soft", f"HEAD~{num_commits}")
    git_check("commit", "-m", squash_msg)

    print(f"  已 squash {num_commits} 个 commit 为一个: {group['name']}")

    state["pending_squash"] = False
    save_state(state)


def process_group(group_idx, group, state):
    """处理一个 commit 组"""
    commits = group["commits"]
    total = len(commits)
    name = group["name"]

    start = 0
    if state["current_group"] == group_idx:
        start = state["commits_applied"]
    else:
        state["current_group"] = group_idx
        state["commits_applied"] = 0
        save_state(state)

    print(f"\n--- 组 {group_idx+1}: {name} ({total} 个 commit) ---")

    if start > 0:
        print(f"  从第 {start+1} 个 commit 恢复")

    skipped = []

    for i in range(start, total):
        commit = commits[i]
        short = get_commit_short_hash(commit)
        msg = get_commit_message(commit)
        print(f"  [{i+1}/{total}] cherry-pick {short} - {msg}")

        cp_args = ["cherry-pick", commit, "--no-edit"]
        if is_merge_commit(commit):
            cp_args.extend(["-m", "1"])
            print(f"    (merge commit, 使用 -m 1)")
        code, out, err = git(*cp_args)

        if code != 0:
            if "conflict" in err.lower() or is_in_cherry_pick():
                result = handle_conflict(name, commit, i, total)
                if not result:
                    skipped.append(commit)
                    state["commits_applied"] = i + 1
                    save_state(state)
                    continue
            else:
                print(f"  cherry-pick 失败: {err}")
                print("  脚本退出。修复后重新运行可从断点继续。")
                sys.exit(1)

        state["commits_applied"] = i + 1
        save_state(state)

    total_applied = state["commits_applied"] - len(skipped)

    if total_applied > 1:
        do_squash(group, total_applied, state)
    elif total_applied == 1:
        print(f"  单个 commit，无需 squash。")
    else:
        print(f"  所有 commit 均已跳过。")

    state["completed_groups"].append(group_idx)
    state["current_group"] = None
    state["commits_applied"] = 0
    state["pending_squash"] = False
    save_state(state)

    if skipped:
        print(f"  注意: 跳过了 {len(skipped)} 个 commit: {skipped}")


def show_status(config):
    state = load_state()
    groups = config["groups"]
    total = len(groups)
    completed = len(state["completed_groups"])

    print(f"总计 {total} 组，已完成 {completed} 组\n")

    for i, group in enumerate(groups):
        if i in state["completed_groups"]:
            status = "[完成]"
        elif state["current_group"] == i:
            applied = state["commits_applied"]
            total_c = len(group["commits"])
            status = f"[进行中 {applied}/{total_c}]"
        else:
            status = "[待处理]"
        print(f"  {i+1}. {status} {group['name']} ({len(group['commits'])} commits)")


def main():
    global REPO_DIR, STATE_FILE

    parser = argparse.ArgumentParser(description="批量 Cherry-Pick 工具")
    parser.add_argument(
        "--config",
        default="cherry_pick_config.json",
        help="配置文件路径 (默认: 当前目录下 cherry_pick_config.json)",
    )
    parser.add_argument(
        "--repo",
        required=True,
        help="git 仓库路径",
    )
    parser.add_argument("--reset", action="store_true", help="清除状态文件，重新开始")
    parser.add_argument("--status", action="store_true", help="查看当前进度")
    args = parser.parse_args()

    # 初始化路径
    REPO_DIR = os.path.abspath(args.repo)
    config_path = os.path.abspath(args.config)
    config_dir = os.path.dirname(config_path)
    STATE_FILE = os.path.join(config_dir, ".cherry_pick_state.json")

    # 检查仓库是否存在
    if not os.path.isdir(REPO_DIR):
        print(f"错误: 仓库路径不存在: {REPO_DIR}")
        sys.exit(1)

    # 检查是否是 git repo
    code, _, _ = git("rev-parse", "--git-dir")
    if code != 0:
        print(f"错误: {REPO_DIR} 不是 git 仓库。")
        sys.exit(1)

    # 加载配置
    if not os.path.exists(config_path):
        print(f"错误: 配置文件不存在: {config_path}")
        sys.exit(1)
    config = load_config(config_path)

    print(f"仓库: {REPO_DIR}")
    print(f"配置: {config_path}")
    print(f"状态: {STATE_FILE}")

    # --status
    if args.status:
        show_status(config)
        return

    # --reset
    if args.reset:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
            print("状态文件已清除。")
        else:
            print("没有状态文件需要清除。")
        return

    # 加载状态
    state = load_state()

    # 检查是否有未完成的 cherry-pick 冲突
    if is_in_cherry_pick():
        if state["current_group"] is not None:
            group = config["groups"][state["current_group"]]
            commit_idx = state["commits_applied"]
            commit = group["commits"][commit_idx]
            print("检测到未完成的 cherry-pick 冲突，恢复中...")
            result = handle_conflict(
                group["name"], commit, commit_idx, len(group["commits"])
            )
            if result:
                state["commits_applied"] = commit_idx + 1
                save_state(state)
        else:
            print("检测到未完成的 cherry-pick，但无对应状态记录。")
            print("请手动执行 git cherry-pick --abort 后重试。")
            sys.exit(1)

    # 检查是否有未完成的 squash
    if state.get("pending_squash") and state["current_group"] is not None:
        group = config["groups"][state["current_group"]]
        num = state["commits_applied"]
        print(f"检测到未完成的 squash，恢复中... (组: {group['name']}, {num} commits)")
        do_squash(group, num, state)
        state["completed_groups"].append(state["current_group"])
        state["current_group"] = None
        state["commits_applied"] = 0
        state["pending_squash"] = False
        save_state(state)

    # 检查工作区
    if not is_working_tree_clean():
        print("错误: 工作区不干净，请先 commit 或 stash 当前更改。")
        sys.exit(1)

    # 切换到目标分支
    target = config["target_branch"]
    cur = current_branch()
    if cur != target:
        print(f"切换到目标分支: {target}")
        git_check("checkout", target)

    # 处理每个组
    groups = config["groups"]
    all_done = True
    for i, group in enumerate(groups):
        if i in state["completed_groups"]:
            print(f"\n--- 组 {i+1}: {group['name']} [已完成，跳过] ---")
            continue
        all_done = False
        process_group(i, group, state)

    if all_done:
        print("\n所有组均已完成，无需操作。")
    else:
        print(f"\n全部完成!")
        print(f"状态已保存到 {STATE_FILE}，重复运行会自动跳过已完成的组。")
        print(f"如需重新开始，请运行: python {sys.argv[0]} --reset --repo {REPO_DIR}")


if __name__ == "__main__":
    main()
