"""Batch cutout inside Zero Design via discovered MCP tool or relay API.

This script auto-discovers cutout/remove-background capabilities exposed by Zero MCP.
If none are found, it exits with guidance to use local 05_cutout_food_only.py instead.

Prerequisites:
  - Zero desktop open on target design + page (config.yaml -> zero)
  - NO_PROXY=127.0.0.1,localhost

Workflow (when a cutout API exists):
  scan candidate PNGs + Excel -> dry_run validates method -> apply invokes cutout per dish

Example:
  NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_cutout_in_design.py --mode dry_run
  NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_cutout_in_design.py \\
    --mode apply --method relay:removeBackgroundAsync --start-id 0701 --end-id 0750
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pandas as pd

from utils import ROOT, format_dish_id, load_config, parse_candidate_filename, resolve_path, utc_now
from zero_mcp_client import (
    DEFAULT_CUTOUT_PLUGIN_ID,
    DEFAULT_DESIGN_ID,
    DEFAULT_DESIGN_URL,
    DEFAULT_MCP_URL,
    DEFAULT_PAGE_ID,
    ZeroMcpClient,
    discover_cutout_capabilities,
    extract_tool_json,
    _inject_target_page_script,
)

DISH_ID_RE = re.compile(r"^(\d{4})")
DEFAULT_INPUT_DIR = Path("output/candidates")
DEFAULT_EXCEL = Path("data/dishes.xlsx")
DEFAULT_LOG = Path("logs/zero_cutout_in_design.csv")

LOG_FIELDS = [
    "dish_id",
    "container_type",
    "input_path",
    "method",
    "status",
    "reason",
    "node_id",
    "timestamp",
]

RELAY_CUTOUT_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__

async function cutoutByRelayMethod(config) {
  const { pageId, dishId, methodName, nodeName, overwrite } = config;
  await switchToTargetPage(config.designId, pageId);

  const frame = relay.currentPage.findOne((n) => n.name === dishId && n.type === 'FRAME');
  if (!frame) {
    return { ok: false, status: 'missing_frame', dishId, methodName, reason: `frame_not_found:${dishId}` };
  }

  let target = frame.findOne((n) => n.name === nodeName);
  if (!target) {
    target = frame.findOne((n) => n.type === 'RECTANGLE' && n.fills && n.fills.length);
  }
  if (!target) {
    return { ok: false, status: 'missing_image_node', dishId, methodName, reason: 'image_node_not_found' };
  }

  const fn = relay[methodName];
  if (typeof fn !== 'function') {
    return { ok: false, status: 'method_missing', dishId, methodName, reason: `relay_method_not_found:${methodName}` };
  }

  let result;
  try {
    result = await fn.call(relay, target);
  } catch (err) {
    return {
      ok: false,
      status: 'cutout_failed',
      dishId,
      methodName,
      nodeId: target.id,
      reason: String(err),
    };
  }

  return {
    ok: true,
    status: 'cutout_ok',
    dishId,
    methodName,
    nodeId: target.id,
    overwrite: Boolean(overwrite),
    result: result === undefined ? null : result,
  };
}

return await cutoutByRelayMethod(__CONFIG_JSON__);
"""

SELECT_NODE_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__

async function selectDishImageNode(config) {
  const { designId, pageId, dishId, nodeName } = config;
  await switchToTargetPage(designId, pageId);
  const frame = relay.currentPage.findOne((n) => n.name === dishId && n.type === 'FRAME');
  if (!frame) {
    return { ok: false, status: 'missing_frame', dishId, reason: `frame_not_found:${dishId}` };
  }
  const preferredName = `${dishId}_png`;
  let target = frame.findOne((n) => n.name === preferredName);
  if (!target && nodeName) {
    target = frame.findOne((n) => n.name === nodeName);
  }
  if (!target) {
    const skipName = /rule|ying|shadow/i;
    for (const child of frame.children || []) {
      if (
        child.type === 'RECTANGLE' &&
        child.fills &&
        child.fills.length &&
        !skipName.test(child.name || '')
      ) {
        target = child;
        break;
      }
    }
  }
  if (!target) {
    return { ok: false, status: 'missing_image_node', dishId, reason: 'image_node_not_found' };
  }
  relay.currentPage.selection = [target];
  return {
    ok: true,
    status: 'selected',
    dishId,
    nodeId: target.id,
    nodeName: target.name || '',
    preferredName,
  };
}

