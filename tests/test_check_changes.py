"""Regression checks for validation routing, not repeated product tests."""
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace
import json
import io
from scripts.check_changes import (
    ROOT, NATIVE, BRIDGE, impact, reusable_run, run_title, _test_targets, pr_reuse, DOC_PATHS,
    IDENTITY, UI, PACKAGE, INSTALLER, BRIDGE_RUNTIME, BRIDGE_METADATA,
    BRIDGE_PACKAGE, BRIDGE_CATALOG,
)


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

    def test_native_ui_only(self):
        p = self.plan(NATIVE + "index.html")
        self.assertEqual(p.python_tests, {IDENTITY, UI})
        self.assertTrue(p.node)
        self.assertFalse(p.full)

    def test_bridge_readme_is_packaged_metadata(self):
        p = self.plan(BRIDGE + "readme.txt")
        self.assertEqual(p.python_tests, {BRIDGE_METADATA, BRIDGE_PACKAGE})
        self.assertFalse(p.node or p.full)

    def test_bridge_catalog_only(self):
        p = self.plan(BRIDGE + "languages/ach-aapanel-bridge-fa_IR.mo")
        self.assertEqual(p.python_tests, {
            BRIDGE_CATALOG, BRIDGE_PACKAGE,
            BRIDGE_RUNTIME + ".test_admin_locale_rendering_preserves_brand_and_technical_values",
        })
        self.assertFalse(p.node or p.full)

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
                         "test_status_unbound", "test_wp_xmlrpc"} <= p.python_tests)
        self.assertFalse(p.node or p.full)
        p = self.plan("tests/manual/control_alignment_browser.cjs")
        self.assertFalse(p.python_tests or p.node or p.full)
        self.assertEqual(p.syntax, {"tests/manual/control_alignment_browser.cjs"})

    def test_unknown_and_validation_changes_get_broad_checks(self):
        for path in ("scripts/check_changes.py", ".github/workflows/ci.yml", "unknown.ini"):
            self.assertTrue(self.plan(path).full, path)
        self.assertTrue(impact(ROOT, [], full=True).full)

    def test_delete_or_rename_of_native_source_is_not_docs_only(self):
        p = impact(ROOT, [("D", NATIVE + "deleted.py"), ("A", "docs/deleted.md")])
        self.assertIn(PACKAGE, p.python_tests)
        self.assertTrue(p.node)
        self.assertTrue(impact(ROOT, [("D", "tests/removed_helper.py")]).full)

    def test_no_duplicate_module_class_or_method_targets(self):
        p = self.plan("tests/test_wordpress_bridge.py", BRIDGE + "readme.txt")
        self.assertEqual(_test_targets(p), ["test_wordpress_bridge"])

    def test_docs_plus_source_only_select_source(self):
        self.assertEqual(self.plan("README.md", NATIVE + "install.sh"),
                         self.plan(NATIVE + "install.sh"))


class PriorEvidenceTests(unittest.TestCase):
    def test_requires_same_exact_success(self):
        before, base = "a" * 40, "b" * 40
        good = dict(workflow_id=123, event="pull_request", status="completed",
                    conclusion="success", head_sha=before,
                    display_title=run_title(7, base))
        kwargs = dict(number=7, base=base, before=before, workflow_id=123)
        self.assertEqual(reusable_run([good], **kwargs), good)
        for key, value in (("workflow_id", 456), ("event", "push"),
                           ("status", "in_progress"), ("conclusion", "cancelled"),
                           ("head_sha", "c"*40), ("display_title", run_title(8, base)),
                           ("display_title", run_title(7, "c"*40))):
            with self.subTest(key=key, value=value):
                self.assertIsNone(reusable_run([dict(good, **{key:value})], **kwargs))
        self.assertIsNone(reusable_run([], **kwargs))


    def test_pr_reuse_only_when_code_and_integration_base_unchanged(self):
        before, base, head = "a"*40, "b"*40, "c"*40
        event = {"action": "synchronize", "before": before,
                 "pull_request": {"number": 7, "base": {"sha": base},
                                  "head": {"sha": head}}}
        good = dict(workflow_id=123, event="pull_request", status="completed",
                    conclusion="success", head_sha=before,
                    display_title=run_title(7, base))
        def response(value):
            obj = MagicMock()
            obj.__enter__.return_value = io.StringIO(json.dumps(value))
            return obj
        kwargs = dict(token="test-only", repository="owner/repo",
                      api_url="https://api.github.com")
        with patch("scripts.check_changes.subprocess.check_output",
                   return_value=base+" "+head), patch(
                       "scripts.check_changes.subprocess.run",
                       return_value=SimpleNamespace(returncode=0)), patch(
                       "scripts.check_changes.git_changes",
                       return_value=[("M", "README.md")]) as diff, patch(
                       "scripts.check_changes.urlopen", side_effect=[
                           response({"id":123}), response({"workflow_runs":[good]})
                       ]) as api:
            self.assertEqual(pr_reuse(event, **kwargs), good)
            diff.assert_called_once_with(before, head)
            self.assertEqual(api.call_count, 2)
        with patch("scripts.check_changes.subprocess.check_output",
                   return_value=base+" "+head), patch(
                       "scripts.check_changes.subprocess.run",
                       return_value=SimpleNamespace(returncode=0)), patch(
                       "scripts.check_changes.git_changes",
                       return_value=[("M", NATIVE+"install.sh")]), patch(
                       "scripts.check_changes.urlopen") as api:
            self.assertIsNone(pr_reuse(event, **kwargs))
            api.assert_not_called()
        with patch("scripts.check_changes.subprocess.check_output",
                   return_value="d"*40+" "+head):
            with self.assertRaisesRegex(RuntimeError, "merge parents differ"):
                pr_reuse(event, **kwargs)
        with patch("scripts.check_changes.subprocess.check_output",
                   return_value=base+" "+head), patch(
                       "scripts.check_changes.subprocess.run",
                       return_value=SimpleNamespace(returncode=0)), patch(
                       "scripts.check_changes.git_changes",
                       return_value=[("M", "README.md")]), patch(
                       "scripts.check_changes.urlopen", side_effect=OSError("unavailable")):
            self.assertIsNone(pr_reuse(event, **kwargs))

    def test_workflow_document_exclusions_match_selector(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        block = workflow.split("paths-ignore:", 1)[1].split("workflow_dispatch:", 1)[0]
        paths = {line.strip().removeprefix("- ").strip("'")
                 for line in block.splitlines() if line.strip().startswith("- ")}
        self.assertEqual(paths, DOC_PATHS | {"docs/**"})
