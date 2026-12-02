#!/usr/bin/env python3
"""Select source checks for an exact Git candidate; use --full for broad evidence."""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if __package__:
    from .nonfunctional import python_comment_only, presentation_copy_only, php_comment_only
else:
    from nonfunctional import python_comment_only, presentation_copy_only, php_comment_only

ROOT = Path(__file__).resolve().parents[1]
NATIVE = "plugin/ach_customizer/"
BRIDGE = "wordpress/ach-aapanel-bridge/"
MAIN = "ach_customizer_main"
UI = "test_plugin_contract.NativeUIContractTests"
IDENTITY = "test_plugin_contract.NativeIdentityTests"
PACKAGE = "test_plugin_contract.NativePackagingTests"
INSTALLER = "test_plugin_contract.NativeInstallerTests"
BRIDGE_RUNTIME = "test_wordpress_bridge.WordPressBridgeRuntimeTests"
BRIDGE_METADATA = "test_wordpress_bridge.WordPressBridgeMetadataTests"
BRIDGE_PACKAGE = "test_wordpress_bridge.WordPressBridgePackagingTests"
BRIDGE_CATALOG = "test_wordpress_bridge.WordPressBridgeCatalogTests"
# Keep in sync with the workflow's native paths-ignore. Neither package nor
# any test consumes these documentation/housekeeping paths.
DOC_PATHS = {"README.md", "AGENTS.md", BRIDGE + "README.md", ".gitignore"}


def documentation(path):
    return path in DOC_PATHS or path.startswith("docs/")


@dataclass
class Plan:
    python_tests: set[str] = field(default_factory=set)
    syntax: set[str] = field(default_factory=set)
    node: bool = False
    full: bool = False
    reasons: list[str] = field(default_factory=list)

    def broaden(self, reason):
        self.full = True
        self.reasons.append(reason)


def _words(path):
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", path.read_text(encoding="utf-8")))


def _dependents(seeds, graph):
    """Reverse reachability, including circular and test-helper dependencies."""
    affected = set(seeds)
    while True:
        added = {name for name, deps in graph.items() if deps & affected}
        if added <= affected:
            return affected
        affected.update(added)


