"""Deterministic, domain-anchored layout with local edge attraction and collision spacing."""
from collections import defaultdict
from hashlib import blake2s
import math
import random


CENTERS = {
    "K1": (-.83, -.39, .13), "K2": (-.35, -.71, -.23),
    "K3": (.33, -.64, .22), "K4": (.88, -.34, -.05),
    "K5": (.92, .34, .22), "K6": (.37, .65, -.16),
    "K7": (-.34, .66, .21), "K8": (-.91, .30, -.20),
    "shared": (0., -.01, .01), "other": (1.15, .70, -.08),
}


def coordinates(data):
    positions = [None] * len(data.nodes)
    clusters = defaultdict(list)
    for i, group in enumerate(data.groups):
        clusters[group].append(i)
    largest = max(map(len, clusters.values()))
    for group, ids in clusters.items():
        cx, cy, cz = CENTERS[group]
        radius = .19 + .30 * math.sqrt(len(ids) / largest)
        randomizer = random.Random("AutoMIL-" + group)
        points = []
        lookup = {i: j for j, i in enumerate(ids)}
        links = [(j, lookup[k]) for j, i in enumerate(ids) for k in sorted(data.neighbors[i])
                 if k in lookup and j < lookup[k]]
        for j in range(len(ids)):
            angle = j * 2.399963 + randomizer.uniform(-.12, .12)
            dist = radius * math.sqrt((j + .5) / len(ids))
            points.append([dist * math.cos(angle), dist * math.sin(angle)])
        spacing = radius * 1.70 / math.sqrt(len(ids))
        for _ in range(32):
            shifts = [[0., 0.] for _ in ids]
            cells = defaultdict(list)
            for j, (x, y) in enumerate(points):
                cells[math.floor(x/spacing), math.floor(y/spacing)].append(j)
            for j, (x, y) in enumerate(points):
                gx, gy = math.floor(x/spacing), math.floor(y/spacing)
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for k in cells.get((gx+dx, gy+dy), ()):
                            if k <= j:
                                continue
                            hx, hy = x-points[k][0], y-points[k][1]
                            distance = math.hypot(hx, hy)
                            if 0 < distance < spacing:
                                strength = .38 * (spacing - distance) / distance
                                shifts[j][0] += hx * strength
                                shifts[j][1] += hy * strength
                                shifts[k][0] -= hx * strength
                                shifts[k][1] -= hy * strength
            for j, k in links:
                x = .055 * (points[k][0]-points[j][0])
                y = .055 * (points[k][1]-points[j][1])
                shifts[j][0] += x
                shifts[j][1] += y
                shifts[k][0] -= x
                shifts[k][1] -= y
            for pt, (x, y) in zip(points, shifts):
                pt[0] += max(-spacing*.48, min(spacing*.48, x))
                pt[1] += max(-spacing*.48, min(spacing*.48, y))
        for i, (x,y) in zip(ids, points):
            seed = blake2s(data.nodes[i]["key"].encode(), digest_size=4).digest()
            depth = int.from_bytes(seed, "big") / 2**32 * 2 - 1
            positions[i] = (cx + x*1.12, cy + y, cz + depth*radius*.72)
    return positions
