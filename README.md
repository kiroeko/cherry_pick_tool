# Cherry-Pick 批量自动化工具

从配置文件读取 commit 列表，按组自动 cherry-pick 到目标分支。支持分组 squash、冲突交互处理、断点续传。

## 功能

- **分组 cherry-pick**：将相关 commit 分组，cherry-pick 后自动 squash 为一个 commit
- **冲突处理**：遇到冲突时暂停，等待用户在另一个终端解决后继续（支持 skip / abort）
- **幂等执行**：通过状态文件记录进度，中断后重新运行自动从断点恢复，不会重复操作
- **仓库隔离**：配置文件和状态文件存放在仓库外部，不污染 git 仓库

## 依赖

- Python 3.6+
- Git

无第三方 Python 包依赖。

## 快速开始

### 1. 编写配置文件

参考 `cherry_pick_config.example.json`：

```json
{
  "source_branch": "A",
  "target_branch": "B",
  "groups": [
    {
      "name": "fix bug B1",
      "commits": ["abc1234", "def5678", "ghi9012"]
    },
    {
      "name": "add feature X",
      "commits": ["jkl3456"]
    }
  ]
}
```

字段说明：

| 字段 | 说明 |
|------|------|
| `source_branch` | 源分支（仅做记录，不影响执行） |
| `target_branch` | 目标分支，脚本会自动切换到此分支 |
| `groups` | commit 分组列表，按顺序执行 |
| `groups[].name` | 组名，squash 后作为 commit message 标题 |
| `groups[].commits` | 该组的 commit hash 列表，按顺序 cherry-pick |

- 单个 commit 的组不做 squash
- 多个 commit 的组 cherry-pick 后自动 squash，commit message 格式为：

```
fix bug B1

- abc1234 原始 commit message 1
- def5678 原始 commit message 2
- ghi9012 原始 commit message 3
```

### 2. 运行

```bash
python cherry_pick_tool.py --repo /path/to/repo --config cherry_pick_config.json
```

### 3. 遇到冲突

脚本会暂停并提示：

```
==================================================
  冲突!
  组: fix bug B1 (2/3)
  Commit: def5678 - some commit message
==================================================
请在仓库目录中解决冲突并 git add:
  /path/to/repo
然后回到这里：
  按 Enter  — 继续 (执行 git cherry-pick --continue)
  输入 skip  — 跳过此 commit
  输入 abort — 中止并退出脚本
```

在另一个终端中进入仓库目录，编辑冲突文件，`git add` 后回到脚本按 Enter 即可。

## 命令行参数

```
python cherry_pick_tool.py --repo <仓库路径> [选项]

必选：
  --repo PATH        git 仓库路径

可选：
  --config PATH      配置文件路径 (默认: cherry_pick_config.json)
  --status           查看当前进度
  --reset            清除状态文件，重新开始
```

## 断点续传

脚本通过状态文件（`.cherry_pick_state.json`，与配置文件同目录）跟踪进度：

- 每完成一个 commit 的 cherry-pick 就更新状态
- 中断后重新运行会自动跳过已完成的组
- 如果中断时正好在冲突状态，重新运行会检测到并提示继续解决

如需完全重新开始：

```bash
python cherry_pick_tool.py --repo /path/to/repo --reset
```

## 测试

```bash
python test/test_basic.py       # 基本功能：cherry-pick、squash、幂等性、--status、--reset
python test/test_conflict.py    # 冲突场景：skip、abort、中断恢复、部分 skip
```

加 `--keep` 参数保留测试产生的临时 git 仓库，方便事后检查：

```bash
python test/test_basic.py --keep
python test/test_conflict.py --keep
```

运行结束后会列出所有保留的临时目录路径，可以直接 `cd` 进去查看 git log、文件内容等。