return await selectDishImageNode(__CONFIG_JSON__);
"""

GET_IMAGE_HASH_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__

async function getImageHash(config) {
  const { designId, pageId, dishId } = config;
  await switchToTargetPage(designId, pageId);
  const frame = relay.currentPage.findOne((n) => n.name === dishId && n.type === 'FRAME');
  if (!frame) {
    return { ok: false, status: 'missing_frame', dishId, reason: `frame_not_found:${dishId}` };
  }
  const preferredName = `${dishId}_png`;
  let target = frame.findOne((n) => n.name === preferredName);
  if (!target) {
    const skipName = /rule|ying|shadow/i;
    for (const child of frame.children || []) {
      if (
        child.type === 'RECTANGLE' &&
        child.fills &&
        child.fills.length &&
        !skipName.test(child.name || '')
      ) {
        target = child;
        break;
      }
    }
  }
  if (!target || !target.fills || !target.fills.length) {
    return { ok: false, status: 'missing_image_node', dishId, reason: 'image_node_not_found' };
  }
  const fill = target.fills[0];
  return {
    ok: true,
    status: 'hash_ok',
    dishId,
    nodeId: target.id,
    nodeName: target.name || '',
    imageHash: fill.imageHash || '',
  };
}

return await getImageHash(__CONFIG_JSON__);
"""

CLOSE_PLUGIN_SCRIPT = """
if (typeof relay.closePlugin === 'function') {
  relay.closePlugin();
  return { closed: true };
}
return { closed: false };
"""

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
class CutoutJob:
    dish_id: str
    container_type: str
    input_path: Path | None = None
    frame_id: str = ""


@dataclass
class RunSummary:
    total: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    failed_dish_ids: list[str] = field(default_factory=list)


def parse_design_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    design_id = str(query.get("id", [""])[0]).strip()
    page_id = unquote(str(query.get("page_id", [""])[0]).strip())
    return design_id, page_id


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Batch cutout in Zero via discovered MCP/relay cutout APIs."
    )
    parser.add_argument("--mode", choices=("dry_run", "apply"), default="dry_run")
    parser.add_argument(
        "--source",
        choices=("zero_frames", "candidates"),
        default="zero_frames",
        help="Job list from Zero dish frames (default) or local candidate PNG filenames.",
    )
    parser.add_argument("--input-dir", default=str(DEFAULT_INPUT_DIR))
    parser.add_argument("--excel-path", default=str(DEFAULT_EXCEL))
    parser.add_argument("--log-path", default=str(DEFAULT_LOG))
    parser.add_argument("--mcp-url", default="")
    parser.add_argument("--design-id", default="")
    parser.add_argument("--page-id", default="")
    parser.add_argument("--design-url", default="")
    parser.add_argument(
        "--method",
        default="auto",
        help="auto | plugin:<pluginId> | mcp:<tool> | relay:<method>",
    )
    parser.add_argument(
        "--plugin-id",
        default="",
        help=f"Override cutout plugin id (default: discovered or {DEFAULT_CUTOUT_PLUGIN_ID}).",
    )
    parser.add_argument(
        "--plugin-command",
        default="",
        help="Optional invoke_plugin menu command for the cutout plugin.",
    )
    parser.add_argument("--node-name", default="food", help="Image node name inside dish frame.")
    parser.add_argument("--dish-id", action="append", default=[])
    parser.add_argument("--start-id", default="")
    parser.add_argument("--end-id", default="")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument(
        "--sleep-seconds",
        type=float,
        default=None,
        help="Pause between dishes after invoke_plugin (default: config zero.cutout_sleep_seconds).",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=None,
        help="Seconds to wait for imageHash to change after invoke_plugin (default: config).",
    )
    parser.add_argument(
        "--require-hash-change",
        action="store_true",
        help="Mark success only when imageHash changes (detects real cutout).",
    )
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


