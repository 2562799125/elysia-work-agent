"""Discover and validate installable Worker control packages.

The default package format is deliberately declarative. A package contains an
``agent_plugin.json`` file and describes one or more CLI-backed Agent
controls. Loading a package only adds an :class:`AgentAdapter` to this Worker
process. It never replaces ``worker.py`` or ``agent_runner.py`` and a broken
package is recorded and skipped without stopping the Worker.

Trusted Python entry points are supported for future controls, but are opt-in
through ``AGENT_ENABLE_PYTHON_PLUGINS=1``. The declarative format is the
recommended route because it keeps package loading separate from the Worker
control loop.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


PLUGIN_SCHEMA_VERSION = 1
PLUGIN_MANIFEST = "agent_plugin.json"
PLUGIN_ENTRYPOINT_GROUPS = ("agent_workbench.plugins", "multi_agent_workbench.plugins")
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,119}$")
BACKEND_ID_RE = re.compile(r"^cli:[a-z0-9][a-z0-9_.-]{1,119}$")
PLACEHOLDERS = {"{prompt}", "{test_command}"}


@dataclass
class PluginRecord:
    """A non-secret result for one package discovery attempt."""

    plugin_id: str
    name: str = ""
    version: str = ""
    source: str = ""
    status: str = "loaded"
    error: str = ""
    backends: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.plugin_id,
            "name": self.name,
            "version": self.version,
            "source": self.source,
            "status": self.status,
            "error": self.error,
            "backends": list(self.backends),
        }


class PluginValidationError(ValueError):
    """Raised when a package manifest is invalid."""


def default_plugin_dirs() -> list[Path]:
    """Return the local package directories in deterministic order."""
    configured = os.getenv("AGENT_PLUGIN_DIRS", "").strip()
    if configured:
        values = [Path(item).expanduser() for item in configured.split(os.pathsep) if item.strip()]
    else:
        configured_one = os.getenv("AGENT_PLUGIN_DIR", "").strip()
        values = [Path(configured_one).expanduser()] if configured_one else []
    # The Worker distribution owns this directory. Packages placed here are
    # independent of the core source files and can be copied by an installer.
    values.append(Path(__file__).resolve().parent / "plugins")
    result: list[Path] = []
    seen: set[str] = set()
    for value in values:
        resolved = value.resolve()
        if str(resolved) not in seen:
            seen.add(str(resolved))
            result.append(resolved)
    return result


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _allowlist() -> set[str] | None:
    raw = os.getenv("AGENT_PLUGIN_ALLOWLIST", "").strip()
    if not raw:
        return None
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _check_allowed(plugin_id: str) -> None:
    allowed = _allowlist()
    if allowed is not None and plugin_id.lower() not in allowed:
        raise PluginValidationError("plugin is not in AGENT_PLUGIN_ALLOWLIST")


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PluginValidationError(f"cannot read manifest: {exc}") from exc
    if not isinstance(data, dict):
        raise PluginValidationError("manifest must be a JSON object")
    if data.get("schema_version", PLUGIN_SCHEMA_VERSION) != PLUGIN_SCHEMA_VERSION:
        raise PluginValidationError(f"unsupported schema_version: {data.get('schema_version')}")
    plugin_id = str(data.get("id", "")).strip().lower()
    if not PLUGIN_ID_RE.fullmatch(plugin_id):
        raise PluginValidationError("id must contain 2-120 lowercase letters, digits, '.', '_' or '-'")
    if not isinstance(data.get("backends", []), list) or not data.get("backends"):
        raise PluginValidationError("backends must be a non-empty array")
    _check_allowed(plugin_id)
    return data


def _replace_placeholders(value: str, prompt: str, test_command: str) -> str:
    return str(value).replace("{prompt}", prompt).replace("{test_command}", test_command)


def _manifest_adapters(manifest: Mapping[str, Any]) -> tuple[Any, list[str]]:
    """Build all adapters first so one invalid entry causes no partial load."""
    # Imported lazily to avoid a module cycle during agent_runner startup.
    try:
        from .agent_runner import AgentAdapter
    except ImportError:  # pragma: no cover - direct worker.py execution
        from agent_runner import AgentAdapter

    adapters: list[Any] = []
    backend_ids: list[str] = []
    for raw in manifest.get("backends", []):
        if not isinstance(raw, dict):
            raise PluginValidationError("each backend must be an object")
        backend_id = str(raw.get("id", "")).strip().lower()
        if not BACKEND_ID_RE.fullmatch(backend_id):
            raise PluginValidationError(f"invalid backend id: {backend_id}")
        executable = str(raw.get("executable", "")).strip()
        if not executable or "\x00" in executable:
            raise PluginValidationError(f"invalid executable for {backend_id}")
        raw_args = raw.get("args", ["{prompt}"])
        if not isinstance(raw_args, list) or not raw_args or any(not isinstance(x, str) for x in raw_args):
            raise PluginValidationError(f"args for {backend_id} must be a non-empty string array")
        if any("\x00" in x for x in raw_args):
            raise PluginValidationError(f"args for {backend_id} contain NUL")
        unknown = {token for arg in raw_args for token in re.findall(r"\{[^{}]+\}", arg)} - PLACEHOLDERS
        if unknown:
            raise PluginValidationError(f"unsupported placeholders for {backend_id}: {sorted(unknown)}")
        label = str(raw.get("label") or manifest.get("name") or backend_id).strip()
        if not label:
            label = backend_id

        def build_args(prompt: str, test_command: str, *, executable=executable, raw_args=tuple(raw_args)) -> list[str]:
            return [executable, *[_replace_placeholders(arg, prompt, test_command) for arg in raw_args]]

        adapters.append(AgentAdapter(backend_id, label, executable, build_args))
        backend_ids.append(backend_id)
    return adapters, backend_ids


def _load_manifest_package(
    manifest_path: Path,
    register: Callable[[Any], Any],
    existing_ids: set[str],
) -> PluginRecord:
    try:
        manifest = _read_manifest(manifest_path)
        plugin_id = str(manifest["id"]).lower()
    except Exception as exc:
        record = PluginRecord(f"invalid:{manifest_path.parent.name}", source=str(manifest_path.parent), status="error", error=str(exc))
        return record
    record = PluginRecord(plugin_id, str(manifest.get("name") or plugin_id), str(manifest.get("version") or ""), str(manifest_path.parent))
    try:
        adapters, backend_ids = _manifest_adapters(manifest)
        if len(set(backend_ids)) != len(backend_ids):
            raise PluginValidationError("backend ids must be unique within a package")
        duplicate = [item for item in backend_ids if item in existing_ids]
        if duplicate:
            raise PluginValidationError(f"backend already registered: {', '.join(duplicate)}")
        for adapter in adapters:
            register(adapter)
            existing_ids.add(adapter.backend_id)
        record.backends = backend_ids
        return record
    except Exception as exc:
        record.status = "error"
        record.error = str(exc)
        return record


def _manifest_paths(directories: Iterable[Path]) -> list[Path]:
    paths: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        direct = directory / PLUGIN_MANIFEST
        if direct.is_file():
            paths.append(direct)
        for child in sorted(directory.iterdir(), key=lambda item: item.name.lower()):
            if child.is_dir() and (child / PLUGIN_MANIFEST).is_file():
                paths.append(child / PLUGIN_MANIFEST)
    return paths


def _archive_paths(directories: Iterable[Path]) -> list[Path]:
    paths: list[Path] = []
    for directory in directories:
        if directory.is_dir():
            paths.extend(sorted(directory.glob("*.zip"), key=lambda item: item.name.lower()))
    return paths


def _load_entrypoint_plugins(register: Callable[[Any], Any], existing_ids: set[str]) -> list[PluginRecord]:
    if not _truthy_env("AGENT_ENABLE_PYTHON_PLUGINS"):
        return []
    records: list[PluginRecord] = []
    for group in PLUGIN_ENTRYPOINT_GROUPS:
        try:
            entrypoints = importlib.metadata.entry_points()
            selected = entrypoints.select(group=group) if hasattr(entrypoints, "select") else entrypoints.get(group, [])
        except Exception as exc:
            records.append(PluginRecord(f"entrypoints:{group}", source=group, status="error", error=str(exc)))
            continue
        for entrypoint in selected:
            plugin_id = str(getattr(entrypoint, "name", "")).strip().lower() or f"entrypoint-{uuid.uuid4().hex[:8]}"
            record = PluginRecord(plugin_id, source=f"entrypoint:{group}:{entrypoint.name}")
            try:
                _check_allowed(plugin_id)
                loaded = entrypoint.load()
                context = _EntryPointContext(register, existing_ids)
                result = loaded(context) if callable(loaded) else getattr(loaded, "register")(context)
                if isinstance(result, Mapping):
                    record.name = str(result.get("name") or plugin_id)
                    record.version = str(result.get("version") or "")
                    record.backends = [str(x) for x in result.get("backends", [])]
                record.status = "loaded"
            except Exception as exc:
                record.status = "error"
                record.error = str(exc)
            records.append(record)
    return records


class _EntryPointContext:
    def __init__(self, register: Callable[[Any], Any], existing_ids: set[str]) -> None:
        self._register = register
        self._existing_ids = existing_ids

    def register_agent_adapter(self, adapter: Any) -> Any:
        backend_id = str(getattr(adapter, "backend_id", "")).strip().lower()
        if not BACKEND_ID_RE.fullmatch(backend_id):
            raise PluginValidationError("Python plugin backend ids must match cli:<name>")
        if backend_id in self._existing_ids:
            raise PluginValidationError(f"backend already registered: {backend_id}")
        result = self._register(adapter)
        self._existing_ids.add(backend_id)
        return result


def load_installed_plugins(
    plugin_dirs: Iterable[str | os.PathLike[str]] | None = None,
    register: Callable[[Any], Any] | None = None,
    existing_ids: set[str] | None = None,
) -> list[PluginRecord]:
    """Load all installed packages and return per-package diagnostics.

    This function is intentionally best-effort. It catches errors per package,
    and a bad manifest or missing executable never prevents built-in backends
    or other plugins from being available.
    """
    if register is None:
        try:
            from .agent_runner import AGENT_ADAPTERS, register_agent_adapter
        except ImportError:  # pragma: no cover - direct worker.py execution
            from agent_runner import AGENT_ADAPTERS, register_agent_adapter
        register = register_agent_adapter
        existing_ids = existing_ids if existing_ids is not None else set(AGENT_ADAPTERS)
    else:
        existing_ids = existing_ids if existing_ids is not None else set()

    directories = [Path(item).expanduser().resolve() for item in plugin_dirs] if plugin_dirs is not None else default_plugin_dirs()
    records: list[PluginRecord] = []
    # A ZIP copied into the plugin directory is treated as an install request.
    # install_package validates every archive member and replaces only the
    # package's own directory, so a broken archive cannot touch core files.
    for archive in _archive_paths(directories):
        try:
            install_package(archive, archive.parent)
        except Exception as exc:
            records.append(PluginRecord(f"invalid:{archive.stem}", source=str(archive), status="error", error=str(exc)))
    records.extend(_load_manifest_package(path, register, existing_ids) for path in _manifest_paths(directories))
    records.extend(_load_entrypoint_plugins(register, existing_ids))
    return records


def install_package(package: str | os.PathLike[str], target_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Install a manifest package atomically into the Worker plugin directory.

    Only the package directory is changed. Core Worker files are never a valid
    extraction target. ZIP paths are checked before extraction to prevent path
    traversal. The next Worker registration automatically discovers the package.
    """
    source = Path(package).expanduser().resolve()
    target_root = Path(target_dir).expanduser().resolve() if target_dir else default_plugin_dirs()[0]
    target_root.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        manifest_path = source / PLUGIN_MANIFEST
        manifest = _read_manifest(manifest_path)
        staged = Path(tempfile.mkdtemp(prefix=".plugin-stage-", dir=str(target_root)))
        try:
            shutil.copytree(source, staged / source.name, dirs_exist_ok=True)
            destination = target_root / str(manifest["id"]).lower()
            _atomic_replace_directory(staged / source.name, destination)
        finally:
            shutil.rmtree(staged, ignore_errors=True)
        return {"ok": True, "id": manifest["id"], "path": str(destination)}

    if not source.is_file() or source.suffix.lower() != ".zip":
        raise ValueError("package must be a directory or .zip file")
    with zipfile.ZipFile(source) as archive:
        members = archive.namelist()
        safe_members = [_safe_zip_member(name) for name in members]
        manifest_member = next((name for name in safe_members if name == PLUGIN_MANIFEST or name.endswith("/" + PLUGIN_MANIFEST)), None)
        if not manifest_member:
            raise ValueError(f"{PLUGIN_MANIFEST} not found in package")
        raw = archive.read(members[safe_members.index(manifest_member)])
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("package manifest is invalid JSON") from exc
        # Validate a temporary manifest with the same rules used at startup.
        staged = Path(tempfile.mkdtemp(prefix=".plugin-stage-", dir=str(target_root)))
        try:
            archive.extractall(staged)
            candidates = list(staged.rglob(PLUGIN_MANIFEST))
            if not candidates:
                raise ValueError("package manifest could not be extracted")
            validated = _read_manifest(candidates[0])
            package_root = candidates[0].parent
            destination = target_root / str(validated["id"]).lower()
            _atomic_replace_directory(package_root, destination)
        finally:
            shutil.rmtree(staged, ignore_errors=True)
    return {"ok": True, "id": manifest.get("id", ""), "path": str(destination)}


def _safe_zip_member(name: str) -> str:
    value = str(name).replace("\\", "/")
    path = Path(value)
    if value.startswith("/") or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"unsafe ZIP path: {name}")
    return value.rstrip("/")


def _atomic_replace_directory(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve():
        raise ValueError("package destination cannot be its source")
    temporary = destination.parent / f".{destination.name}.install-{uuid.uuid4().hex}"
    backup = destination.parent / f".{destination.name}.previous-{uuid.uuid4().hex}"
    shutil.copytree(source, temporary, dirs_exist_ok=True)
    try:
        if destination.exists():
            os.replace(destination, backup)
        os.replace(temporary, destination)
    except Exception:
        if not destination.exists() and backup.exists():
            os.replace(backup, destination)
        raise
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
        shutil.rmtree(backup, ignore_errors=True)


def _command_line(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install a Multi-Agent Worker plugin package")
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install", help="install a directory or ZIP package")
    install.add_argument("package")
    install.add_argument("--target", default="")
    args = parser.parse_args(argv)
    if args.command == "install":
        print(json.dumps(install_package(args.package, args.target or None), ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":  # pragma: no cover - convenience CLI
    raise SystemExit(_command_line())
