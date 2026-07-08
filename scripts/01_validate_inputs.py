"""Validate dishes.xlsx, reference images, and container assets."""

from __future__ import annotations

import sys

from utils import (
    container_asset_path,
    load_config,
    load_dishes,
    resolve_dish_reference,
    resolve_path,
)


def main() -> int:
    config = load_config()
    errors: list[str] = []

    excel_path = resolve_path(config["paths"]["excel"])
    if not excel_path.exists():
        print(f"ERROR: missing Excel file: {excel_path}")
        return 1

    for asset_key in ("plate", "bowl"):
        asset_path = container_asset_path(config, asset_key)
        if not asset_path.exists():
            errors.append(f"missing container asset: {asset_path}")

    try:
        dishes = load_dishes(config)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1

    for _, row in dishes.iterrows():
        dish_id = row["dish_id"]
        _, error = resolve_dish_reference(config, row)
        if error:
            errors.append(f"dish {dish_id}: {error}")

    if errors:
        print("Validation failed:")
        for error in errors:
            print(f"  - {error}")
        return 1

    print(
        f"Validation OK: {len(dishes)} dishes, "
        f"{len(dishes['container_type'].unique())} container types, "
        f"assets and references are present."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
