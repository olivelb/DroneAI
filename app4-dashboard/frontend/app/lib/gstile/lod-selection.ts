import type { GsTileManifest, GsTileNode, Vec3 } from "./contracts";

export type GsTileLodSelectionOptions = {
  cameraPosition: Vec3;
  cameraDirection: Vec3;
  cameraUp: Vec3;
  verticalFovRadians: number;
  viewportWidth: number;
  viewportHeight: number;
  maximumResidentGaussians: number;
  maximumProjectedErrorPixels: number;
  includeSiblingLeaves?: boolean;
  retainOffscreenCoverage?: boolean;
  previousNodeIds?: readonly string[];
};

export type GsTileLodSelection = {
  selectedNodeIds: string[];
  residentGaussians: number;
  maximumSelectedErrorPixels: number;
  effectiveMaximumErrorPixels: number;
  selectedExactNodes: number;
  selectedProxyNodes: number;
  selectedFullDepthNodes: number;
  selectedShallowLeafNodes: number;
  selectedInternalNodes: number;
  selectedLeafDepthCounts: number[];
  maximumSelectedProxyScreenRadiusPixels: number;
  budgetLimited: boolean;
  unresolvedMaximumErrorPixels: number;
};

type ProjectionContext = {
  cameraPosition: Vec3;
  forward: Vec3;
  right: Vec3;
  up: Vec3;
  tangentX: number;
  tangentY: number;
  focalPixels: number;
};

// A proxy that covers a large screen region must not survive solely because
// its center/covariance error estimate is optimistic. Express its projected
// footprint as an additional Cesium-style SSE term: at the nominal 2 px
// threshold a proxy may cover at most about 128 px in radius.
const PROXY_SCREEN_RADIUS_ERROR_DIVISOR = 64;

const representationCount = (node: GsTileNode) =>
  node.tile?.recordCount ?? node.lodTile?.recordCount ?? 0;

const traversalBounds = (node: GsTileNode) => node.renderBounds ?? node.bounds;

/**
 * A moment-matched proxy can keep almost identical centers while acquiring a
 * much wider covariance. Center displacement alone would then report nearly
 * zero geometric error and leave that visibly blurred proxy resident even at
 * close range. Treat its largest one-sigma radius as an additional geometric
 * error so the ordinary SSE traversal eventually replaces it with descendants.
 */
export const lodProxySupportError = (node: GsTileNode) => {
  const maximumLogScale = node.lodTile?.quantization?.logScale?.max;
  if (!Array.isArray(maximumLogScale) || maximumLogScale.length !== 3) return 0;
  const finite = maximumLogScale.filter((value) => Number.isFinite(value));
  if (finite.length !== 3) return 0;
  return Math.exp(Math.min(Math.max(...finite), 30));
};

const distanceToBounds = (
  position: Vec3,
  bounds: GsTileNode["bounds"],
) => {
  let squared = 0;
  for (let axis = 0; axis < 3; axis += 1) {
    const distance = Math.max(
      bounds.min[axis] - position[axis],
      0,
      position[axis] - bounds.max[axis],
    );
    squared += distance * distance;
  }
  return Math.max(Math.sqrt(squared), 1e-6);
};

const dot = (left: Vec3, right: Vec3) =>
  left[0] * right[0] + left[1] * right[1] + left[2] * right[2];

const cross = (left: Vec3, right: Vec3): Vec3 => [
  left[1] * right[2] - left[2] * right[1],
  left[2] * right[0] - left[0] * right[2],
  left[0] * right[1] - left[1] * right[0],
];

const normalize = (value: Vec3): Vec3 => {
  const length = Math.hypot(value[0], value[1], value[2]);
  if (!Number.isFinite(length) || length <= 1e-9) {
    throw new Error("Invalid GSTile camera basis");
  }
  return [value[0] / length, value[1] / length, value[2] / length];
};

const projectionContext = (
  options: GsTileLodSelectionOptions,
): ProjectionContext => {
  const forward = normalize(options.cameraDirection);
  const right = normalize(cross(forward, normalize(options.cameraUp)));
  const up = normalize(cross(right, forward));
  const tangentY = Math.tan(options.verticalFovRadians / 2);
  return {
    cameraPosition: options.cameraPosition,
    forward,
    right,
    up,
    tangentX: tangentY * (options.viewportWidth / options.viewportHeight),
    tangentY,
    focalPixels: options.viewportHeight / (2 * tangentY),
  };
};