def impact(root, changes, *, full=False):
    """changes: (Git status, repo-relative path); both sides of renames supplied."""
    plan = Plan(full=full)
    if full:
        return plan
    changes = [(s, p) for s, p in changes if not documentation(p)]
    if not changes:
        return plan
    plan.syntax = {path for _, path in changes if (root / path).is_file()
                   and Path(path).suffix in {".py", ".php", ".sh", ".cjs"}}
    if any(path in {".github/workflows/ci.yml", "scripts/check_changes.py",
                    "scripts/nonfunctional.py"} for _, path in changes):
        plan.broaden("validation mechanism changed")
        return plan

    native_files = {p.stem: p for p in (root / NATIVE).glob("*.py")}
    qa_files = {p.stem: p for p in (root / "scripts").glob("qa_*.py")}
    test_files = {p.stem: p for p in (root / "tests").glob("*.py")}
    graph = None

    def dependencies():
        nonlocal graph
        if graph is not None:
            return graph
        files = native_files | qa_files | test_files
        # Tests sometimes load modules by file path or mock target string. Scan
        # identifiers as well as imports so these dependencies aren't lost.
        graph = {name: _words(path) & files.keys() - {name}
                 for name, path in files.items()}
        # The native entrypoint is a hub importing every operation. Its own
        # changes affect all endpoint tests; an operation change must not, via
        # this hub alone, select every unrelated endpoint. Endpoint test modules
        # identify their feature through their imports, mock targets and fixtures.
        # Shared/unknown contracts receive broad evidence below.
        graph.pop(MAIN, None)
        # These two mixed contract files have independently selected classes.
        graph.pop("test_plugin_contract", None)
        graph.pop("test_wordpress_bridge", None)
        # Selector tests inspect the planner, not the production feature graph.
        graph.pop("test_check_changes", None)
        # Native endpoint calls may reach shared helpers without naming them in
        # the test module. These edges were observed by tracing the complete
        # native suite; keep them here rather than treating the main hub as
        # a dependency of every test for every leaf change.
        implicit = {
            "ach_customizer_activity": (
                "test_cache_policy", "test_fpm_policy", "test_large_selected_site_endpoints",
                "test_nginx_observation", "test_site_changes", "test_status_inspect",
                "test_status_tls", "test_status_unbound", "test_vhost_drift",
                "test_wp_settings", "test_wp_urls", "test_wp_xmlrpc",
            ),
            "ach_customizer_hosts": ("test_nginx_observation", "test_vhost_drift"),
            "ach_customizer_hosts_manage": ("test_hosts_inspect", "test_php_discovery"),
            "ach_customizer_monitor": ("test_hosts_inspect",),
            "ach_customizer_state": ("test_hosts_inspect",),
            "ach_customizer_wp_terminal": ("test_activity", "test_hosts_inspect"),
        }
        for helper, tests in implicit.items():
            for test in tests:
                if test in graph:
                    graph[test].add(helper)
        return graph

    test_names = {name for name in test_files if name.startswith("test_")}
    feature_tests = test_names - {
        "test_plugin_contract", "test_wordpress_bridge", "test_check_changes"
    }

    def select(seeds):
        affected = _dependents(seeds, dependencies())
        plan.python_tests.update(affected & feature_tests)
        return affected

    def native_all():
        plan.python_tests.update(feature_tests - {"test_qa_nginx_helper_241"})
        plan.python_tests.update({IDENTITY, UI, PACKAGE, INSTALLER})
        plan.node = True

    for status, path in changes:
        existing = root / path
        added_or_removed = status[0] != "M"
        if path == "achworks.yaml":
            # Koinon discovery metadata, not a packaged/runtime input.
            continue
        elif path == "LICENSE":
            plan.python_tests.update({PACKAGE, BRIDGE_PACKAGE, BRIDGE_METADATA})
        elif path == "scripts/build_plugin.py":
            plan.python_tests.update({PACKAGE, IDENTITY})
        elif path == "scripts/build_wordpress_bridge.py":
            plan.python_tests.update({BRIDGE_PACKAGE, BRIDGE_METADATA})
        elif path.startswith(NATIVE):
            rel = path.removeprefix(NATIVE)
            if path.endswith(".py") and "/" not in rel:
                if added_or_removed or existing.stem not in native_files:
                    native_all()
                    continue
                affected = select({existing.stem})
                if existing.stem == MAIN:
                    plan.python_tests.update({IDENTITY, UI})
                if existing.stem == "ach_customizer_fpm_auto":
                    plan.python_tests.add(UI)
                if existing.stem == "ach_customizer_cleanup":
                    plan.python_tests.add(INSTALLER)
                if existing.stem in {"ach_customizer_lifecycle", "ach_customizer_state"}:
                    plan.python_tests.add(INSTALLER)
                # Entry-point-only or otherwise unclassified native tests
                # need conservative evidence rather than being forgotten.
                for name in feature_tests:
                    if dependencies()[name] & native_files.keys() == {MAIN}:
                        plan.python_tests.add(name)
                if not affected & feature_tests and existing.stem != MAIN:
                    native_all()
            elif rel == "index.html":
                plan.node = True
                plan.python_tests.update({IDENTITY, UI})
            elif rel == "info.json":
                plan.node = True
                plan.python_tests.update({IDENTITY, PACKAGE})
            elif rel == "install.sh":
                plan.python_tests.add(INSTALLER)
            elif rel == "icon.png":
                plan.python_tests.update({"test_cleanup", PACKAGE})
            elif rel.startswith("status_pages/"):
                select({"ach_customizer_status_pages"})
                plan.python_tests.add(PACKAGE)
            else:
                native_all()
            if added_or_removed:
                plan.python_tests.add(PACKAGE)
        elif path.startswith(BRIDGE):
            rel = path.removeprefix(BRIDGE)
            if rel == "readme.txt":
                plan.python_tests.add(BRIDGE_METADATA + ".test_standard_wordpress_readme_matches_plugin_version")
                if added_or_removed:
                    plan.python_tests.add(BRIDGE_PACKAGE)
            elif rel.startswith("languages/"):
                plan.python_tests.add(BRIDGE_CATALOG)
                if rel.endswith(".mo"):
                    plan.python_tests.add(
                        BRIDGE_RUNTIME + ".test_admin_locale_rendering_preserves_brand_and_technical_values"
                    )
                if added_or_removed:
                    plan.python_tests.add(BRIDGE_PACKAGE)
            elif rel.endswith(".php"):
                plan.python_tests.update({BRIDGE_RUNTIME, BRIDGE_CATALOG})
                if rel == "ach-aapanel-bridge.php":
                    plan.python_tests.update({BRIDGE_METADATA, BRIDGE_PACKAGE})
                if rel == "includes/class-cache-invalidation.php":
                    plan.python_tests.add(
                        "test_cache_bridge.CacheBridgeManifestTests.test_native_manifest_round_trips_into_php_without_executing_metadata"
                    )
                if added_or_removed:
                    plan.python_tests.add(BRIDGE_PACKAGE)
            else:
                plan.python_tests.add("test_wordpress_bridge")
        elif path.startswith("scripts/qa_"):
            if existing.suffix == ".py":
                if added_or_removed or existing.stem not in qa_files:
                    plan.broaden("QA helper inventory changed: " + path)
                else:
                    select({existing.stem})
            elif existing.suffix == ".php" and path == "scripts/qa_nginx_helper_241.php":
                plan.python_tests.add("test_qa_nginx_helper_241")
            else:
                plan.broaden("unclassified QA helper: " + path)
        elif path == "tests/test_inventory_ui.cjs":
            plan.node = True
        elif path.startswith("tests/manual/"):
            # These are explicit real-browser/live-runtime acceptance tools.
            # Validate changed source syntax, never start native services here.
            if existing.is_file() and existing.suffix not in {".py", ".cjs", ".php", ".sh"}:
                plan.broaden("unclassified manual fixture: " + path)
        elif path == "tests/fixtures/native-well-known.conf":
            # Shared by Cache audit/management and PHP impact discovery.
            plan.python_tests.update({"test_cache_audit", "test_cache_manage", "test_monitor"})
        elif path.startswith("tests/") and existing.suffix == ".py" and existing.parent == root / "tests":
            if existing.stem in test_names:
                plan.python_tests.add(existing.stem)
            if existing.stem == "test_check_changes":
                continue
            affected = select({existing.stem})
            if not affected & feature_tests and existing.stem not in test_names:
                # A new, unknown helper can affect any test.
                plan.broaden("unclassified test helper: " + path)
        elif path.startswith("tests/") and not existing.exists() and path.endswith(".py"):
            # Deletions cannot hide affected imports; a removed helper
            # needs broad validation even if there is no file left to run.
            plan.broaden("removed test/helper: " + path)
        else:
            plan.broaden("unclassified change: " + path)
    return plan


