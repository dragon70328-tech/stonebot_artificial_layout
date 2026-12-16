"""Build a downloadable DeepSeek Harness plugin tarball for local StoneBot."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from integrations.deepseek_harness.make_local_plugin import (  # noqa: E402
    materialize_plugin,
)


def _default_python(project_root: Path) -> Path:
    if (project_root / ".venv" / "Scripts" / "python.exe").is_file():
        return project_root / ".venv" / "Scripts" / "python.exe"
    if (project_root / ".venv" / "bin" / "python").is_file():
        return project_root / ".venv" / "bin" / "python"
    return Path(sys.executable)


def build_plugin_tarball(
    *,
    project_root: Path,
    python: Path,
    data_root: Path,
    logo: Path,
    output_dir: Path,
    tool_profile: str = "workflow",
    force: bool = False,
) -> tuple[Path, Path]:
    """Materialize one machine and pack it as a DSH-installable npm tarball."""
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="stonebot_dsh_build_",
        dir=output_dir,
    ) as temporary:
        package = materialize_plugin(
            Path(temporary) / "package",
            python=python,
            tool_profile=tool_profile,
            project_root=project_root,
            data_root=data_root,
            logo=logo,
        )
        manifest = json.loads(
            (package / "package.json").read_text(encoding="utf-8")
        )
        name = str(manifest["name"])
        version = str(manifest["version"])
        tarball = output_dir / f"{name}-{version}.tgz"
        expanded = output_dir / f"{name}-{version}"
        if not force:
            if tarball.exists() or expanded.exists():
                raise FileExistsError(
                    f"build output already exists in {output_dir}; pass --force"
                )
        if expanded.exists():
            if (
                expanded.resolve().parent != output_dir
                or expanded.parent.resolve() != output_dir
            ):
                raise RuntimeError(
                    f"unsafe expanded package target: {expanded}"
                )
            shutil.rmtree(expanded)

        files = sorted(
            path for path in package.rglob("*") if path.is_file()
        )
        buffer = io.BytesIO()
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=buffer,
            compresslevel=9,
            mtime=0,
        ) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                for source in files:
                    relative = source.relative_to(package).as_posix()
                    payload = source.read_bytes()
                    info = tarfile.TarInfo(f"package/{relative}")
                    info.size = len(payload)
                    info.mode = 0o644
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    archive.addfile(info, io.BytesIO(payload))
        tarball.write_bytes(buffer.getvalue())
        shutil.copytree(package, expanded)
    return tarball, expanded


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Build a downloadable DSH plugin package for the local StoneBot "
            "project."
        )
    )
    parser.add_argument(
        "--project-root",
        default=str(PROJECT_ROOT),
        help="Local StoneBot project directory (default: this repository).",
    )
    parser.add_argument(
        "--python",
        help="Python executable that launches StoneBot MCP.",
    )
    parser.add_argument(
        "--data-root",
        help="StoneBot MCP data directory (default: <project>/output/dsh_eval_data).",
    )
    parser.add_argument(
        "--logo",
        help="Source logo image (default: bundled StoneBot logo).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "output" / "dsh_plugin_dist"),
        help="Directory for the .tgz and expanded package.",
    )
    parser.add_argument(
        "--tool-profile",
        choices=["workflow", "full", "compact", "minimal"],
        default="workflow",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing build with the same version.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    project_root = Path(args.project_root).expanduser().resolve()
    python = Path(
        args.python or _default_python(project_root)
    ).expanduser().resolve()
    data_root = Path(
        args.data_root
        or (project_root / "output" / "dsh_eval_data")
    ).expanduser().resolve()
    logo = Path(
        args.logo
        or (
            PROJECT_ROOT
            / "integrations"
            / "deepseek_harness"
            / "dsh_plugin"
            / "assets"
            / "stonebot_logo.png"
        )
    ).expanduser().resolve()
    try:
        tarball, expanded = build_plugin_tarball(
            project_root=project_root,
            python=python,
            data_root=data_root,
            logo=logo,
            output_dir=Path(args.output_dir),
            tool_profile=args.tool_profile,
            force=args.force,
        )
    except (FileExistsError, FileNotFoundError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    print(f"tarball: {tarball}")
    print(f"expanded: {expanded}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
