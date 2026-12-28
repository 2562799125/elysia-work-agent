"""Tests for isolated, declarative Worker control packages."""
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from master.main import backend_from_worker_registration
from worker.agent_runner import AgentAdapter
from worker.plugin_loader import install_package, load_installed_plugins


class PluginLoaderTests(unittest.TestCase):
    def _manifest(self, plugin_id="demo-control"):
        return {
            "schema_version": 1,
            "id": plugin_id,
            "name": "Demo Control",
            "version": "1.2.3",
            "backends": [{
                "id": f"cli:{plugin_id}",
                "label": "Demo Control",
                "executable": "demo-control",
                "args": ["--prompt", "{prompt}", "--test", "{test_command}"],
            }],
        }

    def test_manifest_load_isolated_and_builds_argv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "demo" / "agent_plugin.json").parent.mkdir()
            (root / "demo" / "agent_plugin.json").write_text(json.dumps(self._manifest()), encoding="utf-8")
            registry = {}
            records = load_installed_plugins([root], register=lambda adapter: registry.setdefault(adapter.backend_id, adapter), existing_ids=set())
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].status, "loaded")
            adapter = registry["cli:demo-control"]
            self.assertIsInstance(adapter, AgentAdapter)
            self.assertEqual(adapter.build_args("修复空指针", "pytest -q"),
                             ["demo-control", "--prompt", "修复空指针", "--test", "pytest -q"])

    def test_bad_package_does_not_block_other_package(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bad" / "agent_plugin.json").parent.mkdir()
            (root / "bad" / "agent_plugin.json").write_text("{}", encoding="utf-8")
            (root / "good" / "agent_plugin.json").parent.mkdir()
            (root / "good" / "agent_plugin.json").write_text(json.dumps(self._manifest("good-control")), encoding="utf-8")
            registry = {}
            records = load_installed_plugins([root], register=lambda adapter: registry.setdefault(adapter.backend_id, adapter), existing_ids=set())
            self.assertEqual([record.status for record in records], ["error", "loaded"])
            self.assertEqual(list(registry), ["cli:good-control"])

    def test_zip_install_is_atomic_and_stays_in_plugin_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "demo.zip"
            manifest = json.dumps(self._manifest("zip-control"), ensure_ascii=False).encode()
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("bundle/agent_plugin.json", manifest)
                archive.writestr("bundle/NOTICE", "demo")
            target = root / "plugins"
            result = install_package(package, target)
            self.assertTrue(result["ok"])
            self.assertEqual((target / "zip-control" / "agent_plugin.json").read_bytes(), manifest)
            self.assertFalse((target / "agent_plugin.json").exists())

    def test_zip_dropped_in_plugin_directory_is_loaded_on_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "auto.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("bundle/agent_plugin.json", json.dumps(self._manifest("auto-control")))
            plugin_dir = root / "plugins"
            plugin_dir.mkdir()
            shutil.copy2(package, plugin_dir / package.name)
            registry = {}
            records = load_installed_plugins([plugin_dir], register=lambda adapter: registry.setdefault(adapter.backend_id, adapter), existing_ids=set())
            self.assertEqual([record.status for record in records], ["loaded"])
            self.assertTrue((plugin_dir / "auto-control" / "agent_plugin.json").is_file())

    def test_master_accepts_remote_worker_capability_without_importing_it(self):
        backend = backend_from_worker_registration(
            {"agent_mode": "cli", "agent_cli": "remote-control"},
            [{"id": "cli:remote-control", "label": "Remote Control"}],
        )
        self.assertEqual(backend, "cli:remote-control")

