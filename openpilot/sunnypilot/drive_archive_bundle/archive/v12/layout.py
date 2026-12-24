"""Shared grid positions, ordered left-to-right, top-to-bottom."""

DEFAULT_GRID = ["fcamera", "dcamera", "ecamera", "telemetry"]
COORDINATES = ["0_0", "1928_0", "0_1208", "1928_1208"]


def grid_order(settings):
    order = settings.get("grid_order", DEFAULT_GRID)
    if not isinstance(order, list) or len(order) != 4 or any(not isinstance(tile, str) for tile in order) or set(order) != set(DEFAULT_GRID):
        raise ValueError("Each camera and telemetry must occupy exactly one quadrant.")
    return list(order)


def grid_filter(settings, cameras):
    labels = {camera: f"[c{i}]" for i, camera in enumerate(cameras)}
    labels["telemetry"] = "[panel]"
    inputs = "".join(labels[tile] for tile in grid_order(settings))
    return inputs + "xstack=inputs=4:layout=" + "|".join(COORDINATES) + ":shortest=1[v]"
