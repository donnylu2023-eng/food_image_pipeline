"""补齐示例素材，让仓库在「只有代码」的状态下也能直接跑通 ①生图。

用法（仓库根目录）：

    python3 scripts/bootstrap_sample_data.py            # 复制缺失的示例素材
    python3 scripts/bootstrap_sample_data.py --dry-run  # 只打印将要做什么
    python3 scripts/bootstrap_sample_data.py --force    # 覆盖 data/dishes.xlsx

会补齐：

    data/dishes.xlsx           <- data/sample/dishes_sample.xlsx
                                  （或 data/示例菜品+参考图/示例菜品Excel.xlsx）
    references/0001..0006.jpg  <- data/示例菜品+参考图/references:*.jpg

已存在的文件默认不覆盖。SE 技能库不保存 xlsx 与图片，所以拿到技能包后先跑本脚本补齐。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REFS = ROOT / "references"
ASSETS = ROOT / "assets"

EXCEL_TARGET = DATA / "dishes.xlsx"
EXCEL_SOURCES = [
    DATA / "sample" / "dishes_sample.xlsx",
    DATA / "示例菜品+参考图" / "示例菜品Excel.xlsx",
]
REF_SOURCE_DIRS = [
    DATA / "示例菜品+参考图",
    DATA / "sample" / "references",
]
CONTAINER_ASSETS = ["fixed_plate.png", "fixed_bowl.png"]
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
REF_PREFIX = "references:"


def rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def ensure_excel(dry_run: bool, force: bool) -> tuple[bool, str]:
    if EXCEL_TARGET.exists() and not force:
        return True, f"已存在 {rel(EXCEL_TARGET)}（跳过）"
    for src in EXCEL_SOURCES:
        if not src.exists():
            continue
        if not dry_run:
            EXCEL_TARGET.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, EXCEL_TARGET)
        action = "将复制" if dry_run else "已复制"
        return True, f"{action} {rel(src)} -> {rel(EXCEL_TARGET)}"
    tried = "、".join(rel(p) for p in EXCEL_SOURCES)
    return False, f"找不到示例 Excel（已查找：{tried}）"


def collect_reference_sources() -> dict[str, Path]:
    sources: dict[str, Path] = {}
    for directory in REF_SOURCE_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            name = path.name[len(REF_PREFIX):] if path.name.startswith(REF_PREFIX) else path.name
            if name not in sources:
                sources[name] = path
    return sources


def ensure_references(dry_run: bool) -> tuple[bool, list[str]]:
    sources = collect_reference_sources()
    existing = (
        sorted(p.name for p in REFS.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        if REFS.is_dir()
        else []
    )
    if not sources:
        if existing:
            return True, [f"已存在 {rel(REFS)}/ 参考图 {len(existing)} 张（跳过）"]
        tried = "、".join(rel(p) for p in REF_SOURCE_DIRS)
        return False, [f"找不到示例参考图（已查找：{tried}）"]

    messages: list[str] = []
    for name, src in sorted(sources.items()):
        target = REFS / name
        if target.exists():
            continue
        if not dry_run:
            REFS.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        action = "将复制" if dry_run else "已复制"
        messages.append(f"{action} {rel(src)} -> {rel(target)}")

    if not messages:
        messages.append(f"已存在 {rel(REFS)}/ 参考图（跳过）")
    return True, messages


def ensure_assets() -> list[str]:
    messages: list[str] = []
    for name in CONTAINER_ASSETS:
        path = ASSETS / name
        if path.exists():
            messages.append(f"已存在 {rel(path)}")
        else:
            messages.append(f"缺少容器图 {rel(path)}（②抠图会失败，请放入 fixed_plate.png / fixed_bowl.png）")
    return messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="补齐示例 Excel / 参考图 / 容器图")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的 data/dishes.xlsx")
    args = parser.parse_args(argv)

    print(f"仓库根目录: {ROOT}")
    ok = True

    excel_ok, excel_msg = ensure_excel(args.dry_run, args.force)
    ok = ok and excel_ok
    print(f"[excel] {excel_msg}")

    refs_ok, ref_msgs = ensure_references(args.dry_run)
    ok = ok and refs_ok
    for msg in ref_msgs:
        print(f"[refs]  {msg}")

    for msg in ensure_assets():
        print(f"[assets] {msg}")
        ok = ok and "缺少容器图" not in msg

    if not ok:
        print("\n示例素材未补齐，请先解决上面的问题。")
        return 1

    print("\n示例素材就绪。接着执行：")
    print("  python3 scripts/01_validate_inputs.py")
    print("  python3 scripts/02_generate_images.py --attempt 0 --no-auto-retry")
    return 0


if __name__ == "__main__":
    sys.exit(main())