def resolve_design(args: argparse.Namespace, config: dict[str, Any]) -> tuple[str, str]:
    zero_cfg = config.get("zero") or {}
    design_url = str(args.design_url or zero_cfg.get("design_url") or DEFAULT_DESIGN_URL).strip()
    design_id = str(args.design_id or zero_cfg.get("design_id") or DEFAULT_DESIGN_ID).strip()
    page_id = str(args.page_id or zero_cfg.get("page_id") or DEFAULT_PAGE_ID).strip()
    if design_url:
        parsed_design_id, parsed_page_id = parse_design_url(design_url)
        if parsed_design_id:
            design_id = parsed_design_id
        if parsed_page_id:
            page_id = parsed_page_id
    return design_id, page_id


def parse_target_ids(args: argparse.Namespace) -> set[str] | None:
    ids: set[str] = set()
    for raw in args.dish_id:
        ids.add(format_dish_id(raw))
    if args.start_id or args.end_id:
        if not args.start_id or not args.end_id:
            raise ValueError("--start-id and --end-id must be used together")
        start = int(format_dish_id(args.start_id))
        end = int(format_dish_id(args.end_id))
        if end < start:
            raise ValueError("--end-id must be >= --start-id")
        for value in range(start, end + 1):
            ids.add(f"{value:04d}")
    return ids or None


def load_excel_container_types(excel_path: Path) -> dict[str, str]:
    if not excel_path.exists():
        raise FileNotFoundError(f"Excel not found: {excel_path}")
    df = pd.read_excel(excel_path)
    if "dish_id" not in df.columns or "container_type" not in df.columns:
        raise ValueError("Excel must contain dish_id and container_type columns")
    mapping: dict[str, str] = {}
    for _, row in df.iterrows():
        try:
            dish_id = format_dish_id(row["dish_id"])
        except ValueError:
            continue
        container_type = str(row.get("container_type", "")).strip().lower()
        if container_type:
            mapping[dish_id] = container_type
    return mapping


def scan_candidate_jobs(
    input_dir: Path,
    container_types: dict[str, str],
    target_ids: set[str] | None,
) -> tuple[list[CutoutJob], list[str]]:
    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")
    png_files = sorted(input_dir.glob("*.png"))
    if not png_files:
        raise FileNotFoundError(f"No PNG files in {input_dir}")

    by_dish: dict[str, list[Path]] = {}
    errors: list[str] = []
    for path in png_files:
        parsed = parse_candidate_filename(path.name)
        if parsed:
            dish_id = format_dish_id(parsed["dish_id"])
        else:
            match = DISH_ID_RE.match(path.stem)
            if not match:
                errors.append(f"unparseable_filename:{path.name}")
                continue
            dish_id = match.group(1)
        by_dish.setdefault(dish_id, []).append(path)

    jobs: list[CutoutJob] = []
    for dish_id in sorted(by_dish):
        if target_ids is not None and dish_id not in target_ids:
            continue
        container_type = container_types.get(dish_id, "")
        if not container_type:
            errors.append(f"missing_excel_row:{dish_id}")
            continue
        chosen = sorted(by_dish[dish_id])[-1]
        jobs.append(
            CutoutJob(
                dish_id=dish_id,
                container_type=container_type,
                input_path=chosen,
            )
        )
    return jobs, errors


def build_list_frames_script(design_id: str, page_id: str) -> str:
    return (
        _inject_target_page_script(LIST_DISH_FRAMES_SCRIPT)
        .replace("__DESIGN_ID_JSON__", json.dumps(design_id))
        .replace("__PAGE_ID_JSON__", json.dumps(page_id))
    )


def list_zero_dish_frames(
    client: ZeroMcpClient,
    *,
    design_id: str,
    page_id: str,
) -> list[dict[str, str]]:
    script = build_list_frames_script(design_id, page_id)
    payload = client.use_design_script(script, "List Zero dish frames for cutout")
    raw_frames = payload.get("dishFrames") or []
    frames: list[dict[str, str]] = []
    for item in raw_frames:
        name = str(item.get("name", "")).strip()
        frame_id = str(item.get("id", "")).strip()
        if not DISH_ID_RE.match(name) or not frame_id:
            continue
        frames.append({"dish_id": format_dish_id(name), "frame_id": frame_id})
    return frames


