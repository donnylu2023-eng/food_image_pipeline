"""HTTP MCP client for Zero Design (Relay) and placement script helpers."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

DEFAULT_MCP_URL = "http://127.0.0.1:27618/mcp"
DEFAULT_DESIGN_ID = "1998737333305757698"
DEFAULT_PAGE_ID = "2342:2"
DEFAULT_DESIGN_URL = (
    "https://relay.jd.com/file/design?id=1998737333305757698&page_id=2342%3A2"
)

TEMPLATE_STRUCTURE = {
    "plate": {"frame": "plate", "rule": "plate_rule", "shadow": "yingplate"},
    "bowl": {"frame": "bowl", "rule": "bowl_rule", "shadow": "yingbowl"},
}

SWITCH_TARGET_PAGE_SCRIPT = """
async function switchToTargetPage(designId, pageId) {
  const actualFileKey = relay.fileKey || '';
  if (designId && actualFileKey && actualFileKey !== designId) {
    throw new Error(`wrong_design_file:${actualFileKey}`);
  }
  const pageNode = await relay.getNodeByIdAsync(pageId);
  if (!pageNode || pageNode.type !== 'PAGE') {
    throw new Error(`page_not_found:${pageId}`);
  }
  await relay.setCurrentPageAsync(pageNode);
  return relay.currentPage;
}
"""


def parse_sse_messages(text: str) -> list[dict[str, Any]]:
    pattern = re.compile(r"^data: (.+)$", re.MULTILINE)
    messages: list[dict[str, Any]] = []
    for match in pattern.finditer(text):
        try:
            messages.append(json.loads(match.group(1)))
        except json.JSONDecodeError:
            continue
    return messages


@dataclass
class ZeroMcpClient:
    url: str = DEFAULT_MCP_URL
    timeout_seconds: int = 180

    def __post_init__(self) -> None:
        self._request_id = 0
        self._initialized = False

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _post(self, method: str, params: dict[str, Any] | None = None, *, req_id: int | None = 1) -> dict[str, Any]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            body["id"] = req_id
        if params is not None:
            body["params"] = params
        response = requests.post(
            self.url,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json=body,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        messages = parse_sse_messages(response.text)
        if req_id is None:
            return messages[-1] if messages else {}
        for message in reversed(messages):
            if message.get("id") == req_id:
                return message
        return messages[-1] if messages else {}

    def initialize(self) -> None:
        if self._initialized:
            return
        result = self._post(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "zero-batch-place-food", "version": "1.1"},
            },
            req_id=self._next_id(),
        )
        if "error" in result:
            raise RuntimeError(f"MCP initialize failed: {result['error']}")
        self._post("notifications/initialized", {}, req_id=None)
        self._initialized = True

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.initialize()
        result = self._post(
            "tools/call",
            {"name": name, "arguments": arguments},
            req_id=self._next_id(),
        )
        if "error" in result:
            raise RuntimeError(f"MCP tool {name} failed: {result['error']}")
        return result.get("result", {})

    def list_tools(self) -> list[dict[str, Any]]:
        self.initialize()
        result = self._post("tools/list", {}, req_id=self._next_id())
        if "error" in result:
            raise RuntimeError(f"MCP tools/list failed: {result['error']}")
        return list((result.get("result") or {}).get("tools") or [])

    def use_design_script(
        self,
        code: str,
        description: str,
        *,
        batch_session_id: str | None = None,
        batch_session_mode: str | None = None,
    ) -> Any:
        arguments: dict[str, Any] = {"code": code, "description": description}
        if batch_session_id:
            arguments["batchSessionId"] = batch_session_id
            arguments["batchSessionMode"] = batch_session_mode or "continue"
        result = self.call_tool("use_design_script", arguments)
        return extract_tool_json(result)


def extract_tool_json(result: dict[str, Any]) -> Any:
    if result.get("isError"):
        content = result.get("content") or []
        texts = [item.get("text", "") for item in content if item.get("type") == "text"]
        message = "\n".join(texts).strip() or "unknown MCP tool error"
        raise RuntimeError(message)

    content = result.get("content") or []
    texts = [item.get("text", "") for item in content if item.get("type") == "text"]
    if not texts:
        raise RuntimeError(f"MCP tool returned empty content: {result!r}")

    for text in texts:
        combined = text.strip()
        if not combined:
            continue
        try:
            return json.loads(combined)
        except json.JSONDecodeError:
            continue

    combined = "\n".join(texts).strip()
    if not combined:
        raise RuntimeError("MCP tool returned empty text payload")
    try:
        return json.loads(combined)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"MCP tool returned non-JSON payload: {combined[:500]}") from exc


VERIFY_CANVAS_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__

const TEMPLATES = __TEMPLATES_JSON__;
const designId = __DESIGN_ID_JSON__;
const pageId = __PAGE_ID_JSON__;

function findDeep(root, name) {
  if (!root) return null;
  if (root.name === name) return root;
  if (!root.children) return null;
  for (const child of root.children) {
    const hit = findDeep(child, name);
    if (hit) return hit;
  }
  return null;
}

function nodeInfo(node) {
  return node
    ? {
        id: node.id,
        type: node.type,
        name: node.name,
        x: node.x,
        y: node.y,
        width: node.width,
        height: node.height,
        parent: node.parent ? node.parent.name : null,
      }
    : null;
}

function buildTree(node, depth = 0, maxDepth = 4) {
  if (!node || depth > maxDepth) return null;
  const entry = {
    name: node.name || '',
    type: node.type,
    id: node.id,
  };
  if (node.children && depth < maxDepth) {
    entry.children = node.children
      .map((child) => buildTree(child, depth + 1, maxDepth))
      .filter(Boolean);
  }
  return entry;
}

let page;
try {
  page = await switchToTargetPage(designId, pageId);
} catch (err) {
  const message = String(err);
  if (message.includes('wrong_design_file:')) {
    return {
      ok: false,
      error: message,
      expectedDesignId: designId,
      actualFileKey: relay.fileKey || '',
    };
  }
  if (message.includes('page_not_found:')) {
    return {
      ok: false,
      error: message,
      expectedPageId: pageId,
      actualFileKey: relay.fileKey || '',
      pages: relay.root.children.map((p) => ({ id: p.id, name: p.name })),
    };
  }
  throw err;
}

const templates = {};
const missing = [];
const found = {};

for (const [key, names] of Object.entries(TEMPLATES)) {
  const frame = page.findOne((n) => n.name === names.frame && n.type === 'FRAME');
  const rule = frame ? findDeep(frame, names.rule) : null;
  const shadow = frame ? findDeep(frame, names.shadow) : null;

  templates[key] = {
    frame: nodeInfo(frame),
    rule: nodeInfo(rule),
    shadow: nodeInfo(shadow),
    tree: frame ? buildTree(frame) : null,
  };

  found[names.frame] = templates[key].frame;
  found[names.rule] = templates[key].rule;
  found[names.shadow] = templates[key].shadow;

  if (!frame) missing.push(names.frame);
  if (!rule) missing.push(`${names.frame}/${names.rule}`);
  if (!shadow) missing.push(`${names.frame}/${names.shadow}`);
}

return {
  ok: missing.length === 0,
  designId,
  pageId: page.id,
  pageName: page.name,
  actualFileKey: relay.fileKey || '',
  templates,
  found,
  missing,
};
"""


