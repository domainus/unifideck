import { expect, it, vi } from "vitest";
import { applyAppContextMenuPatch } from "./app-context-menu-patch";

const { Menu, show, close, install } = vi.hoisted(() => {
  const close = vi.fn();
  class Menu {
    ids: number[] = [];
    GetTargetApps() {
      return this.ids.map((appid) => ({ appid }));
    }
    get GetPrimaryActionMenuItem() {
      return (action: string) => ({ props: { className: action + " steam", onSelected: vi.fn() } });
    }
    render(action: string) {
      return { type: () => null, props: { children: [this.GetPrimaryActionMenuItem(action)] } };
    }
  }
  return {
    Menu,
    show: vi.fn((_item: { props: { appId: number; onDone: () => void } }) => ({ Close: close })),
    close,
    install: vi.fn(async () => {}),
  };
});
vi.mock("./steam-modules", () => ({
  getBackend: () => "vite",
  viteModules: { only: () => ({ value: Menu }), findBySource: () => [] },
  isClassComponent: () => true,
}));
vi.mock("./steam-modules/health", () => ({ reportSurface: vi.fn() }));
vi.mock("../library-filters", () => ({
  getUnifideckGame: (id: number) => (id === 1 ? null : { isInstalled: id === 2 }),
}));
vi.mock("@decky/ui", () => ({ showModal: show, MenuItem: vi.fn() }));
vi.mock("react", () => ({
  useEffect: (effect: () => void) => {
    effect();
    effect();
  },
  useRef: () => ({ current: false }),
  createElement: (type: unknown, props: unknown) => ({ type, props }),
  isValidElement: Boolean,
  cloneElement: (item: { props: object }, props: object) => ({
    ...item,
    props: { ...item.props, ...props },
  }),
}));
vi.mock("../../contexts/DownloadContext", () => ({
  DownloadProvider: vi.fn(),
  useDownloads: () => ({ queue: null }),
}));
vi.mock("../../hooks/useGameInfo", () => ({
  useGameInfo: (id: number) => ({
    status: "ready",
    data: { store: "dmm", id, is_installed: false },
  }),
}));
vi.mock("../../hooks/useXboxPcStatus", () => ({ useXboxPcStatus: () => ({}) }));
vi.mock("../../hooks/usePlayActions", () => ({ useInstallAction: () => ({ install }) }));
import { InstallFlowModal } from "../../components/modals/InstallFlowModal";
vi.mock("../../components/modals/UninstallFlowModal", () => ({}));
vi.mock("../../components/modals/IrohSteamGameModal", () => ({}));
vi.mock("../../components/modals/ChangeExecutableModal", () => ({}));
vi.mock("../../hooks/useStoreCapability", () => ({}));
vi.mock("../../stores/iroh-state", () => ({ isIrohActive: () => false }));

it.each(["Decky", "Millennium"])(
  "routes single shortcut installs on %s and restores Steam on unload",
  async (loader) => {
    vi.clearAllMocks();
    vi.stubGlobal("window", loader === "Millennium" ? { MILLENNIUM_API: {} } : {});
    const patch = applyAppContextMenuPatch();
    const menu = new Menu();
    function select(ids: number[], action = "Install") {
      menu.ids = ids;
      const item = menu.render(action).props.children[0];
      item.props.onSelected();
    }
    try {
      select([1]);
      select([2]);
      select([3, 4]);
      select([3], "Play");
      select([3], "Uninstall");
      expect(show).not.toHaveBeenCalled();
      select([3]);
      select([4]);
      expect(show).toHaveBeenCalledTimes(2);
      expect(show).toHaveBeenLastCalledWith(
        expect.objectContaining({ props: expect.objectContaining({ appId: 4 }) }),
      );
      const host = InstallFlowModal(show.mock.calls[1][0].props);
      const flow = host.props.children;
      flow.type(flow.props);
      expect(install).toHaveBeenCalledTimes(1);
      await vi.waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    } finally {
      patch.unpatch();
      vi.unstubAllGlobals();
    }
    select([3]);
    expect(show).toHaveBeenCalledTimes(2);
  },
);
