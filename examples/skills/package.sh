#!/usr/bin/env bash
# 样例 Skill 包一键打包（2026-11-25 P1 收口）。
#
# 用法（任意目录执行均可，脚本自行定位）：
#   ./examples/skills/package.sh                 # 打包全部含 SKILL.md 的子目录
#   ./examples/skills/package.sh metric_analysis_toolkit   # 只打包指定包
#
# 产物：examples/skills/dist/<name>.zip —— 可直接在管理面「插件」页
# （PluginsPanel → 上传 Skill 包，POST /api/v1/plugins/skills/upload）上传，
# 走 archive.py 的全部门禁（后缀/大小/解压安全/逐文件扫描/包解析/工具白名单）。
#
# 打包规则：
# - zip 根 = 技能目录本身（SKILL.md 在 zip 根；archive.py 也接受唯一一层顶层
#   目录包裹，两种形态均可）；
# - 排除 .DS_Store / __pycache__ / *.pyc / dist 自身，保证产物可复现。
set -euo pipefail

cd "$(dirname "$0")"

OUT_DIR="dist"
mkdir -p "$OUT_DIR"

TARGET="${1:-}"
PACKED=0

for dir in */; do
  name="${dir%/}"
  [ "$name" = "dist" ] && continue
  [ -n "$TARGET" ] && [ "$name" != "$TARGET" ] && continue
  [ -f "$dir/SKILL.md" ] || continue

  zip_path="$OUT_DIR/$name.zip"
  rm -f "$zip_path"
  # 用 python zipfile 保证跨平台且可控（排除系统垃圾与缓存）
  python3 - "$name" "$zip_path" <<'PY'
import os
import sys
import zipfile

name, zip_path = sys.argv[1], sys.argv[2]
EXCLUDE_DIRS = {"__pycache__", "dist", ".git"}
EXCLUDE_FILES = {".DS_Store", "Thumbs.db"}

with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
    for root, dirs, files in os.walk(name):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
        for f in sorted(files):
            if f in EXCLUDE_FILES or f.endswith(".pyc"):
                continue
            src = os.path.join(root, f)
            zf.write(src, os.path.relpath(src, "."))
print(f"packed {zip_path}")
PY
  PACKED=$((PACKED + 1))
done

if [ "$PACKED" -eq 0 ]; then
  echo "没有可打包的技能目录（需包含 SKILL.md）${TARGET:+：$TARGET}" >&2
  exit 1
fi
echo "完成：$PACKED 个技能包 -> $(pwd)/$OUT_DIR"
