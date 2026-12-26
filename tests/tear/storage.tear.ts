import { choice, expect, test } from "@anomaly/tear/mbt";
import { storage, type Action } from "./host";
type Slot = Action | "failed-copy";
export default test<Slot>({
  id: "save-slots",
  maxSteps: 12,
  hosts: { storage: storage<Slot>("storage.py") },
  choices: () => [
    choice("one" as const),
    choice("two" as const),
    choice("failed-copy" as const),
  ],
  act(w, a: Slot) {
    w.hosts.storage.send(a);
  },
  reply(_, sent, files) {
    if (sent.action === "failed-copy") {
      expect(files, "failed-copy-keeps-backups").toEqual(true);
      return;
    }
    expect(files, "snapshot-matches-live-slots").toEqual([sent.action]);
  },
});
