"""Export dish frame PNG URLs from Zero Design into dishes.xlsx via MCP.

Read-only on Zero: lists frames named with 4-digit dish_id, exports PNG CDN URLs
via MCP export_image, writes matched rows to the Excel URL column.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pandas as pd

from utils import ROOT, format_dish_id, load_config, resolve_path
from zero_mcp_client import (
    DEFAULT_DESIGN_ID,
    DEFAULT_DESIGN_URL,
    DEFAULT_MCP_URL,
    DEFAULT_PAGE_ID,
    ZeroMcpClient,
    extract_tool_json,
)

DISH_FRAME_RE = re.compile(r"^\d{4}$")
DEFAULT_EXCEL = Path("data/dishes.xlsx")
DEFAULT_BACKUP = Path("data/dishes_backup_before_zero_urls.xlsx")
DEFAULT_LOG = Path("logs/zero_export_png_urls.csv")
MAX_LIST_PREVIEW = 20

LOG_FIELDS = [
    "dish_id",
    "frame_name",
    "frame_id",
    "export_status",
    "png_url",
    "excel_row",
    "write_status",
    "reason",
]

LIST_DISH_FRAMES_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__

function collectFrames(node, out) {
  if (!node) return;
  if (node.type === 'FRAME' && node.name) {
    out.push({ name: node.name, id: node.id, type: node.type });
  }
  if (node.children) {
    for (const child of node.children) {
      collectFrames(child, out);
    }
  }
}

const designId = __DESIGN_ID_JSON__;
const pageId = __PAGE_ID_JSON__;
const page = await switchToTargetPage(designId, pageId);
const frames = [];
for (const child of page.children) {
  collectFrames(child, frames);
}
const dishFrames = frames.filter((f) => /^\\d{4}$/.test(f.name));
return {
  pageName: page.name,
  pageId: page.id,
  totalFrames: frames.length,
  dishFrames,
};
"""


@dataclass
class ExportConfig:
    mode: str
    excel_path: Path
    backup_path: Path
    log_path: Path
    mcp_url: str
    design_id: str
    page_id: str
    design_url: str
    overwrite: bool = True
    target_ids: set[str] | None = None
    verbose: bool = False


@dataclass
class DishFrame:
    dish_id: str
    frame_name: str
    frame_id: str


@dataclass
class DryRunReport:
    zero_page_ok: bool = False
    export_capability: str = ""
    zero_dish_frame_count: int = 0
    excel_dish_id_count: int = 0
    url_column_exists: bool = False
    frames_only_in_zero: list[str] = field(default_factory=list)
    dish_ids_only_in_excel: list[str] = field(default_factory=list)
    planned_writes: int = 0
    skipped_existing_url: int = 0
    error: str = ""


def parse_design_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    design_id = str(query.get("id", [""])[0]).strip()
    page_id = unquote(str(query.get("page_id", [""])[0]).strip())
    if not design_id:
        raise ValueError(f"design-url missing id parameter: {url}")
    if not page_id:
        raise ValueError(f"design-url missing page_id parameter: {url}")
    return design_id, page_id


def build_target_id_filter(args: argparse.Namespace) -> set[str] | None:
    target_ids: set[str] = set()
    for value in args.dish_id:
        if str(value).strip():
            target_ids.add(format_dish_id(value))
    if args.start_id.strip() or args.end_id.strip():
        if not args.start_id.strip() or not args.end_id.strip():
            raise ValueError("--start-id and --end-id must be used together")
        start = int(format_dish_id(args.start_id))
        end = int(format_dish_id(args.end_id))
        if end < start:
            start, end = end, start
        for value in range(start, end + 1):
            target_ids.add(format_dish_id(value))
    return target_ids or None


def config_from_args(args: argparse.Namespace) -> ExportConfig:
    cfg = load_config()
    zero_cfg = cfg.get("zero") or {}

    design_url = str(args.design_url or zero_cfg.get("design_url", DEFAULT_DESIGN_URL)).strip()
    design_id = str(args.design_id or zero_cfg.get("design_id", "")).strip()
    page_id = str(args.page_id or zero_cfg.get("page_id", "")).strip()
    if design_url:
        parsed_design_id, parsed_page_id = parse_design_url(design_url)
        if parsed_design_id:
            design_id = parsed_design_id
        if parsed_page_id:
            page_id = parsed_page_id
    design_id = design_id or DEFAULT_DESIGN_ID
    page_id = page_id or DEFAULT_PAGE_ID

    mcp_url = str(args.mcp_url or zero_cfg.get("mcp_url", DEFAULT_MCP_URL)).strip()

    return ExportConfig(
        mode=args.mode,
        excel_path=resolve_path(args.excel_path),
        backup_path=resolve_path(DEFAULT_BACKUP),
        log_path=resolve_path(DEFAULT_LOG),
        mcp_url=mcp_url,
        design_id=design_id,
        page_id=page_id,
        design_url=design_url or DEFAULT_DESIGN_URL,
        overwrite=args.overwrite,
        target_ids=build_target_id_filter(args),
        verbose=args.verbose,
    )