def git_changes(base, head='HEAD'):
    raw = subprocess.check_output(
        ["git", "diff", "--name-status", "-z", "--no-renames", base, head, "--"],
        cwd=ROOT,
    ).decode("utf-8").split("\0")
    if raw[-1] != "" or len(raw[:-1]) % 2:
        raise ValueError("Unexpected Git change-list format")
    return list(zip(raw[0:-1:2], raw[1:-1:2]))


def source_changes(base, head="HEAD"):
    """Compare committed blobs; a mode/type/rename change is never copy-only."""
    changes = []
    for status, path in git_changes(base, head):
        if documentation(path):
            continue
        compare = (python_comment_only if path.endswith(".py") else
                   php_comment_only if path.endswith(".php") and path != BRIDGE + "ach-aapanel-bridge.php" else
                   presentation_copy_only if path == NATIVE + "index.html" else None)
        if status == "M" and compare:
            modes = [subprocess.check_output(
                ["git", "ls-tree", rev, "--", path], cwd=ROOT).split(b" ", 1)[0]
                for rev in (base, head)]
            if modes[0] == modes[1] and modes[0] in {b"100644", b"100755"}:
                before, after = (subprocess.check_output(
                    ["git", "show", rev + ":" + path], cwd=ROOT)
                    for rev in (base, head))
                if before != after and compare(before, after):
                    if path.endswith(".py"):
                        # The conservative dependency scanner also sees string
                        # and comment references. A changed named edge earns
                        # normal selection until explicitly reconciled.
                        names = rb"\b(?:ach_customizer_|test_|qa_|support_)[A-Za-z0-9_]+\b"
                        if set(re.findall(names, before)) != set(re.findall(names, after)):
                            changes.append((status, path))
                            continue
                    print("Presentation/comment-only:", path, flush=True)
                    continue
        changes.append((status, path))
    return changes


