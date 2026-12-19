import { describe, expect, it } from "vitest";
import type { GsTileManifest, GsTileNode } from "./contracts";
import { lodProxySupportError, selectGsTileLod } from "./lod-selection";

const tile = (recordCount: number) => ({
  pack: "unused",
  byteOffset: 32,
  byteLength: recordCount * 96,
  recordCount,
  sha256: "a".repeat(64),
  quantization: {} as NonNullable<GsTileNode["tile"]>["quantization"],
});

const manifest = (): GsTileManifest => ({
  schema: "droneai-gstile",
  version: 1,
  profile: "dronegs-sh3-opacity-sh3-q96-adaptive-lod-v4",
  bundleId: `sha256:${"a".repeat(64)}`,
  source: {
    sha256: "b".repeat(64),
    gaussianCount: 16_000,
    colorShDegree: 3,
    opacityShDegree: 3,
    recordBytes: 296,
  },
  coordinateFrame: { kind: "local", origin: [0, 0, 0], crs: null },
  root: "r",
  nodes: [
    {
      id: "r",
      bounds: { min: [-1, -1, -1], max: [1, 1, 1] },
      gaussianCount: 16_000,
      geometricError: 0.5,
      children: ["r0", "r1"],
      lodTile: tile(1_000),
    },
    {
      id: "r0",
      bounds: { min: [-1, -1, -1], max: [0, 1, 1] },
      gaussianCount: 8_000,
      geometricError: 0,
      tile: tile(8_000),
    },
    {
      id: "r1",
      bounds: { min: [0, -1, -1], max: [1, 1, 1] },
      gaussianCount: 8_000,
      geometricError: 0,
      tile: tile(8_000),
    },
  ],
  packs: [],
  statistics: {
    leafCount: 2,
    packBytes: 0,
    bytesPerGaussian: 0,
    lod: "deterministic-adaptive-cost-moment-opacity-refit-v4",
  },
});

const options = {
  cameraPosition: [0, 0, 10] as [number, number, number],
  cameraDirection: [0, 0, -1] as [number, number, number],
  cameraUp: [0, 1, 0] as [number, number, number],
  verticalFovRadians: Math.PI / 3,
  viewportWidth: 1_920,
  viewportHeight: 1_080,
  maximumResidentGaussians: 20_000,
  maximumProjectedErrorPixels: 100,
};