def build_list_frames_script(design_id: str, page_id: str) -> str:
    from zero_mcp_client import SWITCH_TARGET_PAGE_SCRIPT

    return (
        LIST_DISH_FRAMES_SCRIPT.replace("__SWITCH_TARGET_PAGE_SCRIPT__", SWITCH_TARGET_PAGE_SCRIPT)
        .replace("__DESIGN_ID_JSON__", json.dumps(design_id))
        .replace("__PAGE_ID_JSON__", json.dumps(page_id))
    )


def list_dish_frames(client: ZeroMcpClient, config: ExportConfig) -> list[DishFrame]:
    script = build_list_frames_script(config.design_id, config.page_id)
    payload = client.use_design_script(script, "list dish frames for PNG export")
    raw_frames = payload.get("dishFrames") or []
    by_name: dict[str, DishFrame] = {}
    for item in raw_frames:
        name = str(item.get("name", "")).strip()
        if not DISH_FRAME_RE.match(name):
            continue
        frame_id = str(item.get("id", "")).strip()
        if not frame_id:
            continue
        dish_id = format_dish_id(name)
        if config.target_ids is not None and dish_id not in config.target_ids:
            continue
        if dish_id in by_name and config.verbose:
            print(
                f"  warning: duplicate frame name {dish_id}, keeping {by_name[dish_id].frame_id}",
                flush=True,
            )
            continue
        by_name[dish_id] = DishFrame(dish_id=dish_id, frame_name=name, frame_id=frame_id)
    return [by_name[key] for key in sorted(by_name)]


def check_export_capability(client: ZeroMcpClient) -> str:
    try:
        tools = client.list_tools()
    except Exception as exc:  # noqa: BLE001
        return f"unknown ({exc})"
    names = {tool.get("name", "") for tool in tools}
    if "export_image" in names:
        return "export_image (returns image_url CDN PNG link)"
    if names:
        return "available tools: " + ", ".join(sorted(names))
    return "no tools listed"


def export_png_url(client: ZeroMcpClient, frame_id: str) -> str:
    result = client.call_tool("export_image", {"nodeId": frame_id, "format": "png"})
    payload = extract_tool_json(result)
    image_url = str(payload.get("image_url", "")).strip()
    if not image_url:
        raise RuntimeError(f"export_image returned empty image_url for {frame_id}")
    return image_url


def load_excel_dish_index(excel_path: Path) -> tuple[pd.DataFrame, dict[str, int]]:
    if not excel_path.exists():
        raise FileNotFoundError(f"Excel not found: {excel_path}")
    df = pd.read_excel(excel_path)
    if "dish_id" not in df.columns:
        raise ValueError("dishes.xlsx missing dish_id column")

    dish_to_row: dict[str, int] = {}
    duplicate_warnings: set[str] = set()
    for index, row in df.iterrows():
        try:
            dish_id = format_dish_id(row["dish_id"])
        except ValueError:
            continue
        if dish_id in dish_to_row:
            duplicate_warnings.add(dish_id)
            continue
        dish_to_row[dish_id] = int(index)
    if duplicate_warnings:
        print(
            f"  warning: duplicate dish_id in Excel (using first row): "
            f"{', '.join(sorted(duplicate_warnings))}",
            flush=True,
        )
    return df, dish_to_row


def excel_row_number(df_index: int) -> int:
    return df_index + 2


def existing_url_value(df: pd.DataFrame, row_index: int, url_column: str) -> str:
    value = df.at[row_index, url_column]
    if pd.isna(value):
        return ""
    return str(value).strip()


def ensure_url_column(df: pd.DataFrame) -> str:
    url_column = "URL"
    if url_column not in df.columns:
        df[url_column] = ""
    df[url_column] = df[url_column].astype("object")
    return url_column


def filter_excel_scope(
    dish_to_row: dict[str, int],
    target_ids: set[str] | None,
) -> dict[str, int]:
    if target_ids is None:
        return dish_to_row
    return {dish_id: row for dish_id, row in dish_to_row.items() if dish_id in target_ids}