def scan_zero_frame_jobs(
    client: ZeroMcpClient,
    *,
    design_id: str,
    page_id: str,
    container_types: dict[str, str],
    target_ids: set[str] | None,
) -> tuple[list[CutoutJob], list[str]]:
    errors: list[str] = []
    jobs: list[CutoutJob] = []
    frames = list_zero_dish_frames(client, design_id=design_id, page_id=page_id)
    if not frames:
        errors.append("no_zero_dish_frames")
        return jobs, errors

    for frame in sorted(frames, key=lambda item: item["dish_id"]):
        dish_id = frame["dish_id"]
        if target_ids is not None and dish_id not in target_ids:
            continue
        container_type = container_types.get(dish_id, "")
        if not container_type:
            errors.append(f"missing_excel_row:{dish_id}")
            continue
        jobs.append(
            CutoutJob(
                dish_id=dish_id,
                container_type=container_type,
                frame_id=frame["frame_id"],
            )
        )
    return jobs, errors


def resolve_cutout_settings(
    args: argparse.Namespace,
    config: dict[str, Any],
    discovery: dict[str, Any],
) -> tuple[str, str, str, float, str, float, bool]:
    zero_cfg = config.get("zero") or {}
    method_kind, method_name = choose_method(args.method, discovery)
    plugin_id = str(
        args.plugin_id.strip()
        or zero_cfg.get("cutout_plugin_id")
        or DEFAULT_CUTOUT_PLUGIN_ID
    ).strip()
    if args.plugin_id.strip() or method_kind == "plugin" or args.method == "auto":
        method_kind, method_name = "plugin", plugin_id
    node_name = str(args.node_name or zero_cfg.get("cutout_node_name") or "food").strip()
    if args.sleep_seconds is not None:
        sleep_seconds = float(args.sleep_seconds)
    else:
        sleep_seconds = float(zero_cfg.get("cutout_sleep_seconds", 0.5))
    plugin_command = str(
        args.plugin_command.strip() or zero_cfg.get("cutout_plugin_command") or "一键抠图"
    ).strip()
    if args.wait_seconds is not None:
        wait_seconds = float(args.wait_seconds)
    else:
        wait_seconds = float(zero_cfg.get("cutout_wait_seconds", 8.0))
    require_hash_change = bool(
        args.require_hash_change or zero_cfg.get("cutout_require_hash_change", True)
    )
    return (
        method_kind,
        method_name,
        node_name,
        sleep_seconds,
        plugin_command,
        wait_seconds,
        require_hash_change,
    )


def choose_method(requested: str, discovery: dict[str, Any]) -> tuple[str, str]:
    if requested != "auto":
        if requested.startswith("mcp:") or requested.startswith("relay:") or requested.startswith(
            "plugin:"
        ):
            kind, name = requested.split(":", 1)
            return kind, name
        raise ValueError(f"Invalid --method {requested!r}; use auto, mcp:<tool>, relay:<method>, plugin:<id>")

    recommended = discovery.get("recommended_methods") or []
    if not recommended:
        raise RuntimeError(
            "No cutout API discovered. Run: python3 scripts/zero_mcp_discover_cutout.py"
        )
    preferred = None
    for entry in recommended:
        if entry.startswith("plugin:"):
            preferred = entry
            break
        if entry.startswith("mcp:") and "remove" in entry.lower():
            preferred = entry
            break
        if entry.startswith("relay:"):
            preferred = entry
            break
    first = preferred or str(recommended[0])
    kind, name = first.split(":", 1)
    return kind, name


def build_select_node_script(config: dict[str, Any]) -> str:
    return (
        _inject_target_page_script(SELECT_NODE_SCRIPT)
        .replace("__CONFIG_JSON__", json.dumps(config, ensure_ascii=False))
    )


def build_get_image_hash_script(config: dict[str, Any]) -> str:
    return (
        _inject_target_page_script(GET_IMAGE_HASH_SCRIPT)
        .replace("__CONFIG_JSON__", json.dumps(config, ensure_ascii=False))
    )


