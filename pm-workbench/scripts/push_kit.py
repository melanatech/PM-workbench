#!/usr/bin/env python3
"""Push the public kit and the internal productivity-suite repo with one command.

The internal tree is built from this kit by the company layer's manifest and transforms
(`company/export-manifest.json`, `company/transforms/`, kept in the internal repo's working copy).
This script reuses that code. It builds the tree in a temp folder, runs the internal-build checks,
and only then commits and pushes. Nothing here changes the public kit.

Usage:
  python3 scripts/push_kit.py --dry-run                  # build and check the internal tree only (the default); push nothing
  python3 scripts/push_kit.py --message "what changed"   # check, then commit and push the internal repo only
  python3 scripts/push_kit.py --dry-run --include-public # also check the public kit; push nothing
  python3 scripts/push_kit.py --message "..." --include-public --public-only  # only when the PM explicitly asks

The public repo (melanatech/PM-workbench) is never committed to or pushed unless `--include-public`
is given. `--internal-only` is still accepted and is the default.

Options:
  --skip-full-suite  dry run only: run a short list of test files in place of the whole suite. A real push
                     always runs the whole suite. `--no-tests` is refused.
  --internal-repo    the internal repo's working copy (default ~/productivity-suite)
  --company-root     the company layer (default <internal repo>/company)
  --keep DIR         keep the built tree in DIR for inspection (dry run)

Every check must pass before either repo is committed. A failure stops the run with a non-zero exit.
"""
from __future__ import annotations

import argparse
import filecmp
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

KIT = Path(__file__).resolve().parents[1]
DEFAULT_INTERNAL_REPO = Path.home() / "productivity-suite"

# The four documents a new user reads first. They get the link check and the zero-hit scan for the old editor.
FRONT_DOOR_DOCS = ("README.md", "GETTING-STARTED.md", "BENEFITS.md", "company/TOOLS.md")
# A real push refuses these while they still hold a to-fill placeholder.
PLACEHOLDER = "[NEEDS INPUT"
PLACEHOLDER_DOCS = ("README.md", "GETTING-STARTED.md")
# Files in the internal repo's working copy that the build never owns: the hand-kept company layer.
PRESERVE = ("company/", "company-staging/", ".git/")
# The short list `--skip-full-suite` runs in a dry run.
FAST_TEST_FILES = ("test_companion_prompts.py", "test_brain_fallback.py", "test_rules_index.py")
MAX_LINES = 15


class PushError(RuntimeError):
    pass


@dataclass
class Check:
    name: str
    problems: list = field(default_factory=list)
    note: str = ""
    warning: bool = False  # problems are reported but do not stop a dry run

    @property
    def ok(self) -> bool:
        return not self.problems or self.warning


# ---------------------------------------------------------------- loading the company layer

def load_company(company_root: Path):
    """Import the company layer's manifest builder and the removed-workflow transform."""
    transforms = Path(company_root) / "transforms"
    if not (transforms / "apply_manifest.py").is_file():
        raise PushError(f"company layer not found: {transforms}/apply_manifest.py (use --company-root)")
    if str(transforms) not in sys.path:
        sys.path.insert(0, str(transforms))
    import apply_manifest  # noqa: E402
    import removed_workflows  # noqa: E402
    return apply_manifest, removed_workflows