IMAGE_UPLOAD_NAMESPACE = "food_image_pipeline"
IMAGE_CHUNK_SIZE = 40000
IMAGE_STAGING_PAGE_SWITCH = """
const pageNode = await relay.getNodeByIdAsync(__PAGE_ID_JSON__);
await relay.setCurrentPageAsync(pageNode);
"""

IMAGE_IMPORT_HELPER_SCRIPT = """
async function importFoodImage(config) {
  const {
    imageBase64,
    imageUrl,
    imageImportMethod,
    uploadNodeId,
    cleanupStaging,
    localPath,
    servedImageUrl,
  } = config;
  let methodUsed = imageImportMethod || 'base64';
  let importResponse = null;
  let image = null;

  try {
    if (uploadNodeId) {
      methodUsed = 'text_node_staging';
      const node = await relay.getNodeByIdAsync(uploadNodeId);
      if (!node) {
        return {
          ok: false,
          error: 'image_import_failed:missing_staging_text_node',
          image_import_method: methodUsed,
          image_import_response: { uploadNodeId },
          local_path: localPath || '',
          image_url: servedImageUrl || imageUrl || '',
          mcp_response: null,
        };
      }
      const b64 = node.characters || '';
      if (!b64) {
        return {
          ok: false,
          error: 'image_import_failed:empty_staging_text_node',
          image_import_method: methodUsed,
          image_import_response: { uploadNodeId },
          local_path: localPath || '',
          image_url: servedImageUrl || imageUrl || '',
          mcp_response: null,
        };
      }
      const bytes = relay.base64Decode(b64);
      image = relay.createImage(bytes);
      importResponse = {
        method: methodUsed,
        uploadNodeId,
        b64Len: b64.length,
        byteLength: bytes?.length ?? 0,
      };
      if (cleanupStaging !== false) {
        node.remove();
      }
    } else if (methodUsed === 'base64' && imageBase64) {
      const bytes = relay.base64Decode(imageBase64);
      if (!bytes || !bytes.length) {
        return {
          ok: false,
          error: 'image_import_failed:empty_base64_payload',
          image_import_method: 'base64',
          image_import_response: { byteLength: 0 },
          local_path: localPath || '',
          image_url: servedImageUrl || '',
          mcp_response: null,
        };
      }
      image = relay.createImage(bytes);
      importResponse = { method: 'base64', byteLength: bytes.length };
    } else if ((methodUsed === 'url' || methodUsed === 'auto') && imageUrl) {
      methodUsed = 'url';
      image = await relay.createImageAsync(imageUrl);
      importResponse = { method: 'url', imageUrl };
    } else {
      return {
        ok: false,
        error: 'image_import_failed:no_image_payload',
        image_import_method: methodUsed,
        image_import_response: null,
        local_path: localPath || '',
        image_url: servedImageUrl || imageUrl || '',
        mcp_response: null,
      };
    }
  } catch (err) {
    return {
      ok: false,
      error: `image_import_failed:${String(err)}`,
      image_import_method: methodUsed,
      image_import_response: importResponse,
      local_path: localPath || '',
      image_url: servedImageUrl || imageUrl || '',
      mcp_response: image,
    };
  }

  if (!image || !image.hash) {
    return {
      ok: false,
      error: 'image_import_failed:null_image_or_missing_hash',
      image_import_method: methodUsed,
      image_import_response: importResponse,
      local_path: localPath || '',
      image_url: servedImageUrl || imageUrl || '',
      mcp_response: image,
    };
  }

  return {
    ok: true,
    image,
    imageHash: image.hash,
    image_asset_hash: image.hash,
    image_import_method: methodUsed,
    image_import_response: importResponse,
    local_path: localPath || '',
    image_url: servedImageUrl || imageUrl || '',
    mcp_response: { hash: image.hash },
  };
}
"""

