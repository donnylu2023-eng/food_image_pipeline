"""Discover Zero MCP / relay APIs for background removal and image cutout.

Run with Zero desktop open on the target design and MCP listening on 127.0.0.1:27618.

Example:
  NO_PROXY=127.0.0.1,localhost python3 scripts/zero_mcp_discover_cutout.py
  NO_PROXY=127.0.0.1,localhost python3 scripts/zero_mcp_discover_cutout.py --json-out logs/zero_mcp_cutout_discovery.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from utils import load_config, resolve_path, utc_now
from zero_mcp_client import (
    DEFAULT_DESIGN_ID,
    DEFAULT_DESIGN_URL,
    DEFAULT_MCP_URL,
    DEFAULT_PAGE_ID,
    ZeroMcpClient,
    discover_cutout_capabilities,
    summarize_tool,
)


def parse_design_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    design_id = str(query.get("id", [""])[0]).strip()
    page_id = unquote(str(query.get("page_id", [""])[0]).strip())
    return design_id, page_id


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="List Zero MCP tools and probe relay API for cutout / remove-background support."
    )
    parser.add_argument("--mcp-url", default=DEFAULT_MCP_URL)
    parser.add_argument("--design-id", default="")
    parser.add_argument("--page-id", default="")
    parser.add_argument("--design-url", default="")
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional path to write full discovery JSON (default: print only).",
    )
    parser.add_argument(
        "--list-all-tools",
        action="store_true",
        help="Print every MCP tool name and schema property keys.",
    )
    return parser.parse_args()


def resolve_design(args: argparse.Namespace, config: dict[str, Any]) -> tuple[str, str, str]:
    zero_cfg = config.get("zero") or {}
    design_url = (
        str(args.design_url or zero_cfg.get("design_url") or DEFAULT_DESIGN_URL).strip()
    )
    design_id = str(args.design_id or zero_cfg.get("design_id") or DEFAULT_DESIGN_ID).strip()
    page_id = str(args.page_id or zero_cfg.get("page_id") or DEFAULT_PAGE_ID).strip()
    if design_url:
        parsed_design_id, parsed_page_id = parse_design_url(design_url)
        if parsed_design_id:
            design_id = parsed_design_id
        if parsed_page_id:
            page_id = parsed_page_id
    return design_id, page_id, design_url


def print_tool_table(tools: list[dict[str, Any]]) -> None:
    print("\n=== All MCP tools ===")
    if not tools:
        print("  (none)")
        return
    for tool in tools:
        summary = summarize_tool(tool)
        props = ", ".join(summary["properties"]) or "(no properties)"
        required = ", ".join(summary["required"]) or "-"
        print(f"  - {summary['name']}")
        desc = str(summary["description"] or "").strip()
        if desc:
            print(f"      desc: {desc[:160]}")
        print(f"      props: {props}")
        print(f"      required: {required}")


def print_discovery_report(report: dict[str, Any]) -> int:
    print("=== Zero cutout capability discovery ===")
    print(f"  timestamp: {utc_now()}")
    print(f"  mcp_tool_count: {report['mcp_tool_count']}")

    cutout_tools = report.get("cutout_mcp_tools") or []
    known_mcp = report.get("known_cutout_mcp_tools_present") or []
    relay_matches = report.get("relay_keyword_matches") or []
    known_relay = report.get("known_relay_methods_present") or {}
    recommended = report.get("recommended_methods") or []

    print("\n=== MCP cutout-related tools (name/desc keyword match) ===")
    if cutout_tools:
        for tool in cutout_tools:
            print(f"  - {tool['name']}: props={tool['properties']}")
    else:
        print("  (none matched by keyword)")

    print("\n=== Known cutout MCP tool names present ===")
    if known_mcp:
        for name in known_mcp:
            print(f"  - {name}")
    else:
        print("  (none of the known names are registered)")

    cutout_plugins = report.get("cutout_plugins") or []
    print("\n=== Cutout plugins (list_plugins) ===")
    if cutout_plugins:
        for plugin in cutout_plugins:
            caps = plugin.get("capabilities") or []
            cap_count = len(caps) if isinstance(caps, list) else 0
            print(
                f"  - pluginId={plugin.get('pluginId')} "
                f"name={plugin.get('name')} "
                f"capabilities={cap_count}"
            )
            if plugin.get("description"):
                print(f"      desc: {str(plugin.get('description'))[:120]}")
        if report.get("has_invoke_plugin"):
            print("  invoke path: MCP invoke_plugin (fire-and-forget; may open plugin UI)")
    else:
        print("  (no cutout-related plugins found for current user/design)")

    print("\n=== relay API keyword matches ===")
    if relay_matches:
        for name in relay_matches:
            print(f"  - {name}")
    else:
        print("  (no relay function names matched cutout keywords)")

    print("\n=== Known relay cutout method probes (typeof === 'function') ===")
    any_known = False
    for name, present in sorted(known_relay.items()):
        if present:
            any_known = True
            print(f"  - {name}: YES")
    if not any_known:
        print("  (none of the known method names exist on relay)")

    relay_probe = report.get("relay_probe") or {}
    if relay_probe.get("relayFunctionCount") is not None:
        print(f"\n  relay function count: {relay_probe.get('relayFunctionCount')}")
        sample = relay_probe.get("relayFunctionSample") or []
        if sample:
            preview = ", ".join(sample[:20])
            print(f"  relay function sample: {preview}")
            if len(sample) > 20:
                print(f"    ... (+{len(sample) - 20} more in JSON)")

    print("\n=== Recommended integration methods ===")
    if recommended:
        for method in recommended:
            print(f"  - {method}")
    else:
        print("  (none — Zero MCP likely has no automated cutout API today)")

    print("\n=== Verdict ===")
    if report.get("has_dedicated_cutout_tool"):
        print("  FOUND dedicated cutout API (MCP tool or relay method).")
        print("  Next: zero_batch_cutout_in_design.py --mode dry_run --method <recommended>")
        return 0

    if report.get("has_cutout_plugin_path"):
        print("  FOUND built-in/plugin cutout path via invoke_plugin (no dedicated remove_background tool).")
        print("  Default plugin id:", report.get("default_cutout_plugin_id"))
        print("  Limitation: invoke_plugin is fire-and-forget and may require UI confirmation per image.")
        print("  Next: zero_batch_cutout_in_design.py --mode dry_run --method plugin:<pluginId>")
        return 0

    if report.get("has_cutout_capability"):
        print("  FOUND weak/indirect matches only — verify manually before batch apply.")
        return 0

    print("  NOT FOUND: no cutout/remove-background MCP tool, relay method, or plugin.")
    print("  Fallback: scripts/05_cutout_food_only.py (local template differencing).")
    return 2


def main() -> int:
    args = parse_args()
    config = load_config()
    design_id, page_id, design_url = resolve_design(args, config)
    mcp_url = str(args.mcp_url or (config.get("zero") or {}).get("mcp_url") or DEFAULT_MCP_URL)

    print(f"MCP URL: {mcp_url}")
    print(f"Design: {design_id}  page: {page_id}")
    if design_url:
        print(f"Design URL: {design_url}")

    client = ZeroMcpClient(url=mcp_url)
    try:
        tools = client.list_tools()
        report = discover_cutout_capabilities(
            client,
            design_id=design_id,
            page_id=page_id,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"\nERROR: {type(exc).__name__}: {exc}")
        print("\nEnsure:")
        print("  1. Zero desktop app is running")
        print("  2. Target design file is open on the configured page")
        print("  3. MCP is enabled (default http://127.0.0.1:27618/mcp)")
        print("  4. NO_PROXY=127.0.0.1,localhost is set for local MCP calls")
        return 1

    if args.list_all_tools:
        print_tool_table(tools)

    if args.json_out:
        out_path = resolve_path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "timestamp": utc_now(),
            "mcp_url": mcp_url,
            "design_id": design_id,
            "page_id": page_id,
            "design_url": design_url,
            **report,
            "all_mcp_tools": [summarize_tool(tool) for tool in tools],
        }
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nWrote JSON report: {out_path}")

    return print_discovery_report(report)


if __name__ == "__main__":
    sys.exit(main())
