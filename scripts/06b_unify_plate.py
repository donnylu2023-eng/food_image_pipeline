"""Unify the plate container and preserve the complete plate edge.

Oxygen-Product-Pro redraws the plate from the reference instead of copying it,
so every dish ends up with a slightly different plate.  A plain rembg cutout
also clips the near-white ceramic rim.  This script fixes both in one pass:

1. Detect the actual plate in the generated scene (near-white + low texture,
   which separates the smooth ceramic from the textured scene background).
2. Warp the fixed ``assets/fixed_plate.png`` template onto that plate box, so
   every dish shares the exact same plate and the rim is complete.
3. Keep the food (coloured foreground) at its original position and composite
   it back on top of the template plate -- no food re-placement, no misalignment.

This script (and its synthetic contact-shadow step below) is specific to the
Oxygen-Product-Pro workflow.  The original image2 / Gemini pipeline uses
``scripts/05_cutout_plate_and_food.py`` for its cutout and keeps that script's
own settings (it removes shadows rather than adding them); do not mix the two.

Plate geometry is expressed as an axis-aligned bounding box (the plate is shot
at a consistent 45-degree angle, so its major axis is horizontal).  Using the
bounding box (instead of ``cv2.fitEllipse`` axes, which underestimate the plate
by ~18%) keeps the template and target sizes consistent and avoids clipping.

Usage:
  U2NET_HOME=$PWD/cache/rembg python3 scripts/06b_unify_plate.py \
      --input-dir output/oxygen_test_candidates \
      --output-dir output/oxygen_test_unified_plate \
      --overwrite
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]

MODEL = "u2net"
CENTER_CANVAS_SIZE = 2048

PLATE_WHITE_V = 175
PLATE_WHITE_S = 45
PLATE_SMOOTH_STD = 12.0
PLATE_SMOOTH_KERNEL = 15
MIN_PLATE_PX = 30000
PLATE_FIXED_WIDTH = 1600

FOOD_WHITE_V = 170
FOOD_WHITE_S = 50
FOOD_SAT_MIN = 50
FOOD_DARK_V = 100

FALLBACK_FOOD_TO_PLATE = 1.42
FOOD_CLIP_SHRINK = 0.90
FOOD_AREA_TARGET = 0.58
FOOD_SCALE_MAX = 2.5
ALPHA_FEATHER_SIGMA = 6.0
SHADOW_SIGMA = 12.0
SHADOW_OPACITY = 0.45
SHADOW_DX = 6
SHADOW_DY = 10
SHADOW_TINT_RATIO = 0.5

# Bowl-specific occlusion geometry.  A bowl is shot from a 45-degree angle, so
# its opening (where the food sits) occupies the upper portion of the bowl
# silhouette and the front wall / near rim occupies the bottom band.  To get the
# perspective right the front wall must be composited *in front of* the food,
# while the food stays in front of the back rim.  BOWL_OPENING_RATIO is the
# fraction of the bowl's vertical extent taken by the opening; the remaining
# bottom band is the front wall that occludes the food's lower edge.  A lower
# ratio means a taller front wall, which tucks more of the dish behind the
# near rim so the rim stays clearly visible in front of the food.
BOWL_OPENING_RATIO = 0.77
# Vertical foreshortening applied to the food when it is placed in a bowl.
# The bowl is shot from a higher angle than the generated scene, so the dish
# must be squashed slightly in Y (and widened to keep its area) so its footprint
# matches the bowl's elliptical opening instead of looking like it stands up.
BOWL_FORESHORTEN = 0.90


def load_settings() -> None:
    """Load Oxygen-specific post-processing settings from the active config.

    The tunable values below are the defaults.  When the active config exposes a
    ``unify_plate`` section (``config.oxygen_test.yaml``), its values override
    these defaults so the Oxygen-Product-Pro adjustments are persisted in the
    config instead of living only in this script.  The original image2 / Gemini
    pipeline is untouched: it uses ``scripts/05_cutout_plate_and_food.py``.
    """
    os.environ.setdefault("FOOD_PIPELINE_CONFIG", "config.oxygen_test.yaml")
    try:
        from utils import load_config

        config = load_config() or {}
        section = config.get("unify_plate") or {}
    except Exception:
        return

    mapping = {
        "food_area_target": "FOOD_AREA_TARGET",
        "food_clip_shrink": "FOOD_CLIP_SHRINK",
        "food_scale_max": "FOOD_SCALE_MAX",
        "alpha_feather_sigma": "ALPHA_FEATHER_SIGMA",
        "shadow_sigma": "SHADOW_SIGMA",
        "shadow_opacity": "SHADOW_OPACITY",
        "shadow_dx": "SHADOW_DX",
        "shadow_dy": "SHADOW_DY",
        "shadow_tint_ratio": "SHADOW_TINT_RATIO",
        "bowl_opening_ratio": "BOWL_OPENING_RATIO",
        "bowl_foreshorten": "BOWL_FORESHORTEN",
    }
    overrides = {}
    for key, name in mapping.items():
        if key in section and section[key] is not None:
            overrides[name] = section[key]
    globals().update(overrides)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Unify plate/bowl container + complete plate edge.")
    parser.add_argument("--input-dir", required=True, help="Directory with generated scene images.")
    parser.add_argument("--output-dir", required=True, help="Directory for final transparent PNGs.")
    parser.add_argument("--dish-id", action="append", default=[], help="Process a single dish_id (repeatable).")
    parser.add_argument("--dish-ids", default="", help="Comma-separated dish_id list.")
    parser.add_argument(
        "--container-type",
        choices=["plate", "bowl"],
        default="plate",
        help="Container template to unify onto (default: plate).",
    )
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing outputs.")
    return parser.parse_args()


def ensure_model_cache() -> None:
    cache_dir = ROOT / "cache" / "rembg"
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("U2NET_HOME", str(cache_dir))


def parse_dish_id_from_filename(filename: str) -> str | None:
    stem = Path(filename).stem
    if "_" in stem:
        return stem.split("_")[0]
    if stem.isdigit():
        return stem
    return None


def list_input_images(input_dir: Path) -> list[Path]:
    if not input_dir.exists():
        return []
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    return sorted(p for p in input_dir.iterdir() if p.suffix.lower() in exts)


def detect_plate_box(rgb: np.ndarray) -> tuple | None:
    """Detect the plate as a near-white, low-texture region.

    Returns ``(cx, cy, width, height)`` of the plate bounding box, or ``None``.
    """
    h, w = rgb.shape[:2]
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    v = hsv[:, :, 2].astype(np.float32)
    s = hsv[:, :, 1].astype(np.float32)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)

    mean = cv2.blur(gray, (PLATE_SMOOTH_KERNEL, PLATE_SMOOTH_KERNEL))
    mean2 = cv2.blur(gray * gray, (PLATE_SMOOTH_KERNEL, PLATE_SMOOTH_KERNEL))
    std = np.sqrt(np.clip(mean2 - mean * mean, 0.0, None))

    near_white = (v > PLATE_WHITE_V) & (s < PLATE_WHITE_S)
    smooth = std < PLATE_SMOOTH_STD
    plate_mask = near_white & smooth

    labels, count = ndimage.label(plate_mask)
    if count == 0:
        return None
    sizes = ndimage.sum(plate_mask, labels, range(1, count + 1))
    keep = int(np.argmax(sizes)) + 1
    comp = labels == keep

    ys, xs = np.where(comp)
    if len(xs) < MIN_PLATE_PX:
        return None

    touches_edge = (
        xs.min() == 0 or ys.min() == 0 or xs.max() == w - 1 or ys.max() == h - 1
    )
    if touches_edge:
        return None

    cx = (xs.min() + xs.max()) / 2.0
    cy = (ys.min() + ys.max()) / 2.0
    width = xs.max() - xs.min() + 1
    height = ys.max() - ys.min() + 1
    return (cx, cy, width, height)


def estimate_plate_from_food(food_mask: np.ndarray) -> tuple:
    """Fallback: place a fixed-size unified plate centred on the food.

    The texture detector fails when the generated background is pure white and
    merges with the near-white plate.  In that case we do not try to guess the
    plate size from the food (which made plates inconsistent); instead we use a
    fixed plate size so every dish shares the same container.
    """
    ys, xs = np.where(food_mask)
    if len(xs) == 0:
        return (0.0, 0.0, PLATE_FIXED_WIDTH, PLATE_FIXED_WIDTH)
    cx = (xs.min() + xs.max()) / 2.0
    cy = (ys.min() + ys.max()) / 2.0
    return (cx, cy, PLATE_FIXED_WIDTH, PLATE_FIXED_WIDTH)


def load_template(container_type: str = "plate") -> np.ndarray:
    path = ROOT / "assets" / f"fixed_{container_type}.png"
    return np.array(Image.open(path).convert("RGBA"))


def template_plate_box(container_type: str = "plate") -> tuple:
    template = load_template(container_type)
    alpha = template[:, :, 3]
    ys, xs = np.where(alpha > 128)
    cx = (xs.min() + xs.max()) / 2.0
    cy = (ys.min() + ys.max()) / 2.0
    width = xs.max() - xs.min() + 1
    height = ys.max() - ys.min() + 1
    return (cx, cy, width, height)


def apply_template_aspect(box: tuple, container_type: str = "plate") -> tuple:
    """Return the box with the template's fixed aspect ratio (unified shape)."""
    cx, cy, width, _height = box
    _tcx, _tcy, tw, th = template_plate_box(container_type)
    height = width * (th / tw)
    return (cx, cy, width, height)