def _run(args, *, env=None):
    print("+", " ".join(map(str, args)), flush=True)
    subprocess.run(args, cwd=ROOT, env=env, check=True)


def _test_targets(plan):
    # A selected whole module subsumes its classes/methods.
    return [name for name in sorted(plan.python_tests)
            if not any(name.startswith(other + ".") for other in plan.python_tests
                       if name != other)]


def execute(plan, *, list_only=False):
    if plan.full:
        print("Full source checks:", "; ".join(plan.reasons) or "explicit request", flush=True)
        targets = ["discover", "-s", "tests", "-p", "test_*.py"]
        syntax = {str(p.relative_to(ROOT)) for directory in (NATIVE, "scripts", "tests")
                  for p in (ROOT / directory).rglob("*.py")}
        syntax.add(NATIVE + "install.sh")
        syntax.update(plan.syntax)
    else:
        targets = _test_targets(plan)
        syntax = plan.syntax.copy()
        print("Selected Python targets:", ", ".join(targets) or "none", flush=True)
    # Runtime tests already parse the embedded script and lint PHP.
    # Do not repeat those checks or build unused ZIPs after package tests.
    node = plan.full or plan.node
    if node:
        print("Selected Node tests: tests/test_inventory_ui.cjs", flush=True)
    print("Syntax checks:", ", ".join(sorted(syntax)) or "none", flush=True)
    if list_only:
        return
    php_tests = {"test_cache_bridge", "test_cache_wordpress", "test_qa_nginx_helper_241",
                 "test_wordpress_role_persistence", "test_wp_urls"}
    needs_php = (plan.full or any(t.split(".")[0] in php_tests for t in targets)
                 or any(t == "test_wordpress_bridge" or t.startswith(BRIDGE_RUNTIME)
                        for t in targets)
                 or any(path.endswith(".php") for path in syntax))
    if needs_php and not shutil.which("php"):
        raise RuntimeError("PHP CLI is required for the selected checks")
    if (plan.full or "test_qa_woocommerce_native_cache_runtime" in targets) and not shutil.which("openssl"):
        raise RuntimeError("OpenSSL is required for the selected TLS fixture checks")
    for path in sorted(syntax):
        source = ROOT / path
        if source.suffix == ".py":
            compile(source.read_bytes(), path, "exec")
        elif source.suffix == ".php":
            if path.startswith(BRIDGE) and (plan.full or BRIDGE_RUNTIME in targets
                                           or "test_wordpress_bridge" in targets):
                continue
            _run(["php", "-n", "-l", path])
        elif source.suffix == ".sh":
            _run(["sh", "-n", path])
        elif source.suffix == ".cjs" and not (node and path == "tests/test_inventory_ui.cjs"):
            _run(["node", "--check", path])
    if targets:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT / "tests") + os.pathsep + str(ROOT)
        args = [sys.executable, "-B", "-m", "unittest"]
        args.extend(targets)
        _run(args, env=env)
    if node:
        _run(["node", "--test", "tests/test_inventory_ui.cjs"])