const projectNode = (node: GsTileNode, context: ProjectionContext) => {
  const cullingBounds = traversalBounds(node);
  const center: Vec3 = [
    (cullingBounds.min[0] + cullingBounds.max[0]) / 2,
    (cullingBounds.min[1] + cullingBounds.max[1]) / 2,
    (cullingBounds.min[2] + cullingBounds.max[2]) / 2,
  ];
  const halfExtent: Vec3 = [
    (cullingBounds.max[0] - cullingBounds.min[0]) / 2,
    (cullingBounds.max[1] - cullingBounds.min[1]) / 2,
    (cullingBounds.max[2] - cullingBounds.min[2]) / 2,
  ];
  const radius = Math.hypot(halfExtent[0], halfExtent[1], halfExtent[2]);
  const relative: Vec3 = [
    center[0] - context.cameraPosition[0],
    center[1] - context.cameraPosition[1],
    center[2] - context.cameraPosition[2],
  ];
  const depth = dot(relative, context.forward);
  // Preserve anisotropic Gaussian support without the false positives of a
  // circumscribed sphere (especially long tiles just outside a close-up).
  const planes: Vec3[] = [context.forward];
  for (const [axis, tangent] of [
    [context.right, context.tangentX],
    [context.up, context.tangentY],
  ] as const) {
    for (const sign of [-1, 1]) {
      planes.push([
        context.forward[0] * tangent + axis[0] * sign,
        context.forward[1] * tangent + axis[1] * sign,
        context.forward[2] * tangent + axis[2] * sign,
      ]);
    }
  }
  const visible = planes.every((plane) =>
    dot(relative, plane) +
      halfExtent[0] * Math.abs(plane[0]) +
      halfExtent[1] * Math.abs(plane[1]) +
      halfExtent[2] * Math.abs(plane[2]) >= 0,
  );
  const screenRadiusPixels = visible
    ? (radius * context.focalPixels) / Math.max(depth - radius, 1e-6)
    : 0;
  const geometricError = Math.max(
    node.geometricError ?? 0,
    lodProxySupportError(node),
  );
  const geometricErrorPixels =
    visible && geometricError > 0 && node.children
      ? (geometricError * context.focalPixels) /
        Math.max(
          distanceToBounds(context.cameraPosition, cullingBounds),
          geometricError,
        )
      : 0;
  const proxyFootprintErrorPixels =
    visible && node.lodTile && node.children
      ? Math.min(screenRadiusPixels, context.focalPixels) /
        PROXY_SCREEN_RADIUS_ERROR_DIVISOR
      : 0;
  return {
    visible,
    screenRadiusPixels,
    errorPixels: Math.max(
      geometricErrorPixels,
      proxyFootprintErrorPixels,
    ),
  };
};

type LodCut = {
  nodes: GsTileNode[];
  residentGaussians: number;
  maximumSelectedErrorPixels: number;
  selectedExactNodes: number;
  selectedProxyNodes: number;
  maximumSelectedProxyScreenRadiusPixels: number;
};

