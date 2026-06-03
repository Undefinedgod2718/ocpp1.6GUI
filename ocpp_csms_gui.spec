# ocpp_csms_gui.spec
# PyInstaller 6.x 格式
# 用法：uv run pyinstaller ocpp_csms_gui.spec --clean

from pathlib import Path
import sys
sys.path.insert(0, str(Path(SPECPATH)))
import ocpp as _ocpp_pkg
from version import VERSION, BUILD_DATE

ROOT = Path(SPECPATH)

# 收集 ocpp 的 JSON schema 資源
_ocpp_dir = Path(_ocpp_pkg.__file__).parent
_datas = []
for _json in _ocpp_dir.rglob("*.json"):
    _rel_dir = str(_json.parent.relative_to(_ocpp_dir.parent))
    _datas.append((str(_json), _rel_dir))

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=_datas,
    hiddenimports=[
        "ocpp.v16",
        "ocpp.v16.enums",
        "ocpp.v16.call",
        "ocpp.v16.call_result",
        "ocpp.v16.datatypes",
        "ocpp.routing",
        "ocpp.messages",
        "ocpp.charge_point",
        "jsonschema",
        "jsonschema.validators",
        "referencing",
        "referencing._core",
        "websockets",
        "websockets.asyncio",
        "websockets.asyncio.server",
        "websockets.asyncio.connection",
        "csms",
        "csms.registry",
        "csms.log_format",
        "csms.server",
        "csms.commands",
        "gui",
        "gui.app",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "fastapi", "uvicorn", "aiohttp",
        "redis", "sqlalchemy", "alembic",
        "numpy", "pandas", "PIL",
        "matplotlib", "pytest",
    ],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

# --onefile 格式：EXE 只吃 pyz + a.scripts
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name=f"OCPP-CSMS-GUI-v{VERSION}",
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
)