def load_generic_check(kit: Path):
    """The kit's own personal-data scanner, loaded from the kit being pushed."""
    path = Path(kit) / "scripts" / "check_kit_generic.py"
    spec = importlib.util.spec_from_file_location("push_kit_check_generic", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- checks on a built tree (each returns problems)

def check_manifest_valid(am, manifest: dict, company: Path) -> list:
    return list(am.validate(manifest, company))


def check_strip_in_kit(kit: Path, manifest: dict) -> list:
    """Every `strip` path must exist in the public kit, so a renamed file cannot quietly survive."""
    return [f"strip path not in the public kit (renamed?): {rel}" for rel in manifest["strip"] if not (Path(kit) / rel).exists()]


def check_strip_gone(tree: Path, manifest: dict) -> list:
    """No stripped path, and none of the paths that sit outside the kit folder, is in the built tree."""
    paths = manifest["strip"] + manifest["strip_optional"] + manifest["strip_repo_root"]
    return [f"stripped path is in the built tree: {rel}" for rel in paths if (Path(tree) / rel).exists()]


def check_removed_references(tree: Path, am, rw, manifest: dict) -> list:
    """No text, link, menu row, routes entry or prompt names a removed workflow or skill."""
    problems = list(rw.scan(Path(tree)))
    problems += [hit for hit in am.scan_must_not_contain(Path(tree), manifest) if hit.startswith("removed_names:")]
    return problems


def check_tests_use_no_removed_file(tree: Path, manifest: dict) -> list:
    """No remaining test names a removed script or test file."""
    tree = Path(tree)
    names = [Path(rel) for rel in manifest["strip"] if rel.endswith(".py")]
    problems: list = []
    for test in sorted((tree / "tests").rglob("*.py")) if (tree / "tests").is_dir() else []:
        text = test.read_text(encoding="utf-8", errors="replace")
        for name in names:
            if re.search(rf"\b{re.escape(name.stem)}\b", text):
                problems.append(f"{test.relative_to(tree).as_posix()} names the removed file {name.as_posix()}")
    return problems


def check_no_old_editor(tree: Path, am, manifest: dict) -> list:
    """The manifest's allowlist scan for readers of the old editor's folder, plus zero hits for its name in the front-door docs."""
    tree = Path(tree)
    problems = list(am.scan_cursor_residue(tree, manifest))
    for rel in FRONT_DOOR_DOCS:
        path = tree / rel
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").split("\n"), 1):
            if re.search(r"cursor", line, re.I):
                problems.append(f"front-door doc names the editor: {rel}:{number}")
    return problems


def check_no_chat_tooling(tree: Path, am, manifest: dict) -> list:
    """No chat plugin, server or tool reference. The Slackbot, Rovo and Copilot paste-ready prompts stay."""
    return [hit for hit in am.scan_must_not_contain(Path(tree), manifest) if hit.startswith("chat_tooling:")]


def private_term_files(kit: Path, am, manifest: dict, workdir: Path):
    """Write two term files: the strict list, and the list for the company layer's own docs.

    The company list also drops the manifest's `company_allowed_terms` (internal tools and channel names that
    only the company layer's docs may name). Returns both paths and the allowed terms that match no line.
    """
    source = Path(kit) / manifest["must_not_contain"]["private_terms_file"]
    if not source.is_file():
        raise PushError(f"the private terms file is missing, so the personal-data check cannot run: {source}")
    text = source.read_text(encoding="utf-8")
    company_only = set(manifest.get("company_allowed_terms", []))
    strict = Path(workdir) / "terms-strict.txt"
    company = Path(workdir) / "terms-company.txt"
    strict.write_text(am.filtered_terms(text, manifest), encoding="utf-8")
    kept = [line for line in am.filtered_terms(text, manifest, examples=True).split("\n") if line.strip() not in company_only]
    company.write_text("\n".join(kept), encoding="utf-8")
    lines = {line.strip() for line in text.split("\n")}
    stale = list(am.unmatched_allowed_terms(text, manifest)) + [term for term in sorted(company_only) if term not in lines]
    return strict, company, stale


def check_personal_data(tree: Path, ckg, strict_terms: list, company_terms: list, exempt: list) -> list:
    """No personal name, email, account id, token or local path anywhere in the tree.

    Files under `company/` may name the company's orgs, tools, channels and internal hosts (the manifest's
    allowed terms, the company-only terms, and the hostname pattern). A git remote address is not a person's email.
    """
    tree = Path(tree)
    problems: list = []
    for path in ckg.tree_files(tree.resolve()):
        rel = path.relative_to(tree.resolve()).as_posix()
        if any(rel == item or rel.startswith(item) for item in exempt):
            continue
        in_company = rel.startswith("company/")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for number, label, found in ckg.scan_text(text, company_terms if in_company else strict_terms):
            if label == "email address" and found.lower().startswith("git@"):
                continue
            if in_company and label == "internal hostname":
                continue
            problems.append(f"{rel}:{number}: {found!r} ({label})")
    return problems


def check_rules_index(tree: Path) -> list:
    """Run the built tree's own rules-index check. The four rules for doing what was asked must be present."""
    script = Path(tree) / "scripts" / "check_rules_index.py"
    if not script.is_file():
        return []
    done = subprocess.run([sys.executable, str(script), "--root", str(tree)], capture_output=True, text=True,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    if done.returncode == 0:
        return []
    return [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()] or ["check_rules_index.py failed"]


def _slug(text: str) -> str:
    return re.sub(r"[^\w\- ]", "", re.sub(r"[`*_]", "", text.strip().lower())).replace(" ", "-")


def heading_anchors(text: str) -> set:
    anchors: set = set()
    seen: dict = {}
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not re.match(r"^#{1,6}\s", line):
            continue
        slug = _slug(line.lstrip("#"))
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


def check_links(tree: Path, docs=FRONT_DOOR_DOCS) -> list:
    """Every relative markdown link, and every #anchor, in the front-door docs resolves in the built tree."""
    tree = Path(tree)
    problems: list = []
    for doc in docs:
        path = tree / doc
        if not path.is_file():
            problems.append(f"front-door doc is missing: {doc}")
            continue
        text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"^(https?:|mailto:)", target):
                continue
            file_part, _, anchor = target.partition("#")
            resolved = (path.parent / file_part).resolve() if file_part else path
            if not resolved.exists():
                problems.append(f"{doc}: {target} (file not found)")
            elif anchor and resolved.suffix == ".md" and anchor not in heading_anchors(resolved.read_text(encoding="utf-8")):
                problems.append(f"{doc}: {target} (no such heading)")
    return problems


def find_placeholders(tree: Path) -> list:
    hits: list = []
    for rel in PLACEHOLDER_DOCS:
        path = Path(tree) / rel
        if path.is_file():
            for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
                if PLACEHOLDER in line:
                    hits.append(f"{rel}:{number}: {line.strip()[:110]}")
    return hits


# ---------------------------------------------------------------- tests

def run_unittest(tree: Path, pattern: str = "test*.py") -> tuple:
    """Run unittest discovery in `tree/tests` once, in this order, in one process. Returns (problems, summary)."""
    done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern],
                          cwd=str(tree), capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    lines = done.stderr.strip().splitlines()
    summary = next((line for line in reversed(lines) if line.startswith("Ran ")), "")
    status = lines[-1] if lines else ""
    if done.returncode == 0:
        return [], f"{summary}; {status}".strip("; ")
    failing = [line for line in lines if line.startswith(("FAIL:", "ERROR:"))]
    by_module: dict = {}
    for line in failing:
        match = re.search(r"\((?:unittest\.loader\._FailedTest|(?:[\w.]*\.)?(test_\w+)(?:\.\w+)?)\)", line)
        key = match.group(1) if match and match.group(1) else re.sub(r"^\w+: (\w+).*", r"\1", line)
        by_module[key] = by_module.get(key, 0) + 1
    counts = [f"{count} failing in {name}" for name, count in sorted(by_module.items(), key=lambda item: -item[1])]
    return (counts + failing[:30]) or [status or "unittest failed"], f"{summary}; {status}".strip("; ")