describe("GSTile LOD selection", () => {
  it("culls elongated offscreen boxes without discarding visible Gaussian support", () => {
    const value = manifest();
    value.nodes[0].bounds = { min: [-1, -1, -10], max: [10, 1, 1] };
    value.nodes[2].bounds = { min: [8, -1, -10], max: [9, 1, 1] };
    const camera = {
      ...options,
      cameraPosition: [0, 0, 2] as [number, number, number],
      viewportWidth: 1080,
      maximumProjectedErrorPixels: 1,
    };
    expect(selectGsTileLod(value, camera).selectedNodeIds).toEqual(["r0"]);
    value.nodes[2].renderBounds = { min: [0, -1, -10], max: [9, 1, 1] };
    expect(new Set(selectGsTileLod(value, camera).selectedNodeIds))
      .toEqual(new Set(["r0", "r1"]));
  });

  it("selects affordable exact leaves even when intermediate proxies exceed budget", () => {
    const value = manifest();
    const wide = { min: [-1, -1, -1], max: [100, 1, 1] } as GsTileNode["bounds"];
    value.nodes[0].bounds = wide;
    value.nodes[0].geometricError = 2;
    const left = value.nodes[1];
    left.tile = undefined;
    left.lodTile = tile(8_000);
    left.children = ["r00", "r01"];
    left.geometricError = 1;
    left.bounds = wide;
    value.nodes[2].tile = tile(1_000);
    value.nodes.push(
      { id: "r00", bounds: { min: [-1, -1, -1], max: [0, 1, 1] },
        gaussianCount: 1_000, geometricError: 0, tile: tile(1_000) },
      { id: "r01", bounds: { min: [99, -1, -1], max: [100, 1, 1] },
        gaussianCount: 7_000, geometricError: 0, tile: tile(7_000) },
    );
    const selected = selectGsTileLod(value, {
      ...options, maximumResidentGaussians: 3_000,
      maximumProjectedErrorPixels: 1,
    });
    expect(new Set(selected.selectedNodeIds)).toEqual(new Set(["r00", "r1"]));
    expect(selected.residentGaussians).toBe(2_000);
    expect(selected.budgetLimited).toBe(false);
  });

  it("spends spare resident budget below the nominal SSE", () => {
    const selection = selectGsTileLod(manifest(), options);
    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
    expect(selection.residentGaussians).toBe(16_000);
    expect(selection.effectiveMaximumErrorPixels).toBe(0);
    expect(selection.selectedExactNodes).toBe(2);
    expect(selection.selectedProxyNodes).toBe(0);
    expect(selection.maximumSelectedProxyScreenRadiusPixels).toBe(0);
    expect(selection.budgetLimited).toBe(false);
  });

  it("keeps the globally coherent parent when finer content does not fit", () => {
    const selection = selectGsTileLod(manifest(), {
      ...options,
      maximumResidentGaussians: 1_000,
    });

    expect(selection.selectedNodeIds).toEqual(["r"]);
    expect(selection.residentGaussians).toBe(1_000);
    expect(selection.effectiveMaximumErrorPixels).toBeGreaterThan(0);
    expect(selection.selectedExactNodes).toBe(0);
    expect(selection.selectedProxyNodes).toBe(1);
    expect(selection.maximumSelectedProxyScreenRadiusPixels).toBeGreaterThan(0);
    // The requested 100 px cut already fit. Spending additional quality
    // headroom is optional and must not be reported as a hard GPU limit.
    expect(selection.budgetLimited).toBe(false);
  });

  it("atomically replaces a parent with all children when close enough", () => {
    const selection = selectGsTileLod(manifest(), {
      ...options,
      cameraPosition: [0, 0, 2],
      maximumProjectedErrorPixels: 10,
    });
    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
    expect(selection.residentGaussians).toBe(16_000);
  });

  it("keeps the complete parent representation when children exceed budget", () => {
    const selection = selectGsTileLod(manifest(), {
      ...options,
      cameraPosition: [0, 0, 2],
      maximumProjectedErrorPixels: 10,
      maximumResidentGaussians: 10_000,
    });
    expect(selection.selectedNodeIds).toEqual(["r"]);
    expect(selection.residentGaussians).toBe(1_000);
    expect(selection.budgetLimited).toBe(true);
    expect(selection.unresolvedMaximumErrorPixels).toBeGreaterThan(10);
  });

  it("uses the nearest conservative depth for elongated off-axis bounds", () => {
    const value = manifest();
    value.nodes[0].bounds = { min: [-10, -1, -1], max: [10, 1, 1] };
    value.nodes[1].bounds = { min: [-10, -1, -1], max: [0, 1, 1] };
    value.nodes[2].bounds = { min: [0, -1, -1], max: [10, 1, 1] };

    const selection = selectGsTileLod(value, {
      ...options,
      maximumProjectedErrorPixels: 50,
    });

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
  });

  it("uses anisotropic render support for Cesium-style closest-volume SSE", () => {
    const value = manifest();
    value.nodes[0].renderBounds = { min: [-1, -1, -5], max: [1, 1, 15] };

    const selection = selectGsTileLod(value, options);

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
    expect(selection.maximumSelectedErrorPixels).toBe(0);
    expect(selection.budgetLimited).toBe(false);
  });

  it("refines a wide moment proxy even when its centers have negligible error", () => {
    const value = manifest();
    const root = value.nodes[0];
    root.geometricError = 0.001;
    root.lodTile!.quantization = {
      logScale: {
        min: [Math.log(0.01), Math.log(0.01), Math.log(0.01)],
        max: [Math.log(0.5), Math.log(0.25), Math.log(0.1)],
      },
    } as NonNullable<GsTileNode["lodTile"]>["quantization"];

    expect(lodProxySupportError(root)).toBeCloseTo(0.5, 8);
    const selection = selectGsTileLod(value, {
      ...options,
      maximumProjectedErrorPixels: 10,
    });

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
  });

  it("refines a screen-filling proxy even when all stored world errors are tiny", () => {
    const value = manifest();
    const root = value.nodes[0];
    root.geometricError = 1e-6;
    root.lodTile!.quantization = {
      logScale: {
        min: [Math.log(1e-6), Math.log(1e-6), Math.log(1e-6)],
        max: [Math.log(1e-6), Math.log(1e-6), Math.log(1e-6)],
      },
    } as NonNullable<GsTileNode["lodTile"]>["quantization"];

    const selection = selectGsTileLod(value, {
      ...options,
      maximumProjectedErrorPixels: 2,
    });

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
  });

  it("bounds projected error when the camera is inside an empty node AABB", () => {
    const value = manifest();
    value.nodes[0].bounds = { min: [-10, -10, -10], max: [10, 10, 10] };

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [0, 0, 0],
      maximumResidentGaussians: 1_000,
    });

    const focalPixels =
      options.viewportHeight /
      (2 * Math.tan(options.verticalFovRadians / 2));
    expect(selection.selectedNodeIds).toEqual(["r"]);
    expect(selection.budgetLimited).toBe(true);
    expect(selection.unresolvedMaximumErrorPixels).toBeLessThanOrEqual(
      focalPixels,
    );
  });

  it("raises a global SSE instead of arbitrarily refining one equal branch", () => {
    const value = manifest();
    const [root, left, right] = value.nodes;
    root.geometricError = 1;
    left.tile = undefined;
    left.lodTile = tile(1_000);
    left.geometricError = 0.5;
    left.children = ["r00", "r01"];
    right.tile = undefined;
    right.lodTile = tile(1_000);
    right.geometricError = 0.5;
    right.children = ["r10", "r11"];
    value.nodes = [
      root,
      left,
      {
        id: "r00",
        bounds: { min: [-1, -1, -1], max: [-0.5, 1, 1] },
        gaussianCount: 4_000,
        geometricError: 0,
        tile: tile(4_000),
      },
      {
        id: "r01",
        bounds: { min: [-0.5, -1, -1], max: [0, 1, 1] },
        gaussianCount: 4_000,
        geometricError: 0,
        tile: tile(4_000),
      },
      right,
      {
        id: "r10",
        bounds: { min: [0, -1, -1], max: [0.5, 1, 1] },
        gaussianCount: 4_000,
        geometricError: 0,
        tile: tile(4_000),
      },
      {
        id: "r11",
        bounds: { min: [0.5, -1, -1], max: [1, 1, 1] },
        gaussianCount: 4_000,
        geometricError: 0,
        tile: tile(4_000),
      },
    ];

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [0, 0, 2],
      maximumProjectedErrorPixels: 10,
      maximumResidentGaussians: 9_000,
    });

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
    expect(selection.residentGaussians).toBe(2_000);
    expect(selection.budgetLimited).toBe(true);
  });

  it("does not refine cheaper neighbours while a higher-error branch is blocked", () => {
    const value = manifest();
    const [root, left, right] = value.nodes;
    root.lodTile = tile(500);
    root.geometricError = 1.2;
    left.tile = undefined;
    left.lodTile = tile(1_000);
    left.geometricError = 0.6;
    left.children = ["r00", "r01"];
    right.tile = undefined;
    right.lodTile = tile(1_000);
    right.geometricError = 0.5;
    right.children = ["r10", "r11"];
    value.nodes = [
      root,
      left,
      {
        id: "r00",
        bounds: { min: [-1, -1, -1], max: [-0.5, 1, 1] },
        gaussianCount: 4_000,
        geometricError: 0,
        tile: tile(4_000),
      },
      {
        id: "r01",
        bounds: { min: [-0.5, -1, -1], max: [0, 1, 1] },
        gaussianCount: 4_000,
        geometricError: 0,
        tile: tile(4_000),
      },
      right,
      {
        id: "r10",
        bounds: { min: [0, -1, -1], max: [0.5, 1, 1] },
        gaussianCount: 1_000,
        geometricError: 0,
        tile: tile(1_000),
      },
      {
        id: "r11",
        bounds: { min: [0.5, -1, -1], max: [1, 1, 1] },
        gaussianCount: 1_000,
        geometricError: 0,
        tile: tile(1_000),
      },
    ];

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [0, 0, 2],
      maximumProjectedErrorPixels: 10,
      maximumResidentGaussians: 4_000,
    });

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
    expect(selection.residentGaussians).toBe(2_000);
    expect(selection.budgetLimited).toBe(true);
  });

  it("culls a REPLACE parent when only its loose union sphere is visible", () => {
    const value = manifest();
    value.nodes[0].renderBounds = { min: [-31, -1, -1], max: [31, 1, 1] };
    value.nodes[1].renderBounds = { min: [-31, -1, -1], max: [-29, 1, 1] };
    value.nodes[2].renderBounds = { min: [29, -1, -1], max: [31, 1, 1] };

    const selection = selectGsTileLod(value, {
      ...options,
      verticalFovRadians: Math.PI / 6,
      viewportWidth: 1_000,
      viewportHeight: 1_000,
      maximumProjectedErrorPixels: 1_000,
    });

    expect(selection.selectedNodeIds).toEqual([]);
    expect(selection.residentGaussians).toBe(0);
  });

  it("spends the budget on visible descendants instead of an off-screen sibling", () => {
    const value = manifest();
    value.nodes[2].bounds = { min: [20, -1, -1], max: [21, 1, 1] };

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [-0.5, 0, 2],
      verticalFovRadians: Math.PI / 6,
      viewportWidth: 1_000,
      viewportHeight: 1_000,
      maximumProjectedErrorPixels: 10,
      maximumResidentGaussians: 8_000,
    });

    expect(selection.selectedNodeIds).toEqual(["r0"]);
    expect(selection.residentGaussians).toBe(8_000);
  });

  it("retains one coarse branch outside the frustum for instant zoom-out coverage", () => {
    const value = manifest();
    value.nodes[2].bounds = { min: [20, -1, -1], max: [21, 1, 1] };

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [-0.5, 0, 2],
      verticalFovRadians: Math.PI / 6,
      viewportWidth: 1_000,
      viewportHeight: 1_000,
      maximumProjectedErrorPixels: 10,
      retainOffscreenCoverage: true,
    });

    expect(selection.selectedNodeIds).toEqual(["r0", "r1"]);
    expect(selection.residentGaussians).toBe(16_000);
  });

  it("retains the root proxy when the complete hierarchy is outside the view", () => {
    const selection = selectGsTileLod(manifest(), {
      ...options,
      cameraDirection: [0, 0, 1],
      retainOffscreenCoverage: true,
    });

    expect(selection.selectedNodeIds).toEqual(["r"]);
    expect(selection.residentGaussians).toBe(1_000);
  });

  it("keeps a tile visible when anisotropic splat support crosses the frustum", () => {
    const value = manifest();
    value.nodes[0].renderBounds = { min: [-1, -1, -1], max: [22, 1, 1] };
    value.nodes[1].bounds = { min: [20, -1, -1], max: [21, 1, 1] };
    value.nodes[1].renderBounds = { min: [-0.5, -1, -1], max: [22, 1, 1] };
    value.nodes[2].bounds = { min: [30, -1, -1], max: [31, 1, 1] };
    value.nodes[2].renderBounds = { min: [29, -1, -1], max: [32, 1, 1] };

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [0, 0, 2],
      verticalFovRadians: Math.PI / 6,
      viewportWidth: 1_000,
      viewportHeight: 1_000,
      maximumProjectedErrorPixels: 10,
      maximumResidentGaussians: 8_000,
    });

    expect(selection.selectedNodeIds).toEqual(["r0"]);
  });

  it("returns an empty view cut when the hierarchy is entirely behind the camera", () => {
    const selection = selectGsTileLod(manifest(), {
      ...options,
      cameraDirection: [0, 0, 1],
    });

    expect(selection.selectedNodeIds).toEqual([]);
    expect(selection.residentGaussians).toBe(0);
  });

  it("keeps a 100M source out-of-core under the resident budget", () => {
    const value = manifest();
    value.source.gaussianCount = 100_000_000;
    value.nodes[0].gaussianCount = 100_000_000;
    value.nodes[0].lodTile = tile(1_000_000);
    value.nodes[1].gaussianCount = 50_000_000;
    value.nodes[1].tile = tile(50_000_000);
    value.nodes[2].gaussianCount = 50_000_000;
    value.nodes[2].tile = tile(50_000_000);

    const selection = selectGsTileLod(value, {
      ...options,
      cameraPosition: [0, 0, 2],
      maximumProjectedErrorPixels: 2,
      maximumResidentGaussians: 7_500_000,
    });

    expect(selection.selectedNodeIds).toEqual(["r"]);
    expect(selection.residentGaussians).toBe(1_000_000);
    expect(selection.residentGaussians).toBeLessThanOrEqual(7_500_000);
    expect(selection.budgetLimited).toBe(true);
  });

  it("finds the strictest feasible intermediate cut when culling makes cost non-monotone", () => {
    const unionBounds = { min: [-1, -1, -1], max: [51, 1, 1] } as GsTileNode["bounds"];
    const visibleBounds = { min: [-1, -1, -1], max: [1, 1, 1] } as GsTileNode["bounds"];
    const offscreenBounds = { min: [50, -1, -1], max: [51, 1, 1] } as GsTileNode["bounds"];
    const value = manifest();
    value.source.gaussianCount = 291;
    value.nodes = [
      { id: "r", bounds: unionBounds, gaussianCount: 291, geometricError: 4.0, children: ["a", "b"], lodTile: tile(20) },
      { id: "a", bounds: unionBounds, gaussianCount: 101, geometricError: 2.0, children: ["a0", "a1"], lodTile: tile(81) },
      { id: "b", bounds: unionBounds, gaussianCount: 190, geometricError: 3.0, children: ["b0", "b1"], lodTile: tile(40) },
      { id: "a0", bounds: visibleBounds, gaussianCount: 1, geometricError: 0, tile: tile(1) },
      { id: "a1", bounds: offscreenBounds, gaussianCount: 100, geometricError: 0, tile: tile(100) },
      { id: "b0", bounds: visibleBounds, gaussianCount: 90, geometricError: 1.0, children: ["b00", "b01"], lodTile: tile(20) },
      { id: "b1", bounds: offscreenBounds, gaussianCount: 100, geometricError: 0, tile: tile(100) },
      { id: "b00", bounds: visibleBounds, gaussianCount: 45, geometricError: 0, tile: tile(45) },
      { id: "b01", bounds: visibleBounds, gaussianCount: 45, geometricError: 0, tile: tile(45) },
    ];

    const selection = selectGsTileLod(value, {
      ...options,
      maximumResidentGaussians: 60,
      maximumProjectedErrorPixels: 50,
      retainOffscreenCoverage: false,
    });

    expect(new Set(selection.selectedNodeIds)).toEqual(new Set(["a0", "b0"]));
    expect(selection.residentGaussians).toBe(21);
    expect(selection.budgetLimited).toBe(true);
    expect(selection.effectiveMaximumErrorPixels).toBeGreaterThan(50);
    expect(selection.effectiveMaximumErrorPixels).toBeLessThan(150);
  });

  it("matches an exhaustive oracle across seeded non-monotone trees and retention modes", () => {
    let seed = 0x5f3759df;
    const next = () => {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed / 0x1_0000_0000;
    };
    const visibleBounds = { min: [-1, -1, -1], max: [1, 1, 1] } as GsTileNode["bounds"];
    const offscreenBounds = { min: [50, -1, -1], max: [51, 1, 1] } as GsTileNode["bounds"];
    const unionBounds = { min: [-1, -1, -1], max: [51, 1, 1] } as GsTileNode["bounds"];

    const bruteForceCost = (
      nodesById: Map<string, GsTileNode>,
      rootId: string,
      threshold: number,
      retainOffscreenCoverage: boolean,
      errorOf: (node: GsTileNode) => number,
      visibleOf: (node: GsTileNode) => boolean,
    ) => {
      let cost = 0;
      const visit = (id: string) => {
        const node = nodesById.get(id)!;
        if (!visibleOf(node)) {
          if (retainOffscreenCoverage) cost += node.tile?.recordCount ?? node.lodTile?.recordCount ?? 0;
          return;
        }
        const children = node.children
          ? (retainOffscreenCoverage
              ? node.children
              : node.children.filter((cid) => visibleOf(nodesById.get(cid)!)))
          : [];
        if (node.children && children.length === 0) return;
        if (children.length > 0 && errorOf(node) > threshold) {
          for (const cid of children) visit(cid);
          return;
        }
        cost += node.tile?.recordCount ?? node.lodTile?.recordCount ?? 0;
      };
      visit(rootId);
      return cost;
    };

    for (let trial = 0; trial < 30; trial += 1) {
      const nodes: GsTileNode[] = [];
      let totalLeaves = 0;
      const makeNode = (id: string, depth: number): GsTileNode => {
        if (depth >= 3 || (depth >= 1 && next() < 0.35)) {
          const isVisible = depth === 0 || next() < 0.55;
          const count = 1 + Math.floor(next() * 40);
          totalLeaves += count;
          const leaf: GsTileNode = {
            id,
            bounds: isVisible ? visibleBounds : offscreenBounds,
            gaussianCount: count,
            geometricError: 0,
            tile: tile(count),
          };
          nodes.push(leaf);
          return leaf;
        }
        const left = makeNode(`${id}0`, depth + 1);
        const right = makeNode(`${id}1`, depth + 1);
        const hasOffscreen =
          left.bounds.min[0] > 10 || right.bounds.min[0] > 10;
        const hasVisible =
          left.bounds.min[0] < 10 || right.bounds.min[0] < 10;
        const node: GsTileNode = {
          id,
          bounds:
            depth === 0 || (hasVisible && hasOffscreen)
              ? unionBounds
              : hasVisible
                ? visibleBounds
                : offscreenBounds,
          gaussianCount: left.gaussianCount + right.gaussianCount,
          geometricError: Math.round(next() * 50) / 10,
          children: [left.id, right.id],
          lodTile: tile(depth === 0 ? 5 : 1 + Math.floor(next() * 50)),
        };
        nodes.push(node);
        return node;
      };
      const rootNode = makeNode("r", 0);
      const value = manifest();
      value.source.gaussianCount = totalLeaves;
      value.nodes = nodes;
      value.root = rootNode.id;
      const byId = new Map(nodes.map((node) => [node.id, node]));
      const previousNodeIds = nodes.filter(() => next() < 0.25).map((node) => node.id);

      for (const retainOffscreenCoverage of [false, true]) {
        const probe = selectGsTileLod(value, {
          ...options,
          previousNodeIds,
          retainOffscreenCoverage,
          maximumResidentGaussians: 100_000,
          maximumProjectedErrorPixels: 100,
        });
        expect(probe.effectiveMaximumErrorPixels).toBe(0);

        const parents = new Map<string, string>();
        for (const node of nodes) {
          for (const childId of node.children ?? []) parents.set(childId, node.id);
        }
        const refined = new Set<string>();
        for (const id of previousNodeIds) {
          for (let p = parents.get(id); p !== undefined; p = parents.get(p)) refined.add(p);
        }
        const focal = options.viewportHeight / (2 * Math.tan(options.verticalFovRadians / 2));
        const visibleOf = (node: GsTileNode) => node.bounds.min[0] < 10;
        const errorOf = (node: GsTileNode) => {
          if (!visibleOf(node) || !node.children) return 0;
          const geometricError = node.geometricError ?? 0;
          const dist = Math.max(10 - node.bounds.max[2], geometricError, 1e-6);
          const geo = (geometricError * focal) / dist;
          const half = [
            (node.bounds.max[0] - node.bounds.min[0]) / 2,
            (node.bounds.max[1] - node.bounds.min[1]) / 2,
            (node.bounds.max[2] - node.bounds.min[2]) / 2,
          ];
          const radius = Math.hypot(half[0], half[1], half[2]);
          const centerZ = (node.bounds.min[2] + node.bounds.max[2]) / 2;
          const depth = 10 - centerZ;
          const screenRadius = (radius * focal) / Math.max(depth - radius, 1e-6);
          const foot = Math.min(screenRadius, focal) / 64;
          return Math.max(geo, foot) / (refined.has(node.id) ? 0.8 : 1);
        };
        const thresholds = [...new Set([
          0,
          ...nodes.filter((n) => n.children && visibleOf(n)).map(errorOf).filter((e) => e > 0),
        ])].sort((a, b) => a - b);

        for (const budget of [5, 15, 35, 60, 120]) {
          const requested = 120;
          const expected = thresholds.find(
            (t) => bruteForceCost(byId, rootNode.id, t, retainOffscreenCoverage, errorOf, visibleOf) <= budget,
          )!;
          const selection = selectGsTileLod(value, {
            ...options,
            previousNodeIds,
            retainOffscreenCoverage,
            maximumResidentGaussians: budget,
            maximumProjectedErrorPixels: requested,
          });
          expect(selection.effectiveMaximumErrorPixels).toBeCloseTo(expected, 10);
          expect(selection.residentGaussians).toBeLessThanOrEqual(budget);
          expect(selection.residentGaussians).toBe(
            bruteForceCost(byId, rootNode.id, expected, retainOffscreenCoverage, errorOf, visibleOf),
          );
          expect(selection.budgetLimited).toBe(expected > requested);
        }
      }
    }
  });
});
