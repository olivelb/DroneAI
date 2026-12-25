import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { waitForRetry } from "./wait-for-retry";

describe("waitForRetry", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("rejects an already cancelled retry without scheduling a timer", async () => {
    const signal = AbortSignal.abort(new Error("cancelled"));
    await expect(waitForRetry(100, signal)).rejects.toBe(signal.reason);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("clears the timer and preserves the cancellation reason during a wait", async () => {
    const controller = new AbortController();
    const waiting = waitForRetry(100, controller.signal);
    expect(vi.getTimerCount()).toBe(1);
    controller.abort(new Error("superseded"));
    await expect(waiting).rejects.toBe(controller.signal.reason);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("waits for the full delay and detaches the abort listener on completion", async () => {
    const { signal } = new AbortController();
    const remove = vi.spyOn(signal, "removeEventListener");
    const done = vi.fn();
    const waiting = waitForRetry(100, signal).then(done);
    await vi.advanceTimersByTimeAsync(99);
    expect(done).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await waiting;
    expect(done).toHaveBeenCalledOnce();
    expect(remove).toHaveBeenCalledWith("abort", expect.any(Function));
  });
});
