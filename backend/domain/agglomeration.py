from domain.continuity_features import vectors
from domain.ward_engine import Ward, cut


def survey_groups(readings, distance):
    """一次性算完全批的参考实现：建整棵树再按阈值切分。"""
    if len(readings) < 4 or len({row["shot"] for row in readings}) < 2:
        from core.errors import DomainError

        raise DomainError(409, "Compare at least four takes across two shots before grouping")
    engine = Ward(vectors(readings))
    while not engine.complete:
        engine.step()
    groups = cut(engine.merges, len(readings), distance)
    return [[readings[leaf] for leaf in group] for group in groups]


def summarize(groups):
    return [
        {"cluster": key, "takes": [row["id"] for row in group],
         "shots": sorted({row["shot"] for row in group}),
         "camera_axes": sorted({row["camera_axis"] for row in group}),
         "highlight_midpoint": round(sum(row["highlight"] for row in group) / len(group), 4)}
        for key, group in enumerate(groups, 1)
    ]