TEST_IMAGE_IMPORT_SCRIPT = """
__IMAGE_IMPORT_HELPER_SCRIPT__
const CONFIG = __CONFIG_JSON__;
return await importFoodImage(CONFIG);
"""

PLACE_FOOD_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__
__IMAGE_IMPORT_HELPER_SCRIPT__

const CONFIG = __CONFIG_JSON__;

function findDeep(root, name) {
  if (!root) return null;
  if (root.name === name) return root;
  if (!root.children) return null;
  for (const child of root.children) {
    const hit = findDeep(child, name);
    if (hit) return hit;
  }
  return null;
}

function nodeInfo(node) {
  return node
    ? { id: node.id, type: node.type, x: node.x, y: node.y, width: node.width, height: node.height }
    : null;
}

function insertAboveShadow(parent, shadowNode, newNode) {
  if (!shadowNode || !parent) {
    parent.appendChild(newNode);
    return;
  }
  const shadowIndex = parent.children.indexOf(shadowNode);
  if (shadowIndex < 0) {
    parent.appendChild(newNode);
    return;
  }
  parent.insertChild(shadowIndex + 1, newNode);
}

function hideTemplateCeramicLayers(frame, keepNames) {
  const keep = new Set(keepNames || []);
  function walk(node) {
    if (!node) return;
    if (
      node !== frame &&
      node.type === 'RECTANGLE' &&
      node.fills &&
      node.fills.some((fill) => fill.type === 'IMAGE')
    ) {
      const name = node.name || '';
      const isShadow = /ying/i.test(name);
      const isRule = /rule/i.test(name);
      const isFood = /_png$/i.test(name);
      if (!keep.has(name) && !isShadow && !isRule && !isFood) {
        if (typeof node.visible !== 'undefined') {
          node.visible = false;
        }
      }
    }
    if (node.children) {
      for (const child of node.children) {
        walk(child);
      }
    }
  }
  walk(frame);
}

function expandRuleRect(rule, insets) {
  const left = Number(insets?.left) || 0;
  const right = Number(insets?.right) || 0;
  const top = Number(insets?.top) || 0;
  const bottom = Number(insets?.bottom) || 0;
  return {
    x: rule.x - left,
    y: rule.y - top,
    width: rule.width + left + right,
    height: rule.height + top + bottom,
  };
}

