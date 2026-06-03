"""version.py — 版本資訊的唯一真相

版本格式：MAJOR.MINOR.PATCH (年月)
  MAJOR：不相容的 API 修改（重大變更）
  MINOR：向下相容的功能性新增
  PATCH：向下相容的問題修正

修改規則：只改這個檔案，其他地方都 import 這裡。
"""

MAJOR: int = 1
MINOR: int = 0
PATCH: int = 2
BUILD_DATE: str = "2026.06"   # 格式：年.月（每次發版更新）

# ---- 以下自動產生，不要手動修改 ----

VERSION: str = f"{MAJOR}.{MINOR}.{PATCH}"
VERSION_FULL: str = f"v{VERSION} ({BUILD_DATE})"
VERSION_TITLE: str = f"OCPP 1.6 CSMS Test Tool {VERSION_FULL}"
