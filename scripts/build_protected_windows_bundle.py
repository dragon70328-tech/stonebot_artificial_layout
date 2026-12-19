"""Build the protected offline Codex/Windows bundle.

Production builds compile all first-party ``src`` modules with Cython and pack
built-in rules/profiles into an encrypted authenticated resource archive.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.protected_assets import encrypt_resource_map  # noqa: E402


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect_product_assets(project_root: Path) -> dict[str, bytes]:
    resources: dict[str, bytes] = {}
    for folder in ("rules", "drawing_profiles", "configs"):
        root = project_root / folder
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.json")):
            relative = path.relative_to(project_root).as_posix()
            resources[relative] = path.read_bytes()
    return resources


def _compile_first_party(
    project_root: Path,
    *,
    master_key: bytes,
) -> tempfile.TemporaryDirectory:
    temporary = tempfile.TemporaryDirectory(prefix="stonebot-cython-")
    app_root = Path(temporary.name) / "app"
    shutil.copytree(project_root / "src", app_root / "src")
    key_module = app_root / "src" / "_offline_asset_key.py"
    key_module.write_text(
        "import base64\n"
        f"RUNTIME_ASSET_KEY = base64.b64decode({base64.b64encode(master_key)!r})\n",
        encoding="utf-8",
    )
    source_files = sorted(
        path.relative_to(app_root).as_posix()
        for path in (app_root / "src").rglob("*.py")
    )
    setup_source = f"""
from setuptools import Extension, setup
from Cython.Build import cythonize