async function placeFood(config) {
  const {
    designId,
    pageId,
    dishId,
    containerType,
    templatePlate,
    templateBowl,
    rulePlate,
    ruleBowl,
    shadowPlate,
    shadowBowl,
    expandLeft,
    expandRight,
    expandTop,
    expandBottom,
    useBowlContainerContourAlign,
    bowlBbox,
    imageWidth,
    imageHeight,
    imageUrl,
    imageBase64,
    imageImportMethod,
    uploadNodeId,
    cleanupStaging,
    localPath,
    servedImageUrl,
    overwrite,
    gapX,
    hideRuleAfterPlace,
    hideTemplateCeramicAfterPlace,
  } = config;

  const templateName = containerType === 'plate' ? templatePlate : templateBowl;
  const ruleName = containerType === 'plate' ? rulePlate : ruleBowl;
  const shadowName = containerType === 'plate' ? shadowPlate : shadowBowl;

  const importResult = await importFoodImage({
    imageBase64,
    imageUrl,
    imageImportMethod,
    uploadNodeId,
    cleanupStaging,
    localPath,
    servedImageUrl,
  });
  if (!importResult.ok) {
    return {
      success: false,
      placed_success: false,
      error: importResult.error,
      dishId,
      containerType,
      template_used: templateName,
      rule_found: false,
      shadow_found: false,
      image_found: Boolean(localPath),
      final_frame_name: '',
      image_import_method: importResult.image_import_method,
      image_import_response: importResult.image_import_response,
      image_url: importResult.image_url,
      local_path: importResult.local_path,
      mcp_response: importResult.mcp_response,
    };
  }

  let page;
  try {
    page = await switchToTargetPage(designId, pageId);
  } catch (err) {
    return {
      success: false,
      placed_success: false,
      error: String(err),
      dishId,
      containerType,
      template_used: templateName,
      rule_found: false,
      shadow_found: false,
      image_found: true,
      final_frame_name: '',
      image_import_method: importResult.image_import_method,
      image_import_response: importResult.image_import_response,
      image_asset_hash: importResult.imageHash,
      mcp_response: importResult.mcp_response,
    };
  }

  const existing = page.findOne((n) => n.name === dishId);
  if (existing && !overwrite) {
    return {
      success: false,
      skipped: true,
      placed_success: false,
      error: `frame_exists:${dishId}`,
      frameId: existing.id,
      dishId,
      containerType,
      template_used: templateName,
      rule_found: false,
      shadow_found: false,
      image_found: true,
      final_frame_name: dishId,
      image_import_method: importResult.image_import_method,
      image_import_response: importResult.image_import_response,
      image_asset_hash: importResult.imageHash,
      mcp_response: importResult.mcp_response,
    };
  }
  if (existing && overwrite) {
    existing.remove();
  }

  const template = page.findOne((n) => n.name === templateName && n.type === 'FRAME');
  if (!template) {
    return {
      success: false,
      placed_success: false,
      error: `template_not_found:${templateName}`,
      dishId,
      containerType,
      template_used: templateName,
      rule_found: false,
      shadow_found: false,
      image_found: true,
      final_frame_name: '',
      image_import_method: importResult.image_import_method,
      image_import_response: importResult.image_import_response,
      image_asset_hash: importResult.imageHash,
      mcp_response: importResult.mcp_response,
    };
  }

  let nextX = template.x + template.width + gapX;
  let nextY = template.y;
  for (const child of page.children) {
    if (/^\\d{4}$/.test(child.name || '')) {
      nextX = Math.max(nextX, child.x + child.width + gapX);
    }
  }

  const newFrame = template.clone();
  newFrame.name = dishId;
  newFrame.x = nextX;
  newFrame.y = nextY;
  page.appendChild(newFrame);

  const ruleInClone = findDeep(newFrame, ruleName);
  const shadowInClone = findDeep(newFrame, shadowName);

  if (!ruleInClone) {
    newFrame.remove();
    return {
      success: false,
      placed_success: false,
      error: `rule_not_found_in_clone:${ruleName}`,
      dishId,
      containerType,
      template_used: templateName,
      rule_found: false,
      shadow_found: Boolean(shadowInClone),
      image_found: true,
      final_frame_name: '',
      image_import_method: importResult.image_import_method,
      image_import_response: importResult.image_import_response,
      image_asset_hash: importResult.imageHash,
      mcp_response: importResult.mcp_response,
    };
  }
  if (!shadowInClone) {
    newFrame.remove();
    return {
      success: false,
      placed_success: false,
      error: `shadow_not_found_in_clone:${shadowName}`,
      dishId,
      containerType,
      template_used: templateName,
      rule_found: true,
      shadow_found: false,
      image_found: true,
      final_frame_name: '',
      image_import_method: importResult.image_import_method,
      image_import_response: importResult.image_import_response,
      image_asset_hash: importResult.imageHash,
      mcp_response: importResult.mcp_response,
    };
  }

  const image = importResult.image;
  const expandInsets = {
    left: Number(expandLeft) || 0,
    right: Number(expandRight) || 0,
    top: Number(expandTop) || 0,
    bottom: Number(expandBottom) || 0,
  };
  const ruleRect = nodeInfo(ruleInClone);
  const expandedRect =
    containerType === 'plate' ? expandRuleRect(ruleInClone, expandInsets) : ruleRect;

  let targetRect = expandedRect;
  let alignmentMode = 'canvas_fill';
  let warning = '';
  let scaleX = null;
  let scaleY = null;
  let bowlBboxInfo = null;

  if (
    containerType === 'bowl' &&
    useBowlContainerContourAlign &&
    bowlBbox &&
    bowlBbox.found !== false &&
    Number(bowlBbox.width) > 0 &&
    Number(bowlBbox.height) > 0 &&
    Number(imageWidth) > 0 &&
    Number(imageHeight) > 0
  ) {
    const rx = ruleRect.x;
    const ry = ruleRect.y;
    const rw = ruleRect.width;
    const rh = ruleRect.height;
    const bx = Number(bowlBbox.x) || 0;
    const by = Number(bowlBbox.y) || 0;
    const bw = Number(bowlBbox.width) || 0;
    const bh = Number(bowlBbox.height) || 0;
    const iw = Number(imageWidth) || 0;
    const ih = Number(imageHeight) || 0;
    scaleX = rw / bw;
    scaleY = rh / bh;
    targetRect = {
      x: rx - bx * scaleX,
      y: ry - by * scaleY,
      width: iw * scaleX,
      height: ih * scaleY,
    };
    alignmentMode = 'bowl_container_contour_align';
    bowlBboxInfo = {
      found: true,
      x: bx,
      y: by,
      width: bw,
      height: bh,
      method: bowlBbox.method || 'template_ceramic_diff',
    };
  } else if (containerType === 'bowl' && useBowlContainerContourAlign) {
    warning = 'bowl_bbox_not_found';
    targetRect = ruleRect;
  }

  const plannedFoodRect = {
    x: targetRect.x,
    y: targetRect.y,
    width: targetRect.width,
    height: targetRect.height,
  };

  const foodRect = relay.createRectangle();
  foodRect.name = `${dishId}_png`;
  if (typeof foodRect.unlockAspectRatio === 'function') {
    foodRect.unlockAspectRatio();
  }
  foodRect.resize(plannedFoodRect.width, plannedFoodRect.height);
  foodRect.x = plannedFoodRect.x;
  foodRect.y = plannedFoodRect.y;
  foodRect.layoutPositioning = 'ABSOLUTE';
  foodRect.fills = [
    {
      type: 'IMAGE',
      imageHash: image.hash,
      scaleMode: 'FILL',
    },
  ];

  const shadowParent = shadowInClone.parent || newFrame;
  insertAboveShadow(shadowParent, shadowInClone, foodRect);

  if (hideRuleAfterPlace && typeof ruleInClone.visible !== 'undefined') {
    ruleInClone.visible = false;
  }

  if (hideTemplateCeramicAfterPlace) {
    hideTemplateCeramicLayers(newFrame, [ruleName, shadowName, `${dishId}_png`]);
  }

  const foodRectInfo = nodeInfo(foodRect);

  return {
    success: true,
    placed_success: true,
    dishId,
    containerType,
    template_used: templateName,
    rule_found: true,
    shadow_found: true,
    image_found: true,
    final_frame_name: dishId,
    frameId: newFrame.id,
    foodNodeId: foodRect.id,
    imageUrl: servedImageUrl || imageUrl || '',
    local_path: localPath || '',
    image_import_method: importResult.image_import_method,
    image_import_response: importResult.image_import_response,
    image_asset_hash: importResult.imageHash,
    mcp_response: importResult.mcp_response,
    expandInsets,
    ruleRect,
    expandedRect,
    bowlBbox: bowlBboxInfo,
    placedRect: plannedFoodRect,
    plannedFoodRect,
    alignmentMode,
    warning,
    imageWidth: Number(imageWidth) || 0,
    imageHeight: Number(imageHeight) || 0,
    scaleX,
    scaleY,
    frame: nodeInfo(newFrame),
    rule: ruleRect,
    shadow: nodeInfo(shadowInClone),
    food: foodRectInfo,
  };
}