def get_dish_image_hash(
    client: ZeroMcpClient,
    *,
    design_id: str,
    page_id: str,
    dish_id: str,
    batch_session_id: str | None = None,
) -> dict[str, Any]:
    script = build_get_image_hash_script(
        {"designId": design_id, "pageId": page_id, "dishId": dish_id}
    )
    return client.use_design_script(
        script,
        f"Read image hash for dish {dish_id}",
        batch_session_id=batch_session_id,
        batch_session_mode="continue" if batch_session_id else None,
    )


def close_cutout_plugin(client: ZeroMcpClient) -> dict[str, Any]:
    return client.use_design_script(CLOSE_PLUGIN_SCRIPT, "Close Zero cutout plugin")


def select_dish_image_node(
    client: ZeroMcpClient,
    *,
    design_id: str,
    page_id: str,
    dish_id: str,
    node_name: str,
    batch_session_id: str | None = None,
) -> dict[str, Any]:
    script = build_select_node_script(
        {
            "designId": design_id,
            "pageId": page_id,
            "dishId": dish_id,
            "nodeName": node_name,
        }
    )
    return client.use_design_script(
        script,
        f"Select image node for dish {dish_id}",
        batch_session_id=batch_session_id,
        batch_session_mode="continue" if batch_session_id else None,
    )


def invoke_cutout_plugin(
    client: ZeroMcpClient,
    plugin_id: str,
    *,
    command: str = "",
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"pluginId": plugin_id}
    if command:
        arguments["command"] = command
    result = client.call_tool("invoke_plugin", arguments)
    payload = extract_tool_json(result)
    if isinstance(payload, dict):
        return payload
    return {"result": payload}


def build_relay_cutout_script(config: dict[str, Any]) -> str:
    return (
        _inject_target_page_script(RELAY_CUTOUT_SCRIPT)
        .replace("__CONFIG_JSON__", json.dumps(config, ensure_ascii=False))
    )


def invoke_relay_cutout(
    client: ZeroMcpClient,
    *,
    design_id: str,
    page_id: str,
    dish_id: str,
    method_name: str,
    node_name: str,
    overwrite: bool,
) -> dict[str, Any]:
    script = build_relay_cutout_script(
        {
            "designId": design_id,
            "pageId": page_id,
            "dishId": dish_id,
            "methodName": method_name,
            "nodeName": node_name,
            "overwrite": overwrite,
        }
    )
    return client.use_design_script(script, f"Zero relay cutout for dish {dish_id}")


def invoke_mcp_cutout(
    client: ZeroMcpClient,
    tool_name: str,
    *,
    dish_id: str,
    node_id: str = "",
    input_path: str = "",
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"dishId": dish_id, "dish_id": dish_id}
    if node_id:
        arguments["nodeId"] = node_id
        arguments["node_id"] = node_id
    if input_path:
        arguments["inputPath"] = input_path
        arguments["input_path"] = input_path
        arguments["imagePath"] = input_path
        arguments["image_path"] = input_path
    result = client.call_tool(tool_name, arguments)
    payload = extract_tool_json(result)
    if isinstance(payload, dict):
        return payload
    return {"result": payload}


