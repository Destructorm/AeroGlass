# -*- mode: python ; coding: utf-8 -*-

import subprocess
from pathlib import Path


project_root = Path(SPECPATH)
temperature_reader_dir = project_root / "build" / "temperature_reader"
subprocess.run(
    [
        "dotnet",
        "publish",
        str(project_root / "TemperatureReader" / "TemperatureReader.csproj"),
        "--configuration",
        "Release",
        "--output",
        str(temperature_reader_dir),
    ],
    check=True,
)

temperature_reader_datas = [
    (str(file), "temperature_reader")
    for file in temperature_reader_dir.iterdir()
    if file.is_file() and file.suffix.lower() in {".config", ".dll", ".exe"}
]
temperature_reader_licenses = [
    (str(file), "licenses")
    for file in (project_root / "TemperatureReader" / "licenses").iterdir()
    if file.is_file()
]

a = Analysis(
    ['AeroGlass.py'],
    pathex=[],
    binaries=[],
    datas=temperature_reader_datas + temperature_reader_licenses,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='AeroGlass',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['logo.ico'],
)