def run_title(number, base, merge):
    return f"Source checks PR {number} base {base} merge {merge}"


def merge_parents(commit):
    raw = subprocess.check_output(
        ["git", "cat-file", "commit", commit], cwd=ROOT, text=True
    ).split("\n\n", 1)[0]
    return [line.removeprefix("parent ") for line in raw.splitlines()
            if line.startswith("parent ")]


def reusable_run(runs, *, number, base, before, workflow_id):
    prefix = f"Source checks PR {number} base {base} merge "
    for run in runs:
        title = run.get("display_title", "")
        merge = title.removeprefix(prefix)
        if (title.startswith(prefix) and re.fullmatch(r"[0-9a-f]{40}", merge)
                and run.get("workflow_id") == workflow_id
                and run.get("event") == "pull_request"
                and run.get("status") == "completed"
                and run.get("conclusion") == "success"
                and run.get("head_sha") == before):
            return run, merge
    return None


def previous_merge(event, *, token, repository, api_url):
    """Return verified previous integration identity, never just a branch tip."""
    pr = event["pull_request"]
    number, base, head = pr["number"], pr["base"]["sha"], pr["head"]["sha"]
    if merge_parents("HEAD") != [base, head]:
        raise RuntimeError("PR event and checked-out merge parents differ; use the current merge candidate")
    before = event.get("before", "")
    if (event.get("action") != "synchronize" or before == head
            or not re.fullmatch(r"[0-9a-f]{40}", before) or not token):
        return base
    try:
        url = f"{api_url}/repos/{repository}/actions/workflows/ci.yml"
        def get(url):
            request = Request(url, headers={"Authorization": "Bearer " + token,
                                            "Accept": "application/vnd.github+json"})
            with urlopen(request, timeout=15) as response:
                return json.load(response)
        workflow_id = get(url)["id"]
        query = urlencode({"event": "pull_request", "head_sha": before,
                           "status": "success", "per_page": 100})
        match = reusable_run(get(url + "/runs?" + query)["workflow_runs"],
                             number=number, base=base, before=before, workflow_id=workflow_id)
        if match:
            run, merge = match
            if subprocess.run(["git", "cat-file", "-e", merge + "^{commit}"],
                              cwd=ROOT, capture_output=True).returncode:
                subprocess.run(["git", "fetch", "--no-tags", "--depth=1", "origin", merge],
                               cwd=ROOT, check=True, capture_output=True, timeout=25)
            if merge_parents(merge) == [base, before]:
                print("Reusing unchanged inputs from:", run["html_url"], flush=True)
                print("Previous tested integration:", merge, flush=True)
                return merge
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"Prior integration evidence unavailable ({type(exc).__name__}); check PR impact.", flush=True)
    return base


def pr_base():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    return previous_merge(event, token=os.environ.get("GH_TOKEN", ""),
                          repository=os.environ["GITHUB_REPOSITORY"], api_url=os.environ["GITHUB_API_URL"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base", help="Compare this Git commit against checked-out HEAD")
    mode.add_argument("--full", action="store_true", help="Run all source tests")
    mode.add_argument("--pr", action="store_true", help="Check the PR integration delta, reusing verified prior evidence")
    parser.add_argument("--list", action="store_true", help="Print selection without running checks")
    args = parser.parse_args()
    base = pr_base() if args.pr else args.base
    execute(impact(ROOT, source_changes(base) if base else [], full=args.full),
            list_only=args.list)


if __name__ == "__main__":
    main()
