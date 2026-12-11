# Branch sync (optional)

If you keep open feature or stacked branches in a local clone, this brings them up to date with `origin/main` every morning. It detects stacked branches automatically and merges from root to child, telling you about any branch that conflicts so you can decide. Nothing runs until you turn it on.

## Turn it on

```
bash tools/branch-sync/install.sh --repo ~/path/to/your/clone
```

Defaults: daily at 7:10, base `main`, all active local branches. It skips `main` and `master`, `backup/*` and `archive/*` and `release/*` refs, branches whose GitHub PR is already closed or merged with no newer commits, and standalone branches untouched for over 60 days. Optional flags include `--base`, `--hour`, `--minute`, `--active-days N`, `--all-ages`, `--exclude 'wip/*'`, and `--pattern 'feat/*'`. Add `--dry-run` first to preview the schedule.

## How it works

- **Stacked branches:** detects stacks from open GitHub PR base branches (`gh pr list`) and local commit-graph ancestry, syncing `origin/main` into roots first and each clean parent into its children. When a parent conflicts, its descendants skip cleanly with the reason.
- **Zero working-tree thrash:** branches that are not checked out anywhere merge in memory with `git merge-tree --write-tree` and `git update-ref`, without temporary checkouts.
- **Checked-out branches:** a clean worktree merges in place. A worktree with uncommitted edits (or an active merge or rebase) skips only that one branch while all other branches still sync.
- **Safe by default:** never pushes or rebases, and never force-moves or deletes a branch. On conflict the branch stays untouched and a macOS notification names the conflicting files.
- **Offline graceful:** if you are offline or off the VPN when the fetch runs, it logs the reason and tries again the next morning.

## Check, preview, turn off

```
python3 tools/branch-sync/branch_sync.py --repo ~/path/to/your/clone --dry-run
python3 tools/branch-sync/branch_sync.py --dry-run     # preview configured repos
python3 tools/branch-sync/branch_sync.py               # run now
bash tools/branch-sync/install.sh --status             # schedule state plus the last report
bash tools/branch-sync/install.sh --uninstall          # turn off the schedule (config stays)
```

## Retire dead branches without losing them

Old and superseded branches keep coming up as update candidates. Retire them with one explicit command. Each tip is copied to `refs/archive/<date>/<branch>` first, so no commit is lost or garbage-collected, then the local branch is deleted. A manifest (`branch`, `sha`, `archive_ref`, `restore_cmd`) is written to `~/.productivity-suite/logs/branch-archive-<date>.json`.

```
python3 tools/branch-sync/branch_sync.py --repo ~/path/to/clone --archive-refs 'backup/*' 'insights/*' --archive-stale-before 2026-12-09 --keep 'reports/*' --dry-run
```

- `--archive-refs GLOB...` retires branches matching a glob. `--archive-stale-before YYYY-MM-DD` retires branches whose merge-base with `origin/main` is older than the date, which means they were not rebased onto recent main. `--keep GLOB` always wins. Drop `--dry-run` to do it.
- It refuses `main`, the base branch, and any branch checked out in a worktree. Remove that worktree first, or leave the branch.
- Nothing is pushed or fetched, and remote branches are never touched. Bring one back with `git branch <name> refs/archive/<date>/<name>`.

Report: `~/.productivity-suite/branch-sync/last-report.md`. Config: `~/.productivity-suite/branch-sync.json`.
Requires Git 2.38 or newer. The LaunchAgent installer is for macOS; on Linux or WSL2 run `branch_sync.py` from cron.