export const selectGsTileLod = (
  manifest: GsTileManifest,
  options: GsTileLodSelectionOptions,
): GsTileLodSelection => {
  if (
    !Number.isFinite(options.verticalFovRadians) ||
    options.verticalFovRadians <= 0 ||
    options.verticalFovRadians >= Math.PI ||
    options.cameraPosition.some((value) => !Number.isFinite(value)) ||
    options.cameraDirection.some((value) => !Number.isFinite(value)) ||
    options.cameraUp.some((value) => !Number.isFinite(value)) ||
    !Number.isFinite(options.viewportWidth) ||
    options.viewportWidth <= 0 ||
    !Number.isFinite(options.viewportHeight) ||
    options.viewportHeight <= 0 ||
    !Number.isSafeInteger(options.maximumResidentGaussians) ||
    options.maximumResidentGaussians < 1 ||
    !Number.isFinite(options.maximumProjectedErrorPixels) ||
    options.maximumProjectedErrorPixels <= 0
  ) {
    throw new Error("Invalid GSTile LOD selection options");
  }
  const context = projectionContext(options);

  const nodes = new Map(manifest.nodes.map((node) => [node.id, node]));
  const root = nodes.get(manifest.root);
  if (!root || representationCount(root) < 1) {
    throw new Error("GSTile LOD root has no renderable representation");
  }
  const parents = new Map<string, string>();
  for (const n of manifest.nodes) for (const c of n.children ?? []) parents.set(c, n.id);
  const refined = new Set<string>();
  for (const id of options.previousNodeIds ?? [])
    for (let p = parents.get(id); p !== undefined; p = parents.get(p)) refined.add(p);
  const projections = new Map<string, ReturnType<typeof projectNode>>();
  const projection = (node: GsTileNode) => {
    const cached = projections.get(node.id);
    if (cached) return cached;
    const projected = projectNode(node, context);
    if (refined.has(node.id)) projected.errorPixels /= 0.8;
    projections.set(node.id, projected);
    return projected;
  };
  if (!projection(root).visible && !options.retainOffscreenCoverage) {
    return {
      selectedNodeIds: [],
      residentGaussians: 0,
      maximumSelectedErrorPixels: 0,
      effectiveMaximumErrorPixels: 0,
      selectedExactNodes: 0,
      selectedProxyNodes: 0,
      selectedFullDepthNodes: 0,
      selectedShallowLeafNodes: 0,
      selectedInternalNodes: 0,
      selectedLeafDepthCounts: [],
      maximumSelectedProxyScreenRadiusPixels: 0,
      budgetLimited: false,
      unresolvedMaximumErrorPixels: 0,
    };
  }
  if (representationCount(root) > options.maximumResidentGaussians) {
    throw new Error("GSTile root proxy exceeds the resident splat budget");
  }

  const childrenOf = (node: GsTileNode) => {
    if (!node.children) return [];
    const children = node.children.map((id) => nodes.get(id));
    if (children.some((child) => !child || representationCount(child) < 1)) {
      throw new Error(`GSTile node ${node.id} has invalid LOD children`);
    }
    const validChildren = children as GsTileNode[];
    return options.retainOffscreenCoverage
      ? validChildren
      : validChildren.filter((child) => projection(child).visible);
  };

  // Cesium-style REPLACE traversal: every visible branch is evaluated against
  // one SSE threshold. A parent whose conservative traversal volume intersects
  // the frustum but whose child union is entirely outside contributes nothing.
  // Keeping that parent would render a coarse proxy over unrelated pixels.
  const buildCut = (maximumErrorPixels: number): LodCut => {
    const selected: GsTileNode[] = [];
    let residentGaussians = 0;
    let maximumSelectedErrorPixels = 0;
    let selectedExactNodes = 0;
    let selectedProxyNodes = 0;
    let maximumSelectedProxyScreenRadiusPixels = 0;

    const select = (node: GsTileNode) => {
      const projected = projection(node);
      selected.push(node);
      residentGaussians += representationCount(node);
      if (node.children && node.lodTile) {
        selectedProxyNodes += 1;
        maximumSelectedProxyScreenRadiusPixels = Math.max(
          maximumSelectedProxyScreenRadiusPixels,
          projected.screenRadiusPixels,
        );
      } else {
        selectedExactNodes += 1;
      }
      maximumSelectedErrorPixels = Math.max(
        maximumSelectedErrorPixels,
        projected.errorPixels,
      );
    };

    const visit = (node: GsTileNode) => {
      const projected = projection(node);
      if (!projected.visible) {
        // Keep one coarse, non-overlapping representation for every branch
        // just outside the current frustum. A rapid zoom-out can then reveal
        // complete (albeit coarse) geometry immediately instead of holes while
        // a new merged GPU cut is decoded and uploaded.
        if (options.retainOffscreenCoverage) select(node);
        return;
      }
      const children = childrenOf(node);
      if (node.children && children.length === 0) return;
      if (
        children.length > 0 &&
        projected.errorPixels > maximumErrorPixels
      ) {
        for (const child of children) visit(child);
        return;
      }
      select(node);
    };

    visit(root);
    return {
      nodes: selected,
      residentGaussians,
      maximumSelectedErrorPixels,
      selectedExactNodes,
      selectedProxyNodes,
      maximumSelectedProxyScreenRadiusPixels,
    };
  };

  // Use the strictest *global* SSE that fits the resident budget. Cesium's
  // memory-adjusted SSE raises the threshold when the requested cut is too
  // expensive; PlayCanvas' streamed SOG balancer also spends spare budget by
  // moving the closest nodes to a finer LOD. A single global threshold keeps
  // the cut spatially coherent, and a difference-array sweep finds the exact
  // minimum feasible threshold even when culling makes cost non-monotone.
  const candidateErrors = [...new Set([
    0,
    ...manifest.nodes
      .filter((node) => node.children && projection(node).visible)
      .map((node) => projection(node).errorPixels)
      .filter((error) => Number.isFinite(error) && error > 0),
  ])].sort((left, right) => left - right);
  const errorIndex = new Map(
    candidateErrors.map((value, index) => [value, index]),
  );
  const costDeltas = new Array<number>(candidateErrors.length + 1).fill(0);
  const addInterval = (lowError: number, highError: number, weight: number) => {
    const lowIndex = errorIndex.get(lowError);
    const highIndex =
      highError === Number.POSITIVE_INFINITY
        ? candidateErrors.length
        : errorIndex.get(highError);
    if (
      lowIndex !== undefined &&
      highIndex !== undefined &&
      lowIndex < highIndex
    ) {
      costDeltas[lowIndex] += weight;
      costDeltas[highIndex] -= weight;
    }
  };
  const accumulateIntervals = (node: GsTileNode, enterError: number) => {
    const projected = projection(node);
    if (!projected.visible) {
      if (options.retainOffscreenCoverage) {
        addInterval(0, enterError, representationCount(node));
      }
      return;
    }
    const children = childrenOf(node);
    if (node.children && children.length === 0) return;
    if (children.length > 0 && projected.errorPixels > 0) {
      if (
        Number.isFinite(projected.errorPixels) &&
        projected.errorPixels < enterError
      ) {
        addInterval(
          projected.errorPixels,
          enterError,
          representationCount(node),
        );
      }
      const childEnter = Math.min(enterError, projected.errorPixels);
      for (const child of children) accumulateIntervals(child, childEnter);
    } else {
      addInterval(0, enterError, representationCount(node));
    }
  };
  accumulateIntervals(root, Number.POSITIVE_INFINITY);
  let runningCost = 0;
  let effectiveMaximumErrorPixels: number | null = null;
  for (let index = 0; index < candidateErrors.length; index += 1) {
    runningCost += costDeltas[index];
    if (runningCost <= options.maximumResidentGaussians) {
      effectiveMaximumErrorPixels = candidateErrors[index];
      break;
    }
  }
  if (effectiveMaximumErrorPixels === null) {
    throw new Error("GSTile hierarchy cannot satisfy the resident splat budget");
  }
  const selectedCut = buildCut(effectiveMaximumErrorPixels);
  const budgetLimited =
    effectiveMaximumErrorPixels > options.maximumProjectedErrorPixels;
  if (
    options.includeSiblingLeaves &&
    selectedCut.selectedProxyNodes === 0 &&
    selectedCut.residentGaussians < options.maximumResidentGaussians
  ) {
    const selectedIds = new Set(selectedCut.nodes.map((node) => node.id));
    const parentByChild = new Map<string, GsTileNode>();
    for (const parent of manifest.nodes) {
      for (const childId of parent.children ?? []) parentByChild.set(childId, parent);
    }
    const candidates = new Map<string, GsTileNode>();
    for (const selected of selectedCut.nodes) {
      const parent = parentByChild.get(selected.id);
      if (!parent) continue;
      for (const siblingId of parent.children ?? []) {
        const sibling = nodes.get(siblingId);
        if (
          sibling &&
          !sibling.children &&
          sibling.tile &&
          !selectedIds.has(sibling.id)
        ) {
          candidates.set(sibling.id, sibling);
        }
      }
    }
    for (const sibling of [...candidates.values()].sort((left, right) =>
      left.id.localeCompare(right.id),
    )) {
      const count = representationCount(sibling);
      if (
        selectedCut.residentGaussians + count >
        options.maximumResidentGaussians
      ) continue;
      selectedCut.nodes.push(sibling);
      selectedIds.add(sibling.id);
      selectedCut.residentGaussians += count;
      selectedCut.selectedExactNodes += 1;
    }
  }

  const selectedNodes = selectedCut.nodes
    .sort((left, right) => {
      const priority =
        projection(right).screenRadiusPixels -
        projection(left).screenRadiusPixels;
      return priority || left.id.localeCompare(right.id);
    });
  const maximumManifestDepth = Math.max(
    ...manifest.nodes.map((node) => Math.max(node.id.length - 1, 0)),
  );
  const selectedFullDepthNodes = selectedNodes.filter(
    (node) => !node.children && node.id.length - 1 >= maximumManifestDepth,
  ).length;
  const selectedShallowLeafNodes = selectedNodes.filter(
    (node) => !node.children && node.id.length - 1 < maximumManifestDepth,
  ).length;
  const selectedInternalNodes = selectedNodes.filter(
    (node) => Boolean(node.children?.length),
  ).length;
  const selectedLeafDepthCounts = Array<number>(maximumManifestDepth + 1).fill(0);
  for (const node of selectedNodes) {
    if (node.children?.length) continue;
    const depth = Math.max(node.id.length - 1, 0);
    selectedLeafDepthCounts[depth] += 1;
  }
  return {
    selectedNodeIds: selectedNodes.map((node) => node.id),
    residentGaussians: selectedCut.residentGaussians,
    maximumSelectedErrorPixels: selectedCut.maximumSelectedErrorPixels,
    effectiveMaximumErrorPixels,
    selectedExactNodes: selectedCut.selectedExactNodes,
    selectedProxyNodes: selectedCut.selectedProxyNodes,
    selectedFullDepthNodes,
    selectedShallowLeafNodes,
    selectedInternalNodes,
    selectedLeafDepthCounts,
    maximumSelectedProxyScreenRadiusPixels:
      selectedCut.maximumSelectedProxyScreenRadiusPixels,
    budgetLimited,
    unresolvedMaximumErrorPixels: budgetLimited
      ? selectedCut.maximumSelectedErrorPixels
      : 0,
  };
};
