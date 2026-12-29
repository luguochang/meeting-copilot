"""Use Win32 extended paths for long attachment trees, never for stored relative IDs."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath

from ..storage_governance import ensure_private_directory


def _windows_material_root(root: PureWindowsPath) -> PureWindowsPath:
    """Reserve room for the two owner IDs and temporary/final files in UTF-16 units."""
    prefix = "\\\\?\\"
    path = str(root)
    if path.startswith((prefix, "\\\\.\\")):
        return root
    owner = root / "meeting_material_assets" / ("material_set_" + "0" * 32) / ("attachment_" + "0" * 32)
    # Without long-path support, creating a directory can fail before MAX_PATH.
    units = len(str(owner).encode("utf-16-le", errors="surrogatepass")) // 2
    if units < 248 and units + len("/original.docx") < 260:
        return root
    if path.startswith("\\\\"):
        return PureWindowsPath(prefix + "UNC\\" + path[2:])
    return PureWindowsPath(prefix + path)


def material_storage_root(data_dir: str | Path) -> Path:
    """Keep the same path namespace for publication, validation, recovery and removal."""
    requested = Path(data_dir).expanduser()
    if os.name != "nt":
        return ensure_private_directory(requested)
    # Normalize dot components before opting into extended path syntax. Avoid
    # resolving links here so the caller can still reject unsafe directories.
    absolute = PureWindowsPath(os.path.abspath(requested))
    directory = ensure_private_directory(Path(_windows_material_root(absolute)))
    # A parent redirect may resolve to a longer path than the selected root.
    return Path(_windows_material_root(directory))


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()