return await placeFood(CONFIG);
"""


def _inject_target_page_script(script: str) -> str:
    return script.replace("__SWITCH_TARGET_PAGE_SCRIPT__", SWITCH_TARGET_PAGE_SCRIPT)


def _inject_image_import_helper(script: str) -> str:
    return script.replace("__IMAGE_IMPORT_HELPER_SCRIPT__", IMAGE_IMPORT_HELPER_SCRIPT)


def encode_image_base64(image_path: Path) -> str:
    return base64.b64encode(image_path.read_bytes()).decode("ascii")


def upload_image_base64_to_zero(
    client: ZeroMcpClient,
    image_base64: str,
    *,
    page_id: str,
    batch_session_id: str | None = None,
    batch_session_mode: str = "continue",
) -> tuple[str, int]:
    chunks = [
        image_base64[i : i + IMAGE_CHUNK_SIZE]
        for i in range(0, len(image_base64), IMAGE_CHUNK_SIZE)
    ]
    if not chunks:
        raise RuntimeError("image_import_failed:empty_base64_payload")

    page_switch = IMAGE_STAGING_PAGE_SWITCH.replace("__PAGE_ID_JSON__", json.dumps(page_id))

    first_code = (
        page_switch
        + f"const chunk={json.dumps(chunks[0])};"
        + "const node=relay.createText();"
        + "node.characters=chunk;"
        + "relay.currentPage.appendChild(node);"
        + "return { uploadNodeId: node.id, charLen: node.characters.length, total: "
        + str(len(chunks))
        + " };"
    )
    if len(first_code) > 50000:
        raise RuntimeError(
            f"image_import_failed:first_chunk_script_too_large len={len(first_code)}"
        )

    first = client.use_design_script(
        first_code,
        f"Upload image chunk 1/{len(chunks)}",
        batch_session_id=batch_session_id,
        batch_session_mode=batch_session_mode,
    )
    if not isinstance(first, dict) or not first.get("uploadNodeId"):
        raise RuntimeError(f"image_import_failed:staging_node_create_failed mcp_response={first!r}")

    upload_node_id = str(first["uploadNodeId"])
    for index, chunk in enumerate(chunks[1:], start=1):
        code = (
            page_switch
            + f"const node=await relay.getNodeByIdAsync({json.dumps(upload_node_id)});"
            + f"node.characters += {json.dumps(chunk)};"
            + f"return {{ uploadNodeId: node.id, charLen: node.characters.length, chunk: {index}, total: {len(chunks)} }};"
        )
        if len(code) > 50000:
            raise RuntimeError(
                f"image_import_failed:chunk_script_too_large index={index} len={len(code)}"
            )
        client.use_design_script(
            code,
            f"Upload image chunk {index + 1}/{len(chunks)}",
            batch_session_id=batch_session_id,
            batch_session_mode="continue",
        )
    return upload_node_id, len(chunks)


def build_test_image_import_script(config: dict[str, Any]) -> str:
    return (
        _inject_image_import_helper(TEST_IMAGE_IMPORT_SCRIPT)
        .replace("__CONFIG_JSON__", json.dumps(config, ensure_ascii=False))
    )


def build_template_config(
    *,
    template_plate: str = "plate",
    template_bowl: str = "bowl",
    rule_plate: str = "plate_rule",
    rule_bowl: str = "bowl_rule",
    shadow_plate: str = "yingplate",
    shadow_bowl: str = "yingbowl",
) -> dict[str, dict[str, str]]:
    return {
        "plate": {"frame": template_plate, "rule": rule_plate, "shadow": shadow_plate},
        "bowl": {"frame": template_bowl, "rule": rule_bowl, "shadow": shadow_bowl},
    }


def build_verify_script(
    *,
    design_id: str,
    page_id: str,
    templates: dict[str, dict[str, str]] | None = None,
) -> str:
    template_config = templates or TEMPLATE_STRUCTURE
    return (
        _inject_target_page_script(VERIFY_CANVAS_SCRIPT)
        .replace("__TEMPLATES_JSON__", json.dumps(template_config, ensure_ascii=False))
        .replace("__DESIGN_ID_JSON__", json.dumps(design_id))
        .replace("__PAGE_ID_JSON__", json.dumps(page_id))
    )


def build_place_script(config: dict[str, Any]) -> str:
    return (
        _inject_image_import_helper(_inject_target_page_script(PLACE_FOOD_SCRIPT))
        .replace("__CONFIG_JSON__", json.dumps(config, ensure_ascii=False))
    )


CUTOUT_KEYWORDS = (
    "cutout",
    "matting",
    "matte",
    "remove_background",
    "removebackground",
    "remove-bg",
    "removebg",
    "smart_cutout",
    "segment_image",
    "抠图",
    "去背景",
    "透底",
    "透明底",
)

CUTOUT_PLUGIN_KEYWORDS = (
    "抠图",
    "去背景",
    "透底",
    "cutout",
    "remove background",
    "remove-background",
    "matting",
)

RELAY_CUTOUT_FALSE_POSITIVE_SUBSTRINGS = (
    "babelschema",
    "transformer",
    "removetransformer",
)

DEFAULT_CUTOUT_PLUGIN_ID = "1808698711056846850"

KNOWN_CUTOUT_MCP_TOOL_NAMES = (
    "remove_background",
    "removeBackground",
    "remove_bg",
    "cutout_image",
    "cutout",
    "matting",
    "image_matting",
    "segment_image",
    "smart_cutout",
)

KNOWN_CUTOUT_RELAY_METHODS = (
    "removeBackground",
    "removeBackgroundAsync",
    "removeBg",
    "removeBgAsync",
    "cutoutImage",
    "cutoutImageAsync",
    "smartCutout",
    "smartCutoutAsync",
    "imageMatting",
    "imageMattingAsync",
    "segmentImage",
    "segmentImageAsync",
    "applyMatting",
    "applyMattingAsync",
)


def _matches_cutout_keyword(text: str) -> bool:
    lowered = text.lower()
    return any(keyword.lower() in lowered for keyword in CUTOUT_KEYWORDS)


def _matches_cutout_plugin_text(text: str) -> bool:
    lowered = text.lower()
    return any(keyword.lower() in lowered for keyword in CUTOUT_PLUGIN_KEYWORDS)


def _relay_name_is_cutout_candidate(name: str) -> bool:
    lowered = name.lower()
    if any(token in lowered for token in RELAY_CUTOUT_FALSE_POSITIVE_SUBSTRINGS):
        return False
    image_terms = ("image", "bg", "background", "cutout", "matting", "segment", "mask")
    if not any(term in lowered for term in image_terms):
        return False
    return _matches_cutout_keyword(name) or any(
        token in lowered for token in ("removebg", "removebackground", "cutout", "matting")
    )


def list_cutout_plugins(client: ZeroMcpClient) -> list[dict[str, Any]]:
    result = client.call_tool("list_plugins", {})
    plugins = extract_tool_json(result)
    if not isinstance(plugins, list):
        return []

    matched: list[dict[str, Any]] = []
    for plugin in plugins:
        if not isinstance(plugin, dict):
            continue
        plugin_id = str(plugin.get("id", "")).strip()
        name = str(plugin.get("name", "")).strip()
        description = str(plugin.get("description", "")).strip()
        if plugin_id == DEFAULT_CUTOUT_PLUGIN_ID or _matches_cutout_plugin_text(
            f"{name} {description}"
        ):
            matched.append(
                {
                    "pluginId": plugin_id,
                    "name": name,
                    "description": description,
                    "origin": plugin.get("origin", ""),
                    "capabilities": plugin.get("capabilities") or [],
                }
            )
    return matched


def filter_cutout_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for tool in tools:
        name = str(tool.get("name", "")).strip()
        description = str(tool.get("description", "")).strip()
        if _matches_cutout_keyword(name) or _matches_cutout_keyword(description):
            matched.append(tool)
    return matched


def summarize_tool(tool: dict[str, Any]) -> dict[str, Any]:
    schema = tool.get("inputSchema") or {}
    properties = schema.get("properties") or {}
    return {
        "name": tool.get("name", ""),
        "description": tool.get("description", ""),
        "properties": list(properties.keys()),
        "required": list(schema.get("required") or []),
    }


PROBE_RELAY_CUTOUT_SCRIPT = """
__SWITCH_TARGET_PAGE_SCRIPT__