def compute_dry_run_report(
    frames: list[DishFrame],
    df: pd.DataFrame,
    dish_to_row: dict[str, int],
    config: ExportConfig,
    *,
    zero_page_ok: bool,
    export_capability: str,
) -> DryRunReport:
    report = DryRunReport(
        zero_page_ok=zero_page_ok,
        export_capability=export_capability,
        zero_dish_frame_count=len(frames),
        excel_dish_id_count=len(dish_to_row),
        url_column_exists="URL" in df.columns,
    )

    frame_ids = {frame.dish_id for frame in frames}
    excel_ids = set(dish_to_row)
    report.frames_only_in_zero = sorted(frame_ids - excel_ids)
    report.dish_ids_only_in_excel = sorted(excel_ids - frame_ids)

    url_column = "URL" if "URL" in df.columns else None
    for frame in frames:
        row_index = dish_to_row.get(frame.dish_id)
        if row_index is None:
            continue
        if url_column is not None:
            old_url = existing_url_value(df, row_index, url_column)
            if old_url and not config.overwrite:
                report.skipped_existing_url += 1
                continue
        report.planned_writes += 1

    return report


def print_preview_list(title: str, items: list[str], *, verbose: bool) -> None:
    print(f"  {title}: {len(items)}")
    if not items:
        return
    if verbose or len(items) <= MAX_LIST_PREVIEW:
        for item in items if verbose else items[:MAX_LIST_PREVIEW]:
            print(f"    - {item}")
    else:
        for item in items[:MAX_LIST_PREVIEW]:
            print(f"    - {item}")
        print(f"    ... and {len(items) - MAX_LIST_PREVIEW} more")


def run_dry_run(config: ExportConfig) -> int:
    print(f"Target design: {config.design_url}")
    print(f"design_id={config.design_id}, page_id={config.page_id}")
    print("Mode: dry_run (no Zero export, no Excel writes)\n")

    client = ZeroMcpClient(config.mcp_url)
    export_capability = check_export_capability(client)
    print("=== Zero MCP export capability ===")
    print(f"  {export_capability}")

    frames: list[DishFrame] = []
    zero_page_ok = False
    list_error = ""
    try:
        frames = list_dish_frames(client, config)
        zero_page_ok = True
    except Exception as exc:  # noqa: BLE001
        list_error = str(exc)

    print("\n=== Zero design page ===")
    if zero_page_ok:
        print("  page read: OK")
        print(f"  dish frames (^[0-9]{{4}}$): {len(frames)}")
        if config.verbose and frames:
            for frame in frames:
                print(f"    - {frame.dish_id} -> {frame.frame_id}")
    else:
        print(f"  page read: FAILED ({list_error})")

    df, dish_to_row = load_excel_dish_index(config.excel_path)
    scoped_rows = filter_excel_scope(dish_to_row, config.target_ids)

    print("\n=== Excel ===")
    print(f"  path: {config.excel_path}")
    print(f"  dish_id rows: {len(dish_to_row)}")
    if config.target_ids is not None:
        print(f"  scoped dish_id rows: {len(scoped_rows)}")
    print(f"  URL column exists: {'URL' in df.columns}")

    report = compute_dry_run_report(
        frames,
        df,
        scoped_rows if config.target_ids is not None else dish_to_row,
        config,
        zero_page_ok=zero_page_ok,
        export_capability=export_capability,
    )
    if list_error:
        report.error = list_error

    print("\n=== Cross-check ===")
    print_preview_list("Zero frames without Excel dish_id", report.frames_only_in_zero, verbose=config.verbose)
    print_preview_list("Excel dish_id without Zero frame (missing_frame)", report.dish_ids_only_in_excel, verbose=config.verbose)

    print("\n=== Planned writes ===")
    print(f"  expected URL writes on apply: {report.planned_writes}")
    if report.skipped_existing_url:
        print(f"  would skip existing URL (--no-overwrite): {report.skipped_existing_url}")

    print("\n=== Summary ===")
    passed = zero_page_ok and "export_image" in export_capability
    if passed:
        print("  dry_run: PASSED — ready for apply")
    else:
        print("  dry_run: FAILED — fix issues above before apply")
        if not zero_page_ok:
            print(f"  blocker: cannot read Zero page ({list_error})")
        if "export_image" not in export_capability:
            print("  blocker: MCP export_image not available for PNG URL export")
    return 0 if passed else 1