def warp_template_to_box(
    template: np.ndarray,
    target_box: tuple,
    canvas_size: int,
    container_type: str = "plate",
) -> np.ndarray:
    tcx, tcy, tw, th = template_plate_box(container_type)
    cx, cy, width, height = target_box
    sx = width / tw
    sy = height / th
    matrix = np.array(
        [[sx, 0.0, cx - tcx * sx], [0.0, sy, cy - tcy * sy]], dtype=np.float32
    )
    warped = cv2.warpAffine(
        template,
        matrix,
        (canvas_size, canvas_size),
        flags=cv2.INTER_AREA,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0, 0),
    )
    return warped


def split_container_layers(
    warped: np.ndarray,
    target_box: tuple,
    container_type: str = "plate",
) -> tuple:
    """Split the warped container into ``(back, front)`` layers.

    For a plate the whole container is "back" (the food always sits on top of a
    flat plate), so ``front`` is ``None``.  For a bowl the bottom band -- the
    front wall / near rim -- is returned as ``front`` so it can be composited
    *over* the food, keeping the near rim from being occluded by the dish.
    """
    if container_type != "bowl":
        return warped, None

    cx, cy, width, height = target_box
    a = width / 2.0
    b = height / 2.0
    h, w = warped.shape[:2]
    yy, xx = np.ogrid[:h, :w]

    # Opening ellipse: top-aligned, occupying the upper BOWL_OPENING_RATIO of
    # the bowl's vertical extent.  Its bottom arc is the front rim.
    ocy = cy - (1.0 - BOWL_OPENING_RATIO) * b
    ob = BOWL_OPENING_RATIO * b
    rel = np.clip(1.0 - ((xx - cx) / a) ** 2, 0.0, None)
    front_boundary = ocy + ob * np.sqrt(rel)

    front_mask = ((yy >= front_boundary) & (warped[:, :, 3] > 8)).astype(np.float32)
    # Soften the rim line so the front wall fades in over the food's lower edge
    # instead of cutting a hard 1px seam.
    front_mask = cv2.GaussianBlur(front_mask, (0, 0), 3.0)
    bowl_alpha = warped[:, :, 3].astype(np.float32)
    front = warped.copy()
    front[:, :, 3] = (bowl_alpha * front_mask).astype(np.uint8)
    back = warped.copy()
    back[:, :, 3] = (bowl_alpha * (1.0 - front_mask)).astype(np.uint8)
    return back, front


