"""Ward 合并树，可分批推进、可从已存进度恢复。

合并顺序与 scipy.cluster.hierarchy.ward（sklearn 层次聚类内部使用）的
NN-chain 完全一致，因此任何阈值的切分都与一次性 sklearn 计算相同。
状态只依赖：样本特征矩阵 + 已完成的合并记录 + 邻居链。
"""
import numpy as np
from scipy.spatial.distance import pdist, squareform


class Ward:
    def __init__(self, values, merges=(), chain=()):
        self.values = np.ascontiguousarray(np.asarray(values, dtype=np.float64))
        self.count = int(self.values.shape[0])
        self.distances = squareform(pdist(self.values))
        np.fill_diagonal(self.distances, np.inf)
        self.sizes = np.ones(self.count, dtype=np.int64)
        self.merges = []
        for left, right, distance in merges:
            left, right, distance = int(left), int(right), float(distance)
            self._merge(left, right, distance)
            self.merges.append((left, right, distance))
        self.chain = [int(node) for node in chain if self.sizes[int(node)] > 0]

    @property
    def complete(self):
        return len(self.merges) >= self.count - 1

    def _merge(self, left, right, distance):
        set_x, set_y = self.sizes[left], self.sizes[right]
        self.sizes[left] = 0
        self.sizes[right] = set_x + set_y
        others = np.flatnonzero(self.sizes > 0)
        others = others[others != right]
        if others.size == 0:
            return
        heavy = self.sizes[others].astype(np.float64)
        to_x = self.distances[others, left].copy()
        to_y = self.distances[others, right].copy()
        share = 1.0 / (set_x + set_y + heavy)
        updated = np.sqrt(
            (heavy + set_x) * share * to_x * to_x
            + (heavy + set_y) * share * to_y * to_y
            - heavy * share * distance * distance
        )
        self.distances[others, right] = updated
        self.distances[right, others] = updated

    def step(self):
        """执行 scipy nn_chain 的下一步合并，返回 (left, right, distance)。"""
        if not self.chain:
            first = np.flatnonzero(self.sizes > 0)
            if first.size < 2:
                raise RuntimeError("Merge tree is already complete")
            self.chain = [int(first[0])]
        while True:
            current = self.chain[-1]
            row = self.distances[current].copy()
            row[(self.sizes == 0) | (np.arange(self.count) == current)] = np.inf
            nearest = int(np.argmin(row))
            best = float(row[nearest])
            if len(self.chain) > 1:
                previous = self.chain[-2]
                held = float(self.distances[current, previous])
                if best < held:
                    target, distance = nearest, best
                else:
                    target, distance = previous, held
            else:
                target, distance = nearest, best
            if len(self.chain) > 1 and target == self.chain[-2]:
                break
            self.chain.append(target)
        del self.chain[-2:]
        left, right = current, target
        if left > right:
            left, right = right, left
        self._merge(left, right, distance)
        self.merges.append((left, right, distance))
        return left, right, distance

    def frontier(self):
        """剩余可合并簇对的最小 Ward 距离；树完成时为 inf。"""
        active = np.flatnonzero(self.sizes > 0)
        if active.size < 2:
            return float("inf")
        block = self.distances[np.ix_(active, active)]
        lowest = float(np.min(block))
        return lowest if np.isfinite(lowest) else float("inf")


def start_frontier(values):
    """未合并时的最小配对 Ward 距离，与引擎第一步取同一数值口径。"""
    points = np.ascontiguousarray(np.asarray(values, dtype=np.float64))
    if points.shape[0] < 2:
        return float("inf")
    return float(np.min(pdist(points)))


def cut(merges, count, threshold):
    """按阈值切树，返回按首个叶子序号排序的叶子索引分组。"""
    parent = list(range(count))

    def find(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for left, right, distance in merges:
        if distance < threshold:
            root_left, root_right = find(left), find(right)
            if root_left != root_right:
                parent[root_right] = root_left
    groups = {}
    for leaf in range(count):
        groups.setdefault(find(leaf), []).append(leaf)
    return sorted(groups.values(), key=lambda group: group[0])