def write_log_csv(rows: list[dict[str, Any]], log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def run_apply(config: ExportConfig) -> int:
    print(f"Target design: {config.design_url}")
    print(f"design_id={config.design_id}, page_id={config.page_id}")
    print("Mode: apply (export PNG URLs and update Excel)\n")

    client = ZeroMcpClient(config.mcp_url)
    frames = list_dish_frames(client, config)
    print(f"Found {len(frames)} dish frame(s) in Zero")

    df, dish_to_row = load_excel_dish_index(config.excel_path)
    url_column = ensure_url_column(df)
    scoped_rows = filter_excel_scope(dish_to_row, config.target_ids)

    log_rows: list[dict[str, Any]] = []
    writes = 0
    export_ok = 0
    export_failed = 0

    frame_by_id = {frame.dish_id: frame for frame in frames}
    missing_targets = sorted(
        dish_id
        for dish_id in scoped_rows
        if dish_id not in frame_by_id
    )
    for dish_id in missing_targets:
        row_index = scoped_rows[dish_id]
        log_rows.append(
            {
                "dish_id": dish_id,
                "frame_name": "",
                "frame_id": "",
                "export_status": "skipped",
                "png_url": "",
                "excel_row": excel_row_number(row_index),
                "write_status": "skipped",
                "reason": "missing_frame",
            }
        )

    for frame in frames:
        row_index = scoped_rows.get(frame.dish_id)
        if row_index is None:
            log_rows.append(
                {
                    "dish_id": frame.dish_id,
                    "frame_name": frame.frame_name,
                    "frame_id": frame.frame_id,
                    "export_status": "skipped",
                    "png_url": "",
                    "excel_row": "",
                    "write_status": "skipped",
                    "reason": "dish_id_not_in_excel",
                }
            )
            continue

        old_url = existing_url_value(df, row_index, url_column)
        if old_url and not config.overwrite:
            log_rows.append(
                {
                    "dish_id": frame.dish_id,
                    "frame_name": frame.frame_name,
                    "frame_id": frame.frame_id,
                    "export_status": "skipped",
                    "png_url": old_url,
                    "excel_row": excel_row_number(row_index),
                    "write_status": "skipped",
                    "reason": "existing_url",
                }
            )
            continue

        png_url = ""
        export_status = "failed"
        reason = ""
        try:
            png_url = export_png_url(client, frame.frame_id)
            export_status = "success"
            export_ok += 1
        except Exception as exc:  # noqa: BLE001
            export_status = "failed"
            export_failed += 1
            reason = f"export_failed: {exc}"
            log_rows.append(
                {
                    "dish_id": frame.dish_id,
                    "frame_name": frame.frame_name,
                    "frame_id": frame.frame_id,
                    "export_status": export_status,
                    "png_url": "",
                    "excel_row": excel_row_number(row_index),
                    "write_status": "skipped",
                    "reason": reason,
                }
            )
            if config.verbose:
                print(f"  export failed {frame.dish_id}: {exc}", flush=True)
            continue

        df.at[row_index, url_column] = png_url
        writes += 1
        log_rows.append(
            {
                "dish_id": frame.dish_id,
                "frame_name": frame.frame_name,
                "frame_id": frame.frame_id,
                "export_status": export_status,
                "png_url": png_url,
                "excel_row": excel_row_number(row_index),
                "write_status": "written",
                "reason": "overwrite" if old_url else "new_url",
            }
        )
        if config.verbose:
            print(f"  exported {frame.dish_id}: {png_url}", flush=True)

    print(f"\nExport: success={export_ok}, failed={export_failed}, excel_writes={writes}")

    if writes > 0:
        config.backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config.excel_path, config.backup_path)
        print(f"Backup saved: {config.backup_path}")

        temp_path = config.excel_path.with_suffix(".xlsx.tmp")
        try:
            df.to_excel(temp_path, index=False)
            temp_path.replace(config.excel_path)
            print(f"Excel updated: {config.excel_path}")
        except Exception as exc:  # noqa: BLE001
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)
            print(f"ERROR: Excel save failed, original file unchanged: {exc}", file=sys.stderr)
            write_log_csv(log_rows, config.log_path)
            print(f"Log saved: {config.log_path}")
            return 1
    else:
        print("No Excel writes performed")

    write_log_csv(log_rows, config.log_path)
    print(f"Log saved: {config.log_path}")
    return 0 if export_failed == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Export Zero dish frame PNG URLs into dishes.xlsx URL column.",
    )
    parser.add_argument("--mode", choices=("dry_run", "apply"), required=True)
    parser.add_argument("--excel-path", default=str(DEFAULT_EXCEL))
    parser.add_argument("--design-url", default="")
    parser.add_argument("--design-id", default="")
    parser.add_argument("--page-id", default="")
    parser.add_argument("--mcp-url", default="")
    parser.add_argument("--dish-id", action="append", default=[])
    parser.add_argument("--start-id", default="")
    parser.add_argument("--end-id", default="")
    parser.add_argument("--overwrite", action="store_true", default=True)
    parser.add_argument("--no-overwrite", dest="overwrite", action="store_false")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    scripts_dir = ROOT / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    args = build_parser().parse_args()
    try:
        config = config_from_args(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if config.mode == "dry_run":
        return run_dry_run(config)
    return run_apply(config)


if __name__ == "__main__":
    raise SystemExit(main())