def rembg_foreground(rgb: np.ndarray) -> np.ndarray:
    from rembg import new_session, remove

    session = new_session(MODEL)
    img = Image.fromarray(rgb)
    out = remove(img, session=session, post_process_mask=True)
    alpha = np.array(out.convert("RGBA"))[:, :, 3]
    return alpha


def separate_food(
    rgb: np.ndarray,
    foreground_alpha: np.ndarray,
    plate_box: tuple,
    container_type: str = "plate",
) -> np.ndarray:
    h, w = rgb.shape[:2]
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    v = hsv[:, :, 2]
    s = hsv[:, :, 1]

    fg = foreground_alpha > 16
    # Food = saturated OR dark.  This drops the gray contact shadow and the
    # white plate, which otherwise show up as a stiff dark halo around the food.
    food_mask = fg & ((s > FOOD_SAT_MIN) | (v < FOOD_DARK_V))

    cx, cy, width, height = plate_box
    a = (width / 2.0) * FOOD_CLIP_SHRINK
    b = (height / 2.0) * FOOD_CLIP_SHRINK
    yy, xx = np.ogrid[:h, :w]
    inside = ((xx - cx) / a) ** 2 + ((yy - cy) / b) ** 2 <= 1.0
    food_mask &= inside

    food_mask = ndimage.binary_fill_holes(food_mask)

    labels, count = ndimage.label(food_mask)
    if count > 1:
        sizes = ndimage.sum(food_mask, labels, range(1, count + 1))
        keep = int(np.argmax(sizes)) + 1
        food_mask = labels == keep

    # Recentre the food onto the plate centre so it is never off-centre.
    if food_mask.sum() > 0:
        ys, xs = np.where(food_mask)
        fcx = (xs.min() + xs.max()) / 2.0
        fcy = (ys.min() + ys.max()) / 2.0
        dx = int(round(cx - fcx))
        dy = int(round(cy - fcy))
    else:
        dx = dy = 0

    food_rgba = np.dstack([rgb, food_mask.astype(np.uint8) * 255])
    if dx != 0 or dy != 0:
        matrix = np.float32([[1, 0, dx], [0, 1, dy]])
        food_rgba = cv2.warpAffine(
            food_rgba,
            matrix,
            (w, h),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0, 0),
        )

    # Scale the food up so it fills a target fraction of the plate's inner
    # carrying area (the dish should look abundant, not sparse).
    food_area = float(food_mask.sum())
    plate_area = float(np.pi * (width / 2.0) * (height / 2.0))
    scale = float(np.sqrt(FOOD_AREA_TARGET * plate_area / food_area)) if food_area > 0 else 1.0
    scale = float(np.clip(scale, 1.0, FOOD_SCALE_MAX))
    if scale > 1.001:
        if container_type == "bowl":
            # Foreshorten the dish to match the bowl's higher viewing angle:
            # squash Y and widen X by the reciprocal so the area (and therefore
            # the FOOD_AREA_TARGET fill ratio) is preserved.
            sx = scale / np.sqrt(BOWL_FORESHORTEN)
            sy = scale * np.sqrt(BOWL_FORESHORTEN)
            matrix = np.float32([[sx, 0.0, cx * (1.0 - sx)], [0.0, sy, cy * (1.0 - sy)]])
        else:
            matrix = cv2.getRotationMatrix2D((cx, cy), 0.0, scale)
        food_rgba = cv2.warpAffine(
            food_rgba,
            matrix,
            (w, h),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0, 0),
        )
        # Re-clip to the inner ellipse so upscaling never spills past the rim.
        food_rgba[:, :, 3] = np.where(inside, food_rgba[:, :, 3], 0).astype(np.uint8)

    alpha = cv2.GaussianBlur(
        food_rgba[:, :, 3], (0, 0), ALPHA_FEATHER_SIGMA
    )
    food_rgba[:, :, 3] = alpha
    return food_rgba


