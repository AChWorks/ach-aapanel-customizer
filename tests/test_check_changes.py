"""Regression checks for validation routing, not repeated product tests."""
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace
import json
import io
import shutil
import subprocess
import tempfile
from pathlib import Path
from scripts.check_changes import (
    ROOT, NATIVE, BRIDGE, impact, reusable_run, run_title, _test_targets, previous_merge, merge_parents, source_changes, DOC_PATHS,
    IDENTITY, UI, PACKAGE, INSTALLER, BRIDGE_RUNTIME, BRIDGE_METADATA,
    BRIDGE_PACKAGE, BRIDGE_CATALOG,
)
from scripts.nonfunctional import python_comment_only, php_comment_only, presentation_copy_only


class ValidationRoutingTests(unittest.TestCase):
    def plan(self, *paths):
        return impact(ROOT, [("M", path) for path in paths])

    def test_docs_are_not_source_checks(self):
        for path in ("README.md", "AGENTS.md", "docs/PROJECT-SPEC.md",
                     "docs/evidence/a.json", BRIDGE + "README.md", ".gitignore"):
            with self.subTest(path=path):
                p = self.plan(path)
                self.assertFalse(p.full or p.node or p.syntax or p.python_tests)
        self.assertFalse(impact(ROOT, []).python_tests)
        p = self.plan("achworks.yaml")
        self.assertFalse(p.full or p.node or p.syntax or p.python_tests)

    def test_native_ui_only(self):
        p = self.plan(NATIVE + "index.html")
        self.assertEqual(p.python_tests, {IDENTITY, UI})
        self.assertTrue(p.node)
        self.assertFalse(p.full)

    def test_bridge_readme_is_packaged_metadata(self):
        p = self.plan(BRIDGE + "readme.txt")
        self.assertEqual(p.python_tests, {BRIDGE_METADATA + ".test_standard_wordpress_readme_matches_plugin_version"})
        self.assertFalse(p.node or p.full)

    def test_bridge_catalog_only(self):
        p = self.plan(BRIDGE + "languages/ach-aapanel-bridge-fa_IR.mo")
        self.assertEqual(p.python_tests, {
            BRIDGE_CATALOG,
            BRIDGE_RUNTIME + ".test_admin_locale_rendering_preserves_brand_and_technical_values",
        })
        self.assertFalse(p.node or p.full)
        self.assertEqual(self.plan(BRIDGE + "languages/ach-aapanel-bridge-fa_IR.po").python_tests,
                         {BRIDGE_CATALOG})

    def test_native_installer_and_packager_are_independent(self):
        self.assertEqual(self.plan(NATIVE + "install.sh").python_tests, {INSTALLER})
        self.assertEqual(self.plan("scripts/build_plugin.py").python_tests, {PACKAGE, IDENTITY})
        self.assertEqual(self.plan("scripts/build_wordpress_bridge.py").python_tests,
                         {BRIDGE_PACKAGE, BRIDGE_METADATA})

    def test_shared_and_leaf_module_dependencies(self):
        p = self.plan(NATIVE + "ach_customizer_wp_urls.py")
        self.assertIn("test_wp_urls", p.python_tests)
        self.assertNotIn("test_wordpress_bridge", p.python_tests)
        self.assertNotIn("test_status_tls", p.python_tests)
        self.assertFalse(p.node or p.full)
        p = self.plan(NATIVE + "ach_customizer_activity.py")
        self.assertIn("test_status_tls", p.python_tests)
        self.assertIn("test_wp_urls", p.python_tests)
        self.assertNotIn("test_wordpress_bridge", p.python_tests)
        self.assertFalse(p.full)
        p = self.plan(NATIVE + "ach_customizer_wp_terminal.py")
        self.assertIn("test_hosts_inspect", p.python_tests)
        self.assertIn("test_activity", p.python_tests)

    def test_test_helper_and_manual_scope(self):
        p = self.plan("tests/support_clock.py")
        self.assertTrue({"test_nginx_security", "test_status_extension",
                         "test_status_unbound", "test_wp_xmlrpc", "test_status_tls", "test_status_stopped"} <= p.python_tests)
        self.assertFalse(p.node or p.full)
        p = self.plan("tests/manual/control_alignment_browser.cjs")
        self.assertFalse(p.python_tests or p.node or p.full)
        self.assertEqual(p.syntax, {"tests/manual/control_alignment_browser.cjs"})

    def test_shared_well_known_fixture_selects_all_automated_consumers(self):
        fixture = "tests/fixtures/native-well-known.conf"
        for status in ("M", "D"):
            with self.subTest(status=status):
                plan = impact(ROOT, [(status, fixture)])
                self.assertEqual(plan.python_tests,
                                 {"test_cache_audit", "test_cache_manage", "test_monitor"})
                self.assertFalse(plan.full or plan.node or plan.syntax)

    def test_unknown_and_validation_changes_get_broad_checks(self):
        for path in ("scripts/check_changes.py", "scripts/nonfunctional.py", ".github/workflows/ci.yml", "unknown.ini"):
            self.assertTrue(self.plan(path).full, path)
        self.assertTrue(impact(ROOT, [], full=True).full)

    def test_delete_or_rename_of_native_source_is_not_docs_only(self):
        p = impact(ROOT, [("D", NATIVE + "deleted.py"), ("A", "docs/deleted.md")])
        self.assertIn(PACKAGE, p.python_tests)
        self.assertTrue(p.node)
        self.assertTrue(impact(ROOT, [("D", "tests/removed_helper.py")]).full)
        self.assertTrue(impact(ROOT, [("D", "scripts/qa_removed.py")]).full)

    def test_no_duplicate_module_class_or_method_targets(self):
        p = self.plan("tests/test_wordpress_bridge.py", BRIDGE + "readme.txt")
        self.assertEqual(_test_targets(p), ["test_wordpress_bridge"])

    def test_docs_plus_source_only_select_source(self):
        self.assertEqual(self.plan("README.md", NATIVE + "install.sh"),
                         self.plan(NATIVE + "install.sh"))