def init_scratch_git(tree: Path) -> bool:
    """Make the temp build a git folder (no commit), because some kit tests ask git which files are tracked."""
    if (Path(tree) / ".git").exists():
        return True
    try:
        return subprocess.run(["git", "init", "-q"], cwd=str(tree), capture_output=True).returncode == 0
    except OSError:
        return False


def run_test_suite(tree: Path, skip_full_suite: bool) -> tuple:
    """The whole suite, or in a dry run only, the short list. Returns (problems, note)."""
    if not skip_full_suite:
        return run_unittest(tree)
    problems: list = []
    ran: list = []
    for name in FAST_TEST_FILES:
        if (Path(tree) / "tests" / name).is_file():
            found, _ = run_unittest(tree, name)
            problems += [f"{name}: {line}" for line in found]
            ran.append(name)
    if not ran:
        problems.append("none of the short-list test files are in the tree: " + ", ".join(FAST_TEST_FILES))
    return problems, f"full suite SKIPPED (dry run, --skip-full-suite); ran {len(ran)} test files: {', '.join(ran)}"


def check_public_generic(kit: Path) -> list:
    done = subprocess.run([sys.executable, str(Path(kit) / "scripts" / "check_kit_generic.py")], cwd=str(kit),
                          capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    if done.returncode == 0:
        return []
    return [line.strip() for line in done.stdout.splitlines() if line.strip()][:200] or ["check_kit_generic.py failed"]


# ---------------------------------------------------------------- what would change in the internal repo

def _files(root: Path, skip_prefixes=()) -> dict:
    found: dict = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            if rel.startswith(".git/") or rel.startswith(tuple(skip_prefixes)):
                continue
            found[rel] = path
    return found


def diff_summary(built: Path, working: Path, preserve=PRESERVE) -> dict:
    built_files = _files(built)
    working_files = _files(working, preserve) if Path(working).is_dir() else {}
    new, changed, unchanged = [], [], 0
    for rel, path in built_files.items():
        target = working_files.get(rel) or (Path(working) / rel if (Path(working) / rel).is_file() else None)
        if target is None:
            new.append(rel)
        elif filecmp.cmp(path, target, shallow=False):
            unchanged += 1
        else:
            changed.append(rel)
    removed = [rel for rel in working_files if rel not in built_files]
    return {"new": new, "changed": changed, "unchanged": unchanged, "removed": removed}


def sync_tree(built: Path, working: Path, preserve=PRESERVE) -> dict:
    """Copy the built tree into the internal repo's working copy. Files the build no longer produces are removed,
    except the hand-kept company layer."""
    summary = diff_summary(built, working, preserve)
    for rel in summary["new"] + summary["changed"]:
        target = Path(working) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(built) / rel, target)
    for rel in summary["removed"]:
        (Path(working) / rel).unlink()
    for folder in sorted((p for p in Path(working).rglob("*") if p.is_dir() and ".git" not in p.parts), reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()
    return summary


# ---------------------------------------------------------------- the run

def build_and_check(kit: Path, company_root: Path, internal_repo: Path, skip_full_suite: bool, dry_run: bool,
                    keep: Optional[Path] = None) -> tuple:
    """Build the internal tree and run every internal-build check. Returns (checks, facts)."""
    am, rw = load_company(company_root)
    manifest = am.load(Path(company_root) / "export-manifest.json")
    checks: list = []
    facts: dict = {"removed": [], "files": 0, "diff": None}

    checks.append(Check("manifest valid", check_manifest_valid(am, manifest, Path(company_root))))
    checks.append(Check("every strip path exists in the public kit", check_strip_in_kit(kit, manifest)))
    if not all(check.ok for check in checks):
        return checks, facts

    workdir = Path(tempfile.mkdtemp(prefix="push-kit-"))
    try:
        tree = workdir / "tree"
        try:
            facts["removed"] = list(am.build(kit, tree, manifest, Path(company_root)))
        except Exception as exc:  # the transforms raise their own error types; any of them stops the run
            checks.append(Check("build the internal tree", [f"{type(exc).__name__}: {exc}"]))
            return checks, facts
        facts["files"] = len(_files(tree))
        checks.append(Check("build the internal tree", note=f"{facts['files']} files, {len(facts['removed'])} paths removed"))
        checks.append(Check("stripped paths are gone", check_strip_gone(tree, manifest)))
        checks.append(Check("removed-reference check", check_removed_references(tree, am, rw, manifest)))
        checks.append(Check("no remaining test names a removed file", check_tests_use_no_removed_file(tree, manifest)))
        checks.append(Check("no old-editor residue outside the allowlist, none in front-door docs", check_no_old_editor(tree, am, manifest)))
        checks.append(Check("no chat plugin, server or tool reference", check_no_chat_tooling(tree, am, manifest)))

        ckg = load_generic_check(kit)
        strict_file, company_file, stale = private_term_files(kit, am, manifest, workdir)
        personal = check_personal_data(tree, ckg, ckg.load_terms(strict_file), ckg.load_terms(company_file), manifest["check_exempt_paths"])
        personal += [f"allowed term matches no private-terms line (stale): {term}" for term in stale]
        checks.append(Check("personal-data check", personal))
        checks.append(Check("rules index check", check_rules_index(tree)))
        checks.append(Check("front-door links and anchors resolve", check_links(tree)))
        checks.append(Check("no to-fill placeholder left in README or GETTING-STARTED", find_placeholders(tree), warning=dry_run))

        init_scratch_git(tree)
        problems, note = run_test_suite(tree, skip_full_suite)
        checks.append(Check("tests on the built tree", problems, note))
        facts["diff"] = diff_summary(tree, Path(internal_repo))
        if keep:
            shutil.copytree(tree, keep, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return checks, facts


def public_checks(kit: Path, skip_full_suite: bool) -> list:
    checks = [Check("public kit: generic check", check_public_generic(kit))]
    problems, note = run_test_suite(kit, skip_full_suite)
    checks.append(Check("public kit: tests", problems, note))
    return checks


def report(checks: list, facts: dict, dry_run: bool) -> str:
    lines = ["push_kit " + ("dry run" if dry_run else "run"), ""]
    for check in checks:
        status = "PASS" if not check.problems else ("WARN" if check.warning else "FAIL")
        lines.append(f"  {status}  {check.name}" + (f"  [{check.note}]" if check.note else ""))
        for problem in check.problems[:MAX_LINES]:
            lines.append(f"          {problem}")
        if len(check.problems) > MAX_LINES:
            lines.append(f"          ... and {len(check.problems) - MAX_LINES} more")
    if facts.get("files"):
        lines += ["", f"Built tree: {facts['files']} files. Removed from the public kit: {len(facts['removed'])} paths"]
        lines += [f"  - {rel}" for rel in facts["removed"]]
    diff = facts.get("diff")
    if diff:
        lines += ["", "Against the internal repo working copy: "
                  f"{len(diff['new'])} new, {len(diff['changed'])} changed, {diff['unchanged']} unchanged, "
                  f"{len(diff['removed'])} would be removed"]
        lines += [f"  changed: {rel}" for rel in diff["changed"][:MAX_LINES]]
        lines += [f"  would be removed: {rel}" for rel in diff["removed"][:MAX_LINES]]
    failed = [check.name for check in checks if not check.ok]
    lines += ["", ("FAILED: " + "; ".join(failed)) if failed else "All checks passed."]
    return "\n".join(lines)


# ---------------------------------------------------------------- committing and pushing

def run_command(command: list, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(cwd), capture_output=True, text=True)


def _git(runner: Callable, repo: Path, *args: str) -> str:
    done = runner(["git", *args], repo)
    if done.returncode != 0:
        raise PushError(f"git {' '.join(args)} failed in {repo}: {(done.stderr or done.stdout).strip()[:300]}")
    return (done.stdout or "").strip()


def commit_and_push(runner: Callable, repo: Path, message: str) -> str:
    """Commit everything in `repo` on main and push it. Returns the commit hash."""
    # `symbolic-ref` names the branch even before the first commit; `rev-parse --abbrev-ref HEAD` fails there.
    if _git(runner, repo, "symbolic-ref", "--short", "HEAD") != "main":
        raise PushError(f"{repo} is not on main; push_kit pushes main only")
    _git(runner, repo, "add", "-A")
    if runner(["git", "diff", "--cached", "--quiet"], repo).returncode != 0:
        _git(runner, repo, "commit", "-m", message)
    _git(runner, repo, "push", "origin", "main")
    return _git(runner, repo, "rev-parse", "HEAD")


def publish(kit: Path, internal_repo: Path, tree: Optional[Path], message: str, do_public: bool, do_internal: bool,
            runner: Callable = run_command) -> list:
    """Push after every check passed. Public first; the internal commit message names the public commit."""
    done: list = []
    public_hash = ""
    if do_public:
        top = Path(_git(runner, kit, "rev-parse", "--show-toplevel"))
        public_hash = commit_and_push(runner, top, message)
        done.append(f"public repo pushed at {public_hash}")
    elif do_internal:
        public_hash = _git(runner, kit, "rev-parse", "HEAD")
    if do_internal:
        if not (Path(internal_repo) / ".git").exists():
            raise PushError(f"{internal_repo} is not a git repo yet; create the internal repo first")
        sync_tree(tree, Path(internal_repo))
        internal_hash = commit_and_push(runner, Path(internal_repo), f"{message}\n\nPublic kit commit: {public_hash}")
        done.append(f"internal repo pushed at {internal_hash}")
    return done


# ---------------------------------------------------------------- command line

def parse_args(argv: list):
    parser = argparse.ArgumentParser(description="Build, check and push the public kit and the internal repo.", allow_abbrev=False)
    parser.add_argument("--message", "-m", help="commit message (required unless --dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="build and check; commit and push nothing")
    parser.add_argument("--include-public", action="store_true",
                        help="also check, commit and push the public repo; only when the PM explicitly asks")
    parser.add_argument("--public-only", action="store_true", help="with --include-public: the public repo only")
    parser.add_argument("--internal-only", action="store_true", help="the internal repo only (the default)")
    parser.add_argument("--skip-full-suite", action="store_true", help="dry run only: run a short list of test files")
    parser.add_argument("--no-tests", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--internal-repo", type=Path, default=DEFAULT_INTERNAL_REPO)
    parser.add_argument("--company-root", type=Path)
    parser.add_argument("--keep", type=Path)
    return parser, parser.parse_args(argv)


def main(argv: list, runner: Callable = run_command) -> int:
    parser, args = parse_args(argv)
    if args.no_tests:
        print("--no-tests is not allowed: every push runs the tests.", file=sys.stderr)
        return 2
    if args.skip_full_suite and not args.dry_run:
        print("--skip-full-suite is for a dry run only; a push always runs the whole suite.", file=sys.stderr)
        return 2
    if args.public_only and args.internal_only:
        print("Choose --public-only or --internal-only, not both.", file=sys.stderr)
        return 2
    if args.include_public and args.internal_only:
        print("Choose --include-public or --internal-only, not both.", file=sys.stderr)
        return 2
    if args.public_only and not args.include_public:
        print("--public-only needs --include-public: the public repo is only touched when the PM explicitly asks.", file=sys.stderr)
        return 2
    if not args.dry_run and not args.message:
        print("--message is required unless --dry-run.", file=sys.stderr)
        return 2
    do_public, do_internal = args.include_public, not args.public_only
    company_root = args.company_root or (args.internal_repo / "company")
    checks: list = []
    facts: dict = {}
    publish_dir = None
    keep = args.keep
    if do_internal and not args.dry_run:
        publish_dir = Path(tempfile.mkdtemp(prefix="push-kit-publish-"))
        keep = publish_dir / "tree"  # the checked tree is the one that gets pushed
    try:
        if do_public:
            checks += public_checks(KIT, args.skip_full_suite)
        if do_internal:
            built_checks, facts = build_and_check(KIT, company_root, args.internal_repo, args.skip_full_suite, args.dry_run, keep)
            checks += built_checks
        print(report(checks, facts, args.dry_run))
        if not all(check.ok for check in checks):
            return 1
        if args.dry_run:
            return 0
        for line in publish(KIT, args.internal_repo, keep, args.message, do_public, do_internal, runner):
            print(line)
    except PushError as exc:
        print(f"push_kit stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        if publish_dir:
            shutil.rmtree(publish_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