function collectRelayFunctions() {
  const names = new Set();
  for (const key of Object.getOwnPropertyNames(relay)) {
    if (typeof relay[key] === 'function') {
      names.add(key);
    }
  }
  const proto = Object.getPrototypeOf(relay);
  if (proto) {
    for (const key of Object.getOwnPropertyNames(proto)) {
      if (key === 'constructor') continue;
      if (typeof relay[key] === 'function') {
        names.add(key);
      }
    }
  }
  return [...names].sort();
}

const keywords = __KEYWORDS_JSON__;
const knownMethods = __KNOWN_METHODS_JSON__;
const allFunctions = collectRelayFunctions();
const keywordMatches = allFunctions.filter((name) => __RELAY_CUTOUT_FILTER__(name));
const knownPresent = {};
for (const name of knownMethods) {
  knownPresent[name] = typeof relay[name] === 'function';
}
return {
  ok: true,
  designId: __DESIGN_ID_JSON__,
  pageId: __PAGE_ID_JSON__,
  actualFileKey: relay.fileKey || '',
  relayFunctionCount: allFunctions.length,
  keywordMatches,
  knownPresent,
  relayFunctionSample: allFunctions.slice(0, 120),
};
"""


def build_probe_relay_cutout_script(*, design_id: str, page_id: str) -> str:
    relay_filter_js = """
