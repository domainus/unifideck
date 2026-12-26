import { choice, expect, test } from "@anomaly/tear/mbt";
import { storage, type Action } from "./host";
export default test<Action>({
  id: "archive-parts",
  maxSteps: 5,
  hosts: { storage: storage("parts.py") },
  choices: () => [choice("one" as const), choice("two" as const)],
  act(w, a: Action) {
    w.hosts.storage.send(a);
  },
  reply(_, _sent, files) {
    expect(files, "completed-parts-retain-their-bytes").toEqual([]);
  },
});