class PriorEvidenceTests(unittest.TestCase):
    before, base, head, merge = ("a"*40, "b"*40, "c"*40, "d"*40)

    def setUp(self):
        self.good = dict(workflow_id=123, event="pull_request", status="completed",
                         conclusion="success", head_sha=self.before,
                         display_title=run_title(7, self.base, self.merge),
                         html_url="https://github.com/owner/repo/actions/runs/1")
        self.kwargs = dict(number=7, base=self.base, before=self.before, workflow_id=123)

    def test_requires_same_exact_success(self):
        self.assertEqual(reusable_run([self.good], **self.kwargs), (self.good, self.merge))
        for key, value in (("workflow_id", 456), ("event", "push"),
                           ("status", "in_progress"), ("conclusion", "cancelled"),
                           ("head_sha", self.head), ("display_title", run_title(8, self.base, self.merge)),
                           ("display_title", run_title(7, self.head, self.merge)),
                           ("display_title", run_title(7, self.base, "invalid"))):
            with self.subTest(key=key, value=value):
                self.assertIsNone(reusable_run([dict(self.good, **{key:value})], **self.kwargs))
        self.assertIsNone(reusable_run([], **self.kwargs))

    def test_previous_integration_identity_and_fallback(self):
        event = {"action": "synchronize", "before": self.before,
                 "pull_request": {"number": 7, "base": {"sha": self.base},
                                  "head": {"sha": self.head}}}
        def response(value):
            obj = MagicMock()
            obj.__enter__.return_value = io.StringIO(json.dumps(value))
            return obj
        kwargs = dict(token="test-only", repository="owner/repo", api_url="https://api.github.com")
        for parents, expected in (([self.base, self.before], self.merge),
                                  ([self.head, self.before], self.base)):
            with self.subTest(parents=parents), patch(
                    "scripts.check_changes.merge_parents",
                    side_effect=[[self.base, self.head], parents]), patch(
                    "scripts.check_changes.subprocess.run",
                    return_value=SimpleNamespace(returncode=0)), patch(
                    "scripts.check_changes.urlopen", side_effect=[
                        response({"id":123}), response({"workflow_runs":[self.good]})
                    ]):
                self.assertEqual(previous_merge(event, **kwargs), expected)
        with patch("scripts.check_changes.merge_parents", return_value=[self.base, self.before]):
            with self.assertRaisesRegex(RuntimeError, "merge parents differ"):
                previous_merge(event, **kwargs)
        with patch("scripts.check_changes.merge_parents", return_value=[self.base, self.head]), patch(
                "scripts.check_changes.urlopen", side_effect=OSError("unavailable")):
            self.assertEqual(previous_merge(event, **kwargs), self.base)
        with patch("scripts.check_changes.merge_parents", return_value=[self.base, self.head]), patch(
                "scripts.check_changes.subprocess.run",
                side_effect=[SimpleNamespace(returncode=1), subprocess.CalledProcessError(1, "fetch")]), patch(
                "scripts.check_changes.urlopen", side_effect=[
                    response({"id":123}), response({"workflow_runs":[self.good]})
                ]):
            self.assertEqual(previous_merge(event, **kwargs), self.base)

    def test_workflow_document_exclusions_match_selector(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        block = workflow.split("paths-ignore:", 1)[1].split("workflow_dispatch:", 1)[0]
        paths = {line.strip().removeprefix("- ").strip("'")
                 for line in block.splitlines() if line.strip().startswith("- ")}
        self.assertEqual(paths, DOC_PATHS | {"docs/**"})


class ContentOnlyTests(unittest.TestCase):
    def test_python_comments_not_strings_directives_or_logic(self):
        old = b"x = '# literal'\n"
        self.assertTrue(python_comment_only(old, b"# human note\n" + old))
        for candidate in (b"x = '# different'\n", b"x = 1\n", b"x = '# literal' # type: ignore\n",
                          b"#!/usr/bin/env python3\n" + old, b"  " + old):
            with self.subTest(candidate=candidate):
                self.assertFalse(python_comment_only(old, candidate))

    @unittest.skipUnless(shutil.which("php"), "PHP CLI unavailable")
    def test_php_comments_preserve_metadata_and_executable_tokens(self):
        old = b"<?php\nfunction x() { return '# literal'; }"
        self.assertTrue(php_comment_only(old, b"<?php\n// human note\nfunction x() { return '# literal'; }"))
        for candidate in (old.replace(b"literal", b"different"),
                          old.replace(b"function", b"/** annotation */ function"),
                          old.replace(b"function", b"function invalid(")):
            self.assertFalse(php_comment_only(old, candidate))

    def test_button_label_is_only_literal_text(self):
        old = b'<button type="button" id="x">Old &amp; label</button><script>const x="old";</script>'
        self.assertTrue(presentation_copy_only(old, old.replace(b"Old &amp; label", b"New label")))
        for candidate in (old.replace(b'id="x"', b'id="y"'), old.replace(b'type="button"', b'type="submit"'),
                          old.replace(b"Old &amp; label", b"<strong>New</strong>"),
                          old.replace(b"Old &amp; label", b"   "), old.replace(b'const x="old"', b'const x="new"')):
            with self.subTest(candidate=candidate):
                self.assertFalse(presentation_copy_only(old, candidate))
        fake = b'<textarea><button type="button">Old</button></textarea>'
        self.assertFalse(presentation_copy_only(fake, fake.replace(b"Old", b"New")))
        # Representative control, independent of shipped editorial wording.
        control = (b'<div class="ach-controls"><button id="guard-preview" type="button" '
                   b'disabled data-ach-disabled-help="Select a site.">')
        suffix = b'</button></div><script>const control = "guard-preview";</script>'
        previous = control + b"Check readiness" + suffix
        for label in (b"Inspect site", b"Review &amp; continue", b"Check again"):
            with self.subTest(label=label):
                changed = control + label + suffix
                self.assertTrue(previous != changed)
                self.assertTrue(presentation_copy_only(previous, changed))
                self.assertFalse(presentation_copy_only(
                    previous, changed.replace(b" disabled ", b" ")))
                previous = changed
        self.assertTrue(presentation_copy_only(b"<h4>Old</h4>", b"<h4>New</h4>"))
        self.assertFalse(presentation_copy_only(b"<h4>Old</h4>", b"<h3>New</h3>"))
        self.assertFalse(presentation_copy_only(b'<h4 id="status">Old</h4>',
                                                b'<h4 id="status">New</h4>'))

    def test_git_committed_delta_content_mode_and_mixed_changes(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, text=True).strip()
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            module = root / "example.py"
            ui = root / NATIVE / "index.html"
            ui.parent.mkdir(parents=True)
            module.write_text("x = 1\n")
            ui.write_text('<button type="button">Old</button>')
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            module.write_text("# comment\nx = 1\n")
            ui.write_text('<button type="button">New</button>')
            git("add", ".")
            git("commit", "-qm", "copy")
            prior = git("rev-parse", "HEAD")
            with patch("scripts.check_changes.ROOT", root):
                self.assertEqual(source_changes(base), [])
                module.write_text("# comment\nx = 2\n")
                git("add", ".")
                git("commit", "-qm", "functional")
                self.assertEqual(source_changes(prior), [("M", "example.py")])
                self.assertEqual(source_changes(base), [("M", "example.py")])
                prev = git("rev-parse", "HEAD")
                module.chmod(0o755)
                git("add", ".")
                git("commit", "-qm", "mode")
                self.assertEqual(source_changes(prev), [("M", "example.py")])

    def test_incremental_delta_between_real_merge_commit_trees(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, text=True).strip()
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            (root / "one.py").write_text("x = 1\n")
            (root / "two.py").write_text("y = 1\n")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            (root / "one.py").write_text("x = 2\n")
            git("commit", "-qam", "first functional change")
            first = git("rev-parse", "HEAD")
            merged_first = git("commit-tree", git("rev-parse", "HEAD^{tree}"),
                               "-p", base, "-p", first, "-m", "first integration")
            (root / "two.py").write_text("y = 2\n")
            git("commit", "-qam", "second functional change")
            second = git("rev-parse", "HEAD")
            merged_second = git("commit-tree", git("rev-parse", "HEAD^{tree}"),
                                "-p", base, "-p", second, "-m", "second integration")
            with patch("scripts.check_changes.ROOT", root):
                self.assertEqual(merge_parents(merged_first), [base, first])
                self.assertEqual(merge_parents(merged_second), [base, second])
                self.assertEqual(source_changes(base, merged_second),
                                 [("M", "one.py"), ("M", "two.py")])
                self.assertEqual(source_changes(merged_first, merged_second),
                                 [("M", "two.py")])