function relayCutoutFilter(name) {
  const lowered = String(name || '').toLowerCase();
  const blocked = __BLOCKED_JSON__;
  if (blocked.some((token) => lowered.includes(String(token).toLowerCase()))) {
    return false;
  }
  const imageTerms = ['image', 'bg', 'background', 'cutout', 'matting', 'segment', 'mask'];
  if (!imageTerms.some((term) => lowered.includes(term))) {
    return false;
  }
  const keywords = __KEYWORDS_JSON__;
  if (keywords.some((kw) => lowered.includes(String(kw).toLowerCase()))) {
    return true;
  }
  return ['removebg', 'removebackground', 'cutout', 'matting'].some((term) => lowered.includes(term));
}
""".strip()
    script = relay_filter_js + "\n" + _inject_target_page_script(PROBE_RELAY_CUTOUT_SCRIPT)
    return (
        script.replace("__RELAY_CUTOUT_FILTER__", "relayCutoutFilter")
        .replace("__BLOCKED_JSON__", json.dumps(list(RELAY_CUTOUT_FALSE_POSITIVE_SUBSTRINGS)))
        .replace("__KEYWORDS_JSON__", json.dumps(list(CUTOUT_KEYWORDS), ensure_ascii=False))
        .replace("__KNOWN_METHODS_JSON__", json.dumps(list(KNOWN_CUTOUT_RELAY_METHODS)))
        .replace("__DESIGN_ID_JSON__", json.dumps(design_id))
        .replace("__PAGE_ID_JSON__", json.dumps(page_id))
    )


def discover_cutout_capabilities(
    client: ZeroMcpClient,
    *,
    design_id: str,
    page_id: str,
) -> dict[str, Any]:
    tools = client.list_tools()
    all_tool_names = sorted({str(tool.get("name", "")).strip() for tool in tools if tool.get("name")})
    cutout_tools = filter_cutout_tools(tools)
    known_mcp_tools = [
        name for name in KNOWN_CUTOUT_MCP_TOOL_NAMES if name in all_tool_names
    ]
    cutout_plugins = list_cutout_plugins(client)
    relay_probe = client.use_design_script(
        build_probe_relay_cutout_script(design_id=design_id, page_id=page_id),
        "Probe relay API for background removal / cutout methods",
    )
    known_relay_present = {
        name: bool(value)
        for name, value in (relay_probe.get("knownPresent") or {}).items()
    }
    relay_keyword_matches = list(relay_probe.get("keywordMatches") or [])
    has_invoke_plugin = "invoke_plugin" in all_tool_names
    has_cutout_mcp_tool = bool(cutout_tools or known_mcp_tools)
    has_cutout_relay_api = bool(
        relay_keyword_matches or any(known_relay_present.values())
    )
    has_cutout_plugin = bool(cutout_plugins) and has_invoke_plugin
    recommended: list[str] = []
    for tool in cutout_tools:
        recommended.append(f"mcp:{tool.get('name', '')}")
    for name in known_mcp_tools:
        entry = f"mcp:{name}"
        if entry not in recommended:
            recommended.append(entry)
    for plugin in cutout_plugins:
        plugin_id = str(plugin.get("pluginId", "")).strip()
        if plugin_id:
            recommended.append(f"plugin:{plugin_id}")
    for name, present in known_relay_present.items():
        if present:
            recommended.append(f"relay:{name}")
    for name in relay_keyword_matches:
        entry = f"relay:{name}"
        if entry not in recommended:
            recommended.append(entry)

    return {
        "mcp_tool_count": len(tools),
        "mcp_tool_names": all_tool_names,
        "cutout_mcp_tools": [summarize_tool(tool) for tool in cutout_tools],
        "known_cutout_mcp_tools_present": known_mcp_tools,
        "cutout_plugins": cutout_plugins,
        "has_invoke_plugin": has_invoke_plugin,
        "default_cutout_plugin_id": DEFAULT_CUTOUT_PLUGIN_ID,
        "relay_probe": relay_probe,
        "relay_keyword_matches": relay_keyword_matches,
        "known_relay_methods_present": known_relay_present,
        "has_cutout_capability": (
            has_cutout_mcp_tool or has_cutout_relay_api or has_cutout_plugin
        ),
        "has_dedicated_cutout_tool": has_cutout_mcp_tool or has_cutout_relay_api,
        "has_cutout_plugin_path": has_cutout_plugin,
        "recommended_methods": recommended,
    }
