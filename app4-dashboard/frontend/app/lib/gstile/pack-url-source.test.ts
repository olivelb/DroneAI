import { afterEach, describe, expect, it, vi } from "vitest";
import type { GsTileViewerDescriptor } from "./descriptor";
import { GsTilePackUrlSource } from "./pack-url-source";
import { GsTileRangeScheduler, isGsTileAuthStatusError } from "./range-source";

const PACK_SHA = "a".repeat(64);
const ZSTD_SHA = "b".repeat(64);

const makeDescriptor = (
  generation: number,
  expiresAtMs: number,
  overrides: Partial<GsTileViewerDescriptor> = {},
): GsTileViewerDescriptor => ({
  artifactId: "art-1",
  bundleId: `sha256:${"c".repeat(64)}`,
  expiresAt: new Date(expiresAtMs).toISOString(),
  manifest: {
    schema: "droneai-gstile",
    version: 1,
    profile: "dronegs-sh3-opacity-sh3-q96-adaptive-lod-v4",
    bundleId: `sha256:${"c".repeat(64)}`,
    source: {
      sha256: "d".repeat(64),
      gaussianCount: 1,
      colorShDegree: 3,
      opacityShDegree: 3,
      recordBytes: 296,
    },
    coordinateFrame: { kind: "local", origin: [0, 0, 0], crs: null },
    root: "r",
    nodes: [],
    packs: [
      {
        id: "p0",
        path: "packs/p0.gst",
        byteOffset: 32,
        byteLength: 4,
        recordCount: 1,
        payloadCrc32: "00000000",
        sha256: PACK_SHA,
        encodings: {
          zstd: {
            path: "packs/p0.gst.zst",
            byteLength: 4,
            sha256: ZSTD_SHA,
          },
        },
      },
    ],
    statistics: {
      leafCount: 1,
      packBytes: 4,
      bytesPerGaussian: 4,
      lod: "deterministic-adaptive-cost-moment-opacity-refit-v4",
    },
  },
  packUrls: new Map([
    [
      "p0",
      {
        identity: `https://storage.test/p0.gst?gen=${generation}`,
        zstd: `https://storage.test/p0.gst.zst?gen=${generation}`,
      },
    ],
  ]),
  recommendedView: null,
  ...overrides,
});

