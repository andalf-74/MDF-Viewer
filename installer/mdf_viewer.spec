# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec for MDF-Viewer.
# Run from the project root:
#   pyinstaller installer/mdf_viewer.spec
#
# Output: dist/MDF-Viewer/MDF-Viewer.exe  (one-folder bundle)

import os
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

# All source paths are relative to the project root, one level up from installer/.
ROOT = os.path.dirname(SPECPATH)

# Collect asammdf's data files, binaries, and hidden imports in one shot.
asammdf_datas, asammdf_binaries, asammdf_hiddenimports = collect_all("asammdf")

# canmatrix parses DBC files for BLF bus recordings (#199, #205).
# - canmatrix.formats imports its format parsers via importlib, which
#   PyInstaller can't follow; collect them explicitly (tests/cli excluded).
# - canmatrix.canmatrix calls importlib.metadata.version("attrs") at import
#   time; without attrs' dist-info in the bundle that raises
#   PackageNotFoundError and every DBC open fails, only in the frozen build.
canmatrix_hiddenimports = collect_submodules(
    "canmatrix",
    filter=lambda name: not name.startswith(("canmatrix.tests", "canmatrix.cli")),
)
canmatrix_metadata = [*copy_metadata("attrs"), *copy_metadata("canmatrix")]

a = Analysis(
    [os.path.join(ROOT, "src/mdf_viewer/__main__.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=asammdf_binaries,
    datas=[
        # Icons must land at  mdf_viewer/resources/icons/  inside the bundle
        # so that  Path(__file__).parent.parent / "resources" / "icons"
        # resolves correctly at runtime (mirrors the src-layout structure).
        (os.path.join(ROOT, "src/mdf_viewer/resources"), "mdf_viewer/resources"),
        *asammdf_datas,
        *canmatrix_metadata,
    ],
    hiddenimports=[*asammdf_hiddenimports, *canmatrix_hiddenimports, "certifi_win32"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[os.path.join(SPECPATH, "rthook_certifi_win32.py")],
    excludes=["tkinter", "matplotlib", "IPython", "jupyter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MDF-Viewer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon=os.path.join(ROOT, "src/mdf_viewer/resources/icons/app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="MDF-Viewer",
)

# plugins/update_checker (#76) is NOT collected above — PyInstaller >=6's
# COLLECT.assemble() routes every non-executable entry (regardless of
# whether it came from Analysis(datas=...) or was passed directly into
# COLLECT()) through EXE's contents_directory, which defaults to
# "_internal". plugin_api/loader.py's frozen-mode default plugins
# directory is Path(sys.executable).parent / "plugins" — a sibling of
# MDF-Viewer.exe, not of _internal/ — so there is no way to place it there
# via Analysis/EXE/COLLECT's declarative model alone. See docs/release.md's
# build steps for the post-build copy that puts it in the right place.
