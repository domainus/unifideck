// Ensure a standards-compliant in-memory localStorage in jsdom tests even on
// Node 25+, where Node's built-in `--localstorage-file` stub exposes a global
// object missing `.clear()` / `.removeItem()` and shadows jsdom's Storage.
function installMemoryStorage(): void {
  const store = new Map<string, string>();
  const proto =
    typeof Storage !== "undefined" && Storage.prototype
      ? Storage.prototype
      : Object.prototype;

  if (typeof Storage !== "undefined" && Storage.prototype) {
    Object.defineProperties(Storage.prototype, {
      length: {
        configurable: true,
        get() {
          return store.size;
        },
      },
      clear: {
        configurable: true,
        writable: true,
        value() {
          store.clear();
        },
      },
      getItem: {
        configurable: true,
        writable: true,
        value(key: string) {
          return store.has(key) ? store.get(key)! : null;
        },
      },
      key: {
        configurable: true,
        writable: true,
        value(index: number) {
          return Array.from(store.keys())[index] ?? null;
        },
      },
      removeItem: {
        configurable: true,
        writable: true,
        value(key: string) {
          store.delete(key);
        },
      },
      setItem: {
        configurable: true,
        writable: true,
        value(key: string, value: string) {
          store.set(String(key), String(value));
        },
      },
    });
  }

  const storage = Object.create(proto) as Storage;
  Object.defineProperty(window, "localStorage", {
    value: storage,
    configurable: true,
    writable: true,
  });
  Object.defineProperty(globalThis, "localStorage", {
    value: storage,
    configurable: true,
    writable: true,
  });
}

if (
  typeof window !== "undefined" &&
  typeof window.localStorage?.clear !== "function"
) {
  installMemoryStorage();
}
