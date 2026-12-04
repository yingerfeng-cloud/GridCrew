// Explicit Web Locks port for JSDOM; production uses the browser's own lock manager.
export function installEvaluationBrowser() {
  const descriptor = Object.getOwnPropertyDescriptor(navigator, "locks");
  const held = new Set<string>();
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: {
      async request<T>(
        name: string,
        options: LockOptions,
        callback: (lock: Lock | null) => T | PromiseLike<T>,
      ): Promise<T> {
        if (!options.ifAvailable || options.mode !== "exclusive")
          throw new Error("Unexpected lock profile in software test");
        if (held.has(name)) return await callback(null);
        held.add(name);
        try {
          return await callback({ name, mode: "exclusive" });
        } finally {
          held.delete(name);
        }
      },
    },
  });
  function clearRecovery() {
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const key = localStorage.key(i);
      if (key?.startsWith("gridcrew.m3.evaluation-start.v1:")) localStorage.removeItem(key);
    }
  }
  clearRecovery();
  return () => {
    clearRecovery();
    if (descriptor) Object.defineProperty(navigator, "locks", descriptor);
    else Reflect.deleteProperty(navigator, "locks");
  };
}