describe("GsTilePackUrlSource", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("refreshes proactively only when inside the expiry lead window", async () => {
    let nowMs = 1_000_000;
    const lifecycle = new AbortController();
    const fetchDescriptor = vi.fn(async () => makeDescriptor(1, nowMs + 900_000));
    const source = new GsTilePackUrlSource(
      makeDescriptor(0, nowMs + 900_000),
      fetchDescriptor,
      lifecycle.signal,
      { now: () => nowMs, refreshLeadMilliseconds: 60_000 },
    );

    const fresh = await source.resolve(lifecycle.signal);
    expect(fresh.generation).toBe(0);
    expect(fetchDescriptor).not.toHaveBeenCalled();

    nowMs += 839_999;
    expect((await source.resolve(lifecycle.signal)).generation).toBe(0);
    expect(fetchDescriptor).not.toHaveBeenCalled();

    nowMs += 1;
    const refreshed = await source.resolve(lifecycle.signal);
    expect(refreshed.generation).toBe(1);
    expect(refreshed.packUrls.get("p0")?.identity).toContain("gen=1");
    expect(fetchDescriptor).toHaveBeenCalledTimes(1);
  });

  it("coalesces concurrent refreshes and skips duplicate auth-failure refreshes", async () => {
    let resolveFetch!: (value: GsTileViewerDescriptor) => void;
    const lifecycle = new AbortController();
    const fetchDescriptor = vi.fn(
      () => new Promise<GsTileViewerDescriptor>((resolve) => { resolveFetch = resolve; }),
    );
    const source = new GsTilePackUrlSource(
      makeDescriptor(0, 2_000_000),
      fetchDescriptor,
      lifecycle.signal,
      { now: () => 1_000_000 },
    );

    const cancelled = new AbortController();
    const waiters = [
      source.refreshAfterAuthFailure(0, cancelled.signal),
      ...Array.from({ length: 5 }, () => source.refreshAfterAuthFailure(0, lifecycle.signal)),
    ];
    cancelled.abort(new DOMException("tile cut cancelled", "AbortError"));
    expect(fetchDescriptor).toHaveBeenCalledTimes(1);
    resolveFetch(makeDescriptor(1, 2_900_000));

    const results = await Promise.allSettled(waiters);
    expect(results[0].status).toBe("rejected");
    for (const result of results.slice(1)) {
      expect(result.status).toBe("fulfilled");
      if (result.status === "fulfilled") {
        expect(result.value.generation).toBe(1);
        expect(result.value.packUrls.get("p0")?.identity).toContain("gen=1");
      }
    }

    const staleCaller = await source.refreshAfterAuthFailure(0, lifecycle.signal);
    expect(staleCaller.generation).toBe(1);
    expect(fetchDescriptor).toHaveBeenCalledTimes(1);
  });

  it("fails closed when session is revoked or identity/integrity changes", async () => {
    const lifecycle = new AbortController();
    const base = makeDescriptor(0, 2_000_000);
    const cases: Array<() => Promise<GsTileViewerDescriptor>> = [
      async () => { throw new Error("HTTP 403"); },
      async () => makeDescriptor(1, 2_900_000, { bundleId: `sha256:${"e".repeat(64)}` }),
      async () => makeDescriptor(1, 2_900_000, { artifactId: "art-2" }),
      async () => {
        const changed = makeDescriptor(1, 2_900_000);
        changed.manifest.packs[0].sha256 = "f".repeat(64);
        return changed;
      },
    ];
    for (const failingFetch of cases) {
      const source = new GsTilePackUrlSource(base, failingFetch, lifecycle.signal, {
        now: () => 1_000_000,
      });
      await expect(source.refreshAfterAuthFailure(0, lifecycle.signal)).rejects.toThrow();
      expect(source.current().generation).toBe(0);
    }
  });

  it("recovers expired presigned URLs via single refresh while preserving hash cache", async () => {
    const lifecycle = new AbortController();
    const fetchDescriptor = vi.fn(async () => makeDescriptor(1, 2_900_000));
    const source = new GsTilePackUrlSource(
      makeDescriptor(0, 2_000_000),
      fetchDescriptor,
      lifecycle.signal,
      { now: () => 1_000_000 },
    );
    const scheduler = new GsTileRangeScheduler(1, 1024);
    const range = { start: 0, length: 4 };
    const identity = `sha256:${PACK_SHA}`;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("gen=0")) return new Response(null, { status: 403 });
      return new Response(new Uint8Array([9, 8, 7, 6]), {
        status: 206,
        headers: { "Content-Range": "bytes 0-3/4" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const attempt = async () => {
      const snapshot = await source.resolve(lifecycle.signal);
      try {
        return await scheduler.fetch(
          snapshot.packUrls.get("p0")!.identity!,
          range,
          lifecycle.signal,
          identity,
        );
      } catch (error) {
        if (!isGsTileAuthStatusError(error)) throw error;
        const refreshed = await source.refreshAfterAuthFailure(snapshot.generation, lifecycle.signal);
        return scheduler.fetch(
          refreshed.packUrls.get("p0")!.identity!,
          range,
          lifecycle.signal,
          identity,
        );
      }
    };

    expect(new Uint8Array(await attempt())).toEqual(new Uint8Array([9, 8, 7, 6]));
    expect(fetchDescriptor).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(scheduler.hasLocallyAvailable("https://storage.test/p0.gst?gen=1", range, identity)).toBe(true);
    expect(new Uint8Array(await attempt())).toEqual(new Uint8Array([9, 8, 7, 6]));
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // A second auth failure on a fresh uncached range stops after one refresh.
    const always403 = vi.fn(async () => new Response(null, { status: 403 }));
    vi.stubGlobal("fetch", always403);
    const secondFetchDescriptor = vi.fn(async () => makeDescriptor(1, 2_900_000));
    const secondSource = new GsTilePackUrlSource(
      makeDescriptor(0, 2_000_000),
      secondFetchDescriptor,
      lifecycle.signal,
      { now: () => 1_000_000 },
    );
    const secondScheduler = new GsTileRangeScheduler(1, 1024);
    const secondAttempt = async () => {
      const snap = await secondSource.resolve(lifecycle.signal);
      try {
        return await secondScheduler.fetch(
          snap.packUrls.get("p0")!.identity!,
          range,
          lifecycle.signal,
          identity,
        );
      } catch (error) {
        if (!isGsTileAuthStatusError(error)) throw error;
        const refreshed = await secondSource.refreshAfterAuthFailure(snap.generation, lifecycle.signal);
        return secondScheduler.fetch(
          refreshed.packUrls.get("p0")!.identity!,
          range,
          lifecycle.signal,
          identity,
        );
      }
    };
    await expect(secondAttempt()).rejects.toThrow(/HTTP 403/);
    expect(secondFetchDescriptor).toHaveBeenCalledTimes(1);
    expect(always403).toHaveBeenCalledTimes(2);
  });

  it("does not fall back from zstd-http to fallbackUrl on HTTP 403", async () => {
    const fetchMock = vi.fn(async () => new Response(null, { status: 403 }));
    vi.stubGlobal("fetch", fetchMock);
    const scheduler = new GsTileRangeScheduler(1, 1024);
    await expect(
      scheduler.fetch(
        "https://storage.test/p0.gst.zst?gen=0",
        { start: 0, length: 4 },
        undefined,
        `sha256:${PACK_SHA}`,
        {
          url: "https://storage.test/p0.gst.zst?gen=0",
          byteLength: 4,
          encoding: "zstd-http",
          fallbackUrl: "https://storage.test/p0.gst?gen=0",
        },
      ),
    ).rejects.toThrow(/HTTP 403/);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(scheduler.statistics().zstdFallbacks).toBe(0);
  });
});