sources = {source_files!r}
extensions = [
    Extension(
        path[:-3].replace('/', '.'),
        [path],
    )
    for path in sources
]
setup(
    name='stonebot-protected-core',
    ext_modules=cythonize(
        extensions,
        compiler_directives={{
            'language_level': 3,
            'emit_code_comments': False,
            'profile': False,
            'linetrace': False,
        }},
        build_dir='build/cython',
        quiet=True,
    ),
)
"""
    (app_root / "setup.py").write_text(setup_source, encoding="utf-8")
    try:
        subprocess.run(
            [
                sys.executable,
                "setup.py",
                "build_ext",
                "--inplace",
            ],
            cwd=app_root,
            check=True,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except Exception:
        temporary.cleanup()
        raise
    for path in list(app_root.rglob("*")):
        if path.is_file() and path.suffix.lower() in {".py", ".pyc", ".c", ".pdb"}:
            path.unlink()
    shutil.rmtree(app_root / "build", ignore_errors=True)
    setup_file = app_root / "setup.py"
    if setup_file.exists():
        setup_file.unlink()
    return temporary


def _write_marketplace(
    project_root: Path,
    marketplace_root: Path,
) -> None:
    plugin_destination = (
        marketplace_root
        / "plugins"
        / "stonebot-artificial-stone-layout"
    )
    shutil.copytree(
        project_root / "integrations" / "codex_plugin",
        plugin_destination,
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "*.pyc",
            ".DS_Store",
            "Thumbs.db",
        ),
    )
    metadata_dir = marketplace_root / ".agents" / "plugins"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    marketplace = {
        "name": "stonebot-offline",
        "plugins": [
            {
                "name": "stonebot-artificial-stone-layout",
                "source": {
                    "source": "local",
                    "path": "./plugins/stonebot-artificial-stone-layout",
                },
                "policy": {
                    "installation": "AVAILABLE",
                    "authentication": "ON_USE",
                },
                "category": "Productivity",
            }
        ],
    }
    (metadata_dir / "marketplace.json").write_text(
        json.dumps(marketplace, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _zip_deterministic(staging_root: Path, output_zip: Path) -> None:
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        output_zip,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for path in sorted(staging_root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(staging_root).as_posix()
            info = zipfile.ZipInfo(relative, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())


def _patch_embedded_python_path(runtime_root: Path) -> None:
    """Make sibling app and site-packages importable in embedded Python."""
    pth_files = sorted(runtime_root.glob("python*._pth"))
    for pth_file in pth_files:
        lines = [
            line.strip()
            for line in pth_file.read_text(encoding="utf-8").splitlines()
        ]
        for required in ("Lib\\site-packages", "..\\..\\app"):
            if required not in lines:
                # Insert before ``import site`` when present.
                try:
                    index = lines.index("import site")
                except ValueError:
                    lines.append(required)
                else:
                    lines.insert(index, required)
        if "import site" not in lines:
            lines.append("import site")
        pth_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_protected_bundle(
    *,
    project_root: str | Path = PROJECT_ROOT,
    output_dir: str | Path,
    version: str,
    python_runtime: str | Path,
    license_public_key_file: str | Path,
    precompiled_app: str | Path | None = None,
    master_key: bytes | None = None,
) -> dict:
    project_root = Path(project_root).resolve()
    output_dir = Path(output_dir).resolve()
    python_runtime = Path(python_runtime).resolve()
    public_key_path = Path(license_public_key_file).resolve()
    if not (python_runtime / "python.exe").is_file():
        raise FileNotFoundError(
            f"embedded runtime must contain python.exe: {python_runtime}"
        )
    if not public_key_path.is_file():
        raise FileNotFoundError(public_key_path)
    if precompiled_app is not None and master_key is None:
        raise ValueError("precompiled_app requires an explicit master_key")
    if master_key is None:
        master_key = os.urandom(32)
    if len(master_key) != 32:
        raise ValueError("master_key must be 32 bytes")

    temporary_compile = None
    try:
        if precompiled_app is not None:
            app_source = Path(precompiled_app).resolve()
        else:
            temporary_compile = _compile_first_party(
                project_root,
                master_key=master_key,
            )
            app_source = Path(temporary_compile.name) / "app"
        leaked = [
            path
            for path in (app_source / "src").rglob("*")
            if path.is_file() and path.suffix.lower() in {".py", ".pyc"}
        ]
        if leaked:
            raise RuntimeError(
                "first-party source leaked into protected app: "
                + ", ".join(str(path) for path in leaked[:5])
            )

        staging = output_dir / f"StoneBot-{version}-windows-x64-offline"
        if staging.exists():
            shutil.rmtree(staging)
        payload = staging / "payload"
        payload.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_source, payload / "app")
        (payload / "app" / "tools").mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            project_root / "scripts" / "offline_license_client.py",
            payload / "app" / "tools" / "offline_license_client.py",
        )
        shutil.copytree(python_runtime, payload / "runtime" / "python")
        _patch_embedded_python_path(payload / "runtime" / "python")
        shutil.copy2(public_key_path, payload / "license-public-key.txt")
        resources = _collect_product_assets(project_root)
        encrypted = encrypt_resource_map(resources, master_key)
        (payload / "assets.pak").write_text(
            json.dumps(encrypted, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        _write_marketplace(project_root, staging / "marketplace")
        windows_root = project_root / "packaging" / "windows"
        for name in (
            "install.ps1",
            "uninstall.ps1",
            "verify.ps1",
            "activate.ps1",
            "stonebot-activate.cmd",
        ):
            shutil.copy2(windows_root / name, staging / name)

        files = {}
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(staging).as_posix()
            files[relative] = {
                "sha256": _sha256(path),
                "size": path.stat().st_size,
            }
        package_digest = hashlib.sha256(
            json.dumps(
                files,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        release = {
            "schema_version": 1,
            "product": "stonebot-windows-x64-offline",
            "version": version,
            "python": "3.10.11",
            "package_digest": package_digest,
            "files": files,
        }
        (staging / "release.json").write_text(
            json.dumps(release, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        output_zip = (
            output_dir
            / f"StoneBot-{version}-windows-x64-offline.zip"
        )
        _zip_deterministic(staging, output_zip)
        return {
            "zip": str(output_zip),
            "zip_sha256": _sha256(output_zip),
            "zip_size": output_zip.stat().st_size,
            "package_digest": package_digest,
            "files": len(files),
        }
    finally:
        if temporary_compile is not None:
            temporary_compile.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a protected StoneBot Windows x64 offline ZIP."
    )
    parser.add_argument("--version", required=True)
    parser.add_argument("--output-dir", default=str(PROJECT_ROOT / "dist"))
    parser.add_argument("--python-runtime", required=True)
    parser.add_argument("--license-public-key-file", required=True)
    parser.add_argument("--master-key-file")
    parser.add_argument(
        "--precompiled-app",
        help="Test/CI only; production builds omit this and compile with Cython.",
    )
    args = parser.parse_args(argv)
    master_key = (
        base64.b64decode(Path(args.master_key_file).read_text().strip())
        if args.master_key_file
        else None
    )
    result = build_protected_bundle(
        output_dir=args.output_dir,
        version=args.version,
        python_runtime=args.python_runtime,
        license_public_key_file=args.license_public_key_file,
        precompiled_app=args.precompiled_app,
        master_key=master_key,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