def append_log(log_path: Path, row: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    exists = log_path.exists()
    with log_path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        if not exists:
            writer.writeheader()
        writer.writerow({field: row.get(field, "") for field in LOG_FIELDS})


def run_dry_run(
    jobs: list[CutoutJob],
    pre_errors: list[str],
    *,
    method_kind: str,
    method_name: str,
    node_name: str,
    discovery: dict[str, Any],
    sleep_seconds: float,
    plugin_command: str,
    wait_seconds: float,
    require_hash_change: bool,
) -> int:
    print("=== Zero in-design cutout dry_run ===")
    print(f"  jobs: {len(jobs)}")
    print(f"  method: {method_kind}:{method_name}")
    print(f"  sleep_between_dishes: {sleep_seconds}s")
    print(f"  plugin_command: {plugin_command or '(open only)'}")
    print(f"  wait_for_hash_change: {wait_seconds}s (require={require_hash_change})")
    if pre_errors:
        print(f"  pre-check errors: {len(pre_errors)}")
        for item in pre_errors[:10]:
            print(f"    - {item}")
        if len(pre_errors) > 10:
            print(f"    ... (+{len(pre_errors) - 10} more)")

    print("\n=== Discovery summary ===")
    print(f"  has_cutout_capability: {discovery.get('has_cutout_capability')}")
    recommended = discovery.get("recommended_methods") or []
    if recommended:
        print("  recommended_methods:")
        for entry in recommended:
            print(f"    - {entry}")

    if method_kind == "plugin":
        print("  plugin path: select node -> closePlugin -> invoke_plugin -> wait for imageHash change.")
        print("  NOTE: MCP invoke_plugin opens the UI; cutout only applies if Zero runs it on selection.")

    if not jobs:
        print("\n  dry_run: FAILED — no jobs to process")
        return 1
    if pre_errors and "no_zero_dish_frames" not in pre_errors:
        print("\n  dry_run: FAILED — fix pre-check errors")
        return 1

    print("\n  dry_run: PASSED — ready for apply")
    print("  Prerequisite: each dish frame already contains an image layer to cut out.")
    return 0


def run_apply(
    client: ZeroMcpClient,
    jobs: list[CutoutJob],
    *,
    design_id: str,
    page_id: str,
    method_kind: str,
    method_name: str,
    node_name: str,
    overwrite: bool,
    log_path: Path,
    verbose: bool,
    plugin_command: str = "",
    sleep_seconds: float = 0.5,
    wait_seconds: float = 8.0,
    require_hash_change: bool = True,
    batch_session_id: str | None = None,
) -> RunSummary:
    summary = RunSummary(total=len(jobs))
    for index, job in enumerate(jobs):
        rel_input = (
            str(job.input_path.relative_to(ROOT))
            if job.input_path is not None
            else f"zero_frame:{job.frame_id or job.dish_id}"
        )
        try:
            if method_kind == "plugin":
                before_hash = get_dish_image_hash(
                    client,
                    design_id=design_id,
                    page_id=page_id,
                    dish_id=job.dish_id,
                    batch_session_id=batch_session_id,
                )
                hash_before = str(before_hash.get("imageHash", ""))
                node_id = str(before_hash.get("nodeId", ""))

                selection = select_dish_image_node(
                    client,
                    design_id=design_id,
                    page_id=page_id,
                    dish_id=job.dish_id,
                    node_name=node_name,
                    batch_session_id=batch_session_id,
                )
                if not selection.get("ok"):
                    payload = selection
                    ok = False
                    reason = str(selection.get("reason", selection.get("status", "")))
                else:
                    node_id = str(selection.get("nodeId", node_id))
                    close_cutout_plugin(client)
                    payload = invoke_cutout_plugin(
                        client,
                        method_name,
                        command=plugin_command,
                    )
                    invoked = bool(payload.get("invoked", True))
                    if not invoked:
                        ok = False
                        reason = "plugin_not_invoked"
                    elif require_hash_change:
                        deadline = time.time() + max(0.5, wait_seconds)
                        hash_after = hash_before
                        while time.time() < deadline:
                            time.sleep(0.75)
                            after_hash = get_dish_image_hash(
                                client,
                                design_id=design_id,
                                page_id=page_id,
                                dish_id=job.dish_id,
                                batch_session_id=batch_session_id,
                            )
                            hash_after = str(after_hash.get("imageHash", ""))
                            if hash_after and hash_after != hash_before:
                                ok = True
                                reason = "cutout_applied"
                                payload = {**payload, "hashBefore": hash_before, "hashAfter": hash_after}
                                break
                        else:
                            ok = False
                            reason = "cutout_not_applied_no_hash_change"
                            payload = {
                                **payload,
                                "hashBefore": hash_before,
                                "hashAfter": hash_after,
                            }
                    else:
                        ok = True
                        reason = str(payload.get("mode", "plugin_invoked"))
            elif method_kind == "relay":
                payload = invoke_relay_cutout(
                    client,
                    design_id=design_id,
                    page_id=page_id,
                    dish_id=job.dish_id,
                    method_name=method_name,
                    node_name=node_name,
                    overwrite=overwrite,
                )
                ok = bool(payload.get("ok"))
                reason = str(payload.get("reason", "") or payload.get("status", ""))
                node_id = str(payload.get("nodeId", ""))
            else:
                payload = invoke_mcp_cutout(
                    client,
                    method_name,
                    dish_id=job.dish_id,
                    input_path=str(job.input_path),
                )
                ok = bool(payload.get("ok", payload.get("success", True)))
                reason = str(payload.get("reason", payload.get("error", "")))
                node_id = str(payload.get("nodeId", payload.get("node_id", "")))
        except Exception as exc:  # noqa: BLE001
            ok = False
            reason = f"{type(exc).__name__}: {exc}"
            node_id = ""
            payload = {}

        status = "success" if ok else "failed"
        if ok:
            summary.success += 1
        else:
            summary.failed += 1
            summary.failed_dish_ids.append(job.dish_id)

        append_log(
            log_path,
            {
                "dish_id": job.dish_id,
                "container_type": job.container_type,
                "input_path": rel_input,
                "method": f"{method_kind}:{method_name}",
                "status": status,
                "reason": reason,
                "node_id": node_id,
                "timestamp": utc_now(),
            },
        )
        if verbose or not ok:
            print(f"  [{status}] {job.dish_id} {method_kind}:{method_name} {reason}")
        elif ok:
            print(f"  [success] {job.dish_id}")

        if verbose and payload:
            preview = json.dumps(payload, ensure_ascii=False)[:300]
            print(f"    payload: {preview}")

        if ok and method_kind == "plugin" and sleep_seconds > 0 and index < len(jobs) - 1:
            time.sleep(sleep_seconds)

    return summary


def main() -> int:
    args = parse_args()
    config = load_config()
    design_id, page_id = resolve_design(args, config)
    mcp_url = str(
        args.mcp_url or (config.get("zero") or {}).get("mcp_url") or DEFAULT_MCP_URL
    ).strip()
    input_dir = resolve_path(args.input_dir)
    excel_path = resolve_path(args.excel_path)
    log_path = resolve_path(args.log_path)

    try:
        target_ids = parse_target_ids(args)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1

    container_types = load_excel_container_types(excel_path)

    client = ZeroMcpClient(url=mcp_url)
    try:
        discovery = discover_cutout_capabilities(
            client,
            design_id=design_id,
            page_id=page_id,
        )
        method_kind, method_name, node_name, sleep_seconds, plugin_command, wait_seconds, require_hash_change = (
            resolve_cutout_settings(args, config, discovery)
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}")
        print("Run discovery first: NO_PROXY=127.0.0.1,localhost python3 scripts/zero_mcp_discover_cutout.py")
        return 1

    if args.source == "zero_frames":
        jobs, pre_errors = scan_zero_frame_jobs(
            client,
            design_id=design_id,
            page_id=page_id,
            container_types=container_types,
            target_ids=target_ids,
        )
    else:
        jobs, pre_errors = scan_candidate_jobs(
            input_dir, container_types, target_ids
        )

    if args.mode == "dry_run":
        return run_dry_run(
            jobs,
            pre_errors,
            method_kind=method_kind,
            method_name=method_name,
            node_name=node_name,
            discovery=discovery,
            sleep_seconds=sleep_seconds,
            plugin_command=plugin_command,
            wait_seconds=wait_seconds,
            require_hash_change=require_hash_change,
        )

    if pre_errors and not jobs:
        print("ERROR: pre-check failed; fix before apply")
        for item in pre_errors[:20]:
            print(f"  - {item}")
        return 1

    batch_session_id = f"zero-cutout-{uuid.uuid4().hex[:12]}"
    summary = run_apply(
        client,
        jobs,
        design_id=design_id,
        page_id=page_id,
        method_kind=method_kind,
        method_name=method_name,
        node_name=node_name,
        overwrite=args.overwrite,
        log_path=log_path,
        verbose=args.verbose,
        plugin_command=plugin_command,
        sleep_seconds=sleep_seconds,
        wait_seconds=wait_seconds,
        require_hash_change=require_hash_change,
        batch_session_id=batch_session_id,
    )
    print("\n=== Apply summary ===")
    print(f"  total: {summary.total}")
    print(f"  success: {summary.success}")
    print(f"  failed: {summary.failed}")
    if summary.failed_dish_ids:
        print(f"  failed dish_ids: {', '.join(summary.failed_dish_ids[:20])}")
    print(f"  log: {log_path.relative_to(ROOT)}")
    return 0 if summary.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
