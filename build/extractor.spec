# PyInstaller spec -> one self-contained executable.
#
# Build from the project root:
#     pyinstaller build/extractor.spec --clean
#
# Produces dist/jaiko-extractor.exe, which needs no Python on the target machine.
# The config/ folder is bundled INSIDE the exe and unpacked at run time to
# sys._MEIPASS, which extractor/config.py already knows how to find.

import os

block_cipher = None

project_root = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(project_root, "run.py")],
    pathex=[project_root],
    binaries=[],
    datas=[
        # (source on disk, destination inside the bundle)
        (os.path.join(project_root, "config", "templates.yaml"), "config"),
        (os.path.join(project_root, "config", "settings.yaml"), "config"),
    ],
    hiddenimports=[
        "pdfplumber",
        "pdfminer",
        "pdfminer.high_level",
        "PIL",
        "PIL.Image",
        "yaml",
        "dateutil",
        "dateutil.parser",
        "requests",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Keep the binary small: the vision path talks to Ollama over HTTP and needs no
    # local ML stack.
    excludes=["tkinter", "matplotlib", "numpy.testing", "pytest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="jaiko-extractor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,          # the user needs to see the run summary
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
