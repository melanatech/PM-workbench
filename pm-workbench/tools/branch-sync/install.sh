#!/usr/bin/env bash
# Optional daily schedule for branch_sync.py (macOS LaunchAgent). Nothing here runs unless you run this.
#
#   bash tools/branch-sync/install.sh --repo ~/code/my-repo                 # on, daily 7:10, all active branches
#   bash tools/branch-sync/install.sh --repo ~/code/a --repo ~/code/b
#   bash tools/branch-sync/install.sh --repo ~/code/my-repo --base main --hour 8 --minute 15
#   bash tools/branch-sync/install.sh --repo ~/code/my-repo --exclude 'wip/*' --active-days 90
#   bash tools/branch-sync/install.sh --dry-run --repo ~/code/my-repo       # show the plan; change nothing
#   bash tools/branch-sync/install.sh --status
#   bash tools/branch-sync/install.sh --uninstall                           # off; config and history stay
#
# Each morning it fetches origin and merges origin/<base> into your root branches, then merges each clean parent
# into its stacked children. It never pushes or rebases. A branch that conflicts is left untouched and you get a
# notification naming it. Report: ~/.productivity-suite/branch-sync/last-report.md
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.productivity-suite.branch-sync"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
OUT="$HOME/.productivity-suite/branch-sync"
PYTHON="/usr/bin/python3"
HOUR=7; MINUTE=10; BASE="main"; DRY=0; ACTION=install; ACTIVE_DAYS=""; ALL_AGES=0
REPOS=(); PATTERNS=(); EXCLUDES=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) REPOS+=("${2/#\~/$HOME}"); shift 2 ;;
    --pattern) PATTERNS+=("$2"); shift 2 ;;
    --exclude) EXCLUDES+=("$2"); shift 2 ;;
    --active-days) ACTIVE_DAYS="$2"; shift 2 ;;
    --all-ages) ALL_AGES=1; shift ;;
    --base) BASE="$2"; shift 2 ;;
    --hour) HOUR="$2"; shift 2 ;;
    --minute) MINUTE="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --uninstall) ACTION=uninstall; shift ;;
    --status) ACTION=status; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ "$ACTION" == "uninstall" ]]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Branch sync is off. Your config (~/.productivity-suite/branch-sync.json) and history are kept."
  exit 0
fi
if [[ "$ACTION" == "status" ]]; then
  if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then echo "Schedule: ON ($LABEL)"; else echo "Schedule: OFF"; fi
  "$PYTHON" "$HERE/branch_sync.py" --status
  exit 0
fi

if [[ ${#REPOS[@]} -eq 0 ]]; then
  echo "Give at least one --repo <path to your clone>." >&2; exit 2
fi
for r in "${REPOS[@]}"; do
  [[ -e "$r/.git" ]] || { echo "not a git clone: $r" >&2; exit 1; }
done
[[ -x "$PYTHON" ]] || { echo "missing $PYTHON" >&2; exit 1; }

INIT=("$PYTHON" "$HERE/branch_sync.py" --init --base "$BASE")
for r in "${REPOS[@]}"; do INIT+=(--repo "$r"); done
for p in ${PATTERNS[@]+"${PATTERNS[@]}"}; do INIT+=(--pattern "$p"); done
for e in ${EXCLUDES[@]+"${EXCLUDES[@]}"}; do INIT+=(--exclude "$e"); done
[[ -n "$ACTIVE_DAYS" ]] && INIT+=(--active-days "$ACTIVE_DAYS")
[[ "$ALL_AGES" -eq 1 ]] && INIT+=(--all-ages)

PLIST_BODY="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PYTHON</string><string>$HERE/branch_sync.py</string></array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key><string>$HOME</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>$HOUR</integer><key>Minute</key><integer>$MINUTE</integer></dict>
  <key>StandardOutPath</key><string>$OUT/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$OUT/launchd.err.log</string>
</dict>
</plist>"

SCOPE="all active local branches"
[[ ${#PATTERNS[@]} -gt 0 ]] && SCOPE="patterns ${PATTERNS[*]}"

if [[ "$DRY" -eq 1 ]]; then
  echo "Would write config for: ${REPOS[*]} (base $BASE, $SCOPE)"
  printf '# %s\n%s\n' "$PLIST" "$PLIST_BODY"
  exit 0
fi

mkdir -p "$OUT" "$HOME/Library/LaunchAgents"
"${INIT[@]}"
printf '%s\n' "$PLIST_BODY" > "$PLIST"
chmod 644 "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null || launchctl load "$PLIST"
printf 'Branch sync is on: every day at %02d:%02d (a missed run happens when the Mac wakes).\n' "$HOUR" "$MINUTE"
echo "Try it now without changing anything:  python3 $HERE/branch_sync.py --dry-run"
echo "Turn it off:                            bash $HERE/install.sh --uninstall"
