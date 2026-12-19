import type { GsTilePackTransportUrls } from "./backend";
import type { GsTileViewerDescriptor } from "./descriptor";

export type GsTilePackUrlSnapshot = {
  generation: number;
  packUrls: ReadonlyMap<string, GsTilePackTransportUrls>;
  expiresAtMs: number;
};

export type GsTileDescriptorFetcher = (
  signal: AbortSignal,
) => Promise<GsTileViewerDescriptor>;

export type GsTilePackUrlSourceOptions = {
  refreshLeadMilliseconds?: number;
  now?: () => number;
};

const DEFAULT_REFRESH_LEAD_MS = 60_000;

const waitWithSignal = <T,>(
  promise: Promise<T>,
  signal: AbortSignal,
): Promise<T> => {
  if (signal.aborted) return Promise.reject(signal.reason);
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(signal.reason);
    signal.addEventListener("abort", onAbort, { once: true });
    void promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
};

const parseExpiresAtMs = (expiresAt: string) => {
  const parsed = Date.parse(expiresAt);
  if (!Number.isFinite(parsed)) {
    throw new Error("GSTile descriptor expiresAt timestamp is invalid");
  }
  return parsed;
};

/**
 * Single-flight presigned URL refresher for an immutable GSTile bundle.
 *
 * Refreshes proactively before `expiresAt` and reactively on HTTP 401/403
 * from object storage, while validating that `bundleId`, `artifactId`, and
 * every pack's `(byteLength, sha256)` remain identical.
 */
export class GsTilePackUrlSource {
  readonly #artifactId: string;
  readonly #bundleId: string;
  readonly #expectedPacks: ReadonlyMap<string, { byteLength: number; sha256: string }>;
  readonly #fetchDescriptor: GsTileDescriptorFetcher;
  readonly #lifecycleSignal: AbortSignal;
  readonly #refreshLeadMs: number;
  readonly #now: () => number;
  #snapshot: GsTilePackUrlSnapshot;
  #inFlightRefresh: Promise<GsTilePackUrlSnapshot> | null = null;

  constructor(
    initialDescriptor: GsTileViewerDescriptor,
    fetchDescriptor: GsTileDescriptorFetcher,
    lifecycleSignal: AbortSignal,
    options: GsTilePackUrlSourceOptions = {},
  ) {
    const now = options.now ?? Date.now;
    const expiresAtMs = parseExpiresAtMs(initialDescriptor.expiresAt);
    const configuredLead = options.refreshLeadMilliseconds ?? DEFAULT_REFRESH_LEAD_MS;
    if (!Number.isFinite(configuredLead) || configuredLead < 0) {
      throw new Error("GSTile refresh lead time must be non-negative");
    }
    const remainingMs = Math.max(0, expiresAtMs - now());
    this.#artifactId = initialDescriptor.artifactId;
    this.#bundleId = initialDescriptor.bundleId;
    this.#expectedPacks = new Map(
      initialDescriptor.manifest.packs.map((pack) => [
        pack.id,
        { byteLength: pack.byteLength, sha256: pack.sha256.toLowerCase() },
      ]),
    );
    this.#fetchDescriptor = fetchDescriptor;
    this.#lifecycleSignal = lifecycleSignal;
    this.#refreshLeadMs = Math.min(configuredLead, Math.floor(remainingMs / 2));
    this.#now = now;
    this.#snapshot = {
      generation: 0,
      packUrls: initialDescriptor.packUrls,
      expiresAtMs,
    };
  }

  current(): GsTilePackUrlSnapshot {
    return this.#snapshot;
  }

  async resolve(signal: AbortSignal): Promise<GsTilePackUrlSnapshot> {
    signal.throwIfAborted();
    if (this.#now() < this.#snapshot.expiresAtMs - this.#refreshLeadMs) {
      return this.#snapshot;
    }
    return this.#refresh(signal);
  }

  async refreshAfterAuthFailure(
    failedGeneration: number,
    signal: AbortSignal,
  ): Promise<GsTilePackUrlSnapshot> {
    signal.throwIfAborted();
    if (this.#snapshot.generation > failedGeneration) {
      return this.#snapshot;
    }
    return this.#refresh(signal);
  }

  #refresh(signal: AbortSignal): Promise<GsTilePackUrlSnapshot> {
    if (!this.#inFlightRefresh) {
      this.#inFlightRefresh = this.#performRefresh().finally(() => {
        this.#inFlightRefresh = null;
      });
    }
    return waitWithSignal(this.#inFlightRefresh, signal);
  }

  async #performRefresh(): Promise<GsTilePackUrlSnapshot> {
    this.#lifecycleSignal.throwIfAborted();
    const next = await this.#fetchDescriptor(this.#lifecycleSignal);
    this.#lifecycleSignal.throwIfAborted();
    if (next.bundleId !== this.#bundleId || next.artifactId !== this.#artifactId) {
      throw new Error("GSTile descriptor identity changed during URL refresh");
    }
    const nextPacks = new Map(next.manifest.packs.map((pack) => [pack.id, pack]));
    for (const [packId, expected] of this.#expectedPacks) {
      const candidate = nextPacks.get(packId);
      if (
        !candidate ||
        candidate.byteLength !== expected.byteLength ||
        candidate.sha256.toLowerCase() !== expected.sha256 ||
        !next.packUrls.has(packId)
      ) {
        throw new Error(`GSTile pack ${packId} integrity changed during URL refresh`);
      }
    }
    const expiresAtMs = parseExpiresAtMs(next.expiresAt);
    this.#snapshot = {
      generation: this.#snapshot.generation + 1,
      packUrls: next.packUrls,
      expiresAtMs,
    };
    return this.#snapshot;
  }
}