def center_on_canvas(rgba: np.ndarray, canvas_size: int = CENTER_CANVAS_SIZE) -> np.ndarray:
    alpha = rgba[:, :, 3]
    ys, xs = np.where(alpha > 8)
    if len(xs) == 0:
        return rgba
    crop = Image.fromarray(rgba).crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    canvas.alpha_composite(
        crop,
        ((canvas_size - crop.width) // 2, (canvas_size - crop.height) // 2),
    )
    return np.array(canvas)


def process_image(
    image_path: Path,
    output_dir: Path,
    overwrite: bool,
    container_type: str = "plate",
) -> str:
    stem = image_path.stem
    out_path = output_dir / f"{stem}_final.png"
    if out_path.exists() and not overwrite:
        return "skipped"

    rgb = np.array(Image.open(image_path).convert("RGB"))
    h, w = rgb.shape[:2]

    foreground_alpha = rembg_foreground(rgb)
    fg = (foreground_alpha > 16).astype(np.uint8)
    if fg.sum() == 0:
        return "empty_foreground"

    labels, count = ndimage.label(fg)
    sizes = ndimage.sum(fg, labels, range(1, count + 1))
    food_mask = labels == (int(np.argmax(sizes)) + 1)

    plate_box = detect_plate_box(rgb)
    method = "texture"
    if plate_box is None:
        plate_box = estimate_plate_from_food(food_mask)
        method = "food_fallback"
    plate_box = apply_template_aspect(plate_box, container_type)

    template = load_template(container_type)
    warped_plate = warp_template_to_box(template, plate_box, w, container_type)
    back_plate, front_plate = split_container_layers(
        warped_plate, plate_box, container_type
    )

    food_rgba = separate_food(rgb, foreground_alpha, plate_box, container_type)

    # Contact shadow under the food: tinted with the dish colour (not black),
    # hugging the food's bottom contour with no shadow on top.
    food_alpha = food_rgba[:, :, 3].astype(np.float32) / 255.0
    food_bin = (food_alpha > 0.5).astype(np.float32)

    # Dominant dish colour drives the shadow tint.  Use the opaque food core
    # (not the feathered edge) so the tint is a clean, saturated dish colour.
    food_rgb = food_rgba[:, :, :3].astype(np.float32)
    core = (food_rgba[:, :, 3] > 200).astype(np.float32)
    weight = float(core.sum())
    if weight > 0:
        food_color = (food_rgb * core[:, :, None]).sum(axis=(0, 1)) / weight
    else:
        food_color = np.array([120.0, 100.0, 90.0], dtype=np.float32)
    shadow_color = food_color * SHADOW_TINT_RATIO

    # Differential soft shadow: subtract the in-place soft silhouette from the
    # silhouette shifted down/right.  The result is positive only just below
    # the food's bottom contour, hugs the food, fades out smoothly, and is
    # naturally zero on top -- no hard clipping line and no white gap.
    food_soft = cv2.GaussianBlur(food_bin, (0, 0), SHADOW_SIGMA)
    shifted = np.roll(np.roll(food_bin, SHADOW_DY, axis=0), SHADOW_DX, axis=1)
    shifted_soft = cv2.GaussianBlur(shifted, (0, 0), SHADOW_SIGMA)
    shadow = np.clip(shifted_soft - food_soft, 0.0, None)
    shadow *= SHADOW_OPACITY

    # Blend the tinted shadow onto the back layer (the bowl interior / plate
    # surface).  The front layer is kept clean so the near rim stays in front.
    plate_rgb = back_plate[:, :, :3].astype(np.float32)
    shadow_a = np.clip(shadow, 0.0, 1.0)[:, :, None]
    plate_rgb = plate_rgb * (1.0 - shadow_a) + shadow_color[None, None, :] * shadow_a
    back_plate = np.dstack([plate_rgb, back_plate[:, :, 3]]).astype(np.uint8)

    result = back_plate.astype(np.float32)
    food = food_rgba.astype(np.float32)
    fa = food[:, :, 3:4] / 255.0
    ta = result[:, :, 3:4] / 255.0
    out_a = fa + ta * (1.0 - fa)
    out_rgb = (food[:, :, :3] * fa + result[:, :, :3] * ta * (1.0 - fa)) / np.maximum(out_a, 1e-6)
    result = np.concatenate([out_rgb, out_a * 255.0], axis=2)

    # Composite the bowl's front wall / near rim on top of the food so the
    # dish's lower edge is tucked behind it (correct perspective occlusion).
    if front_plate is not None:
        front = front_plate.astype(np.float32)
        fa = front[:, :, 3:4] / 255.0
        ta = result[:, :, 3:4] / 255.0
        out_a = fa + ta * (1.0 - fa)
        out_rgb = (front[:, :, :3] * fa + result[:, :, :3] * ta * (1.0 - fa)) / np.maximum(out_a, 1e-6)
        result = np.concatenate([out_rgb, out_a * 255.0], axis=2)

    final = result.astype(np.uint8)

    final = center_on_canvas(final)

    output_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(final).save(out_path)
    return f"ok:{method}"


def main() -> int:
    args = parse_args()
    ensure_model_cache()
    load_settings()

    input_dir = Path(args.input_dir)
    if not input_dir.is_absolute():
        input_dir = ROOT / input_dir
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = ROOT / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    target_ids = set()
    for value in args.dish_id:
        if str(value).strip():
            target_ids.add(str(value).strip())
    if args.dish_ids.strip():
        target_ids.update(p.strip() for p in args.dish_ids.split(",") if p.strip())

    images = list_input_images(input_dir)
    if target_ids:
        images = [p for p in images if parse_dish_id_from_filename(p.name) in target_ids]
    if not images:
        print(f"No images to process in {input_dir}")
        return 0

    success = 0
    for image_path in images:
        print(f"[PROC] {image_path.name}")
        try:
            status = process_image(
                image_path, output_dir, args.overwrite, args.container_type
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {image_path.name}: {exc}")
            continue
        print(f"[{status.upper()}] {image_path.name}")
        if status.startswith("ok"):
            success += 1

    print(f"Done: success={success}/{len(images)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
