import { choice, expect, test } from "@anomaly/tear/mbt";
import { storage } from "./host";

type Request = "interrupt" | "resume" | "updated";
export default test<Request>({
  id: "resume-version",
  maxSteps: 5,
  hosts: { download: storage<Request>("resume.py") },
  choices: () => [
    choice("interrupt" as const),
    choice("resume" as const),
    choice("updated" as const),
  ],
  act(w, action: Request) {
    w.hosts.download.send(action);
  },
  reply(_, _sent, bytes) {
    if (bytes !== null && bytes !== "AAAA")
      expect(bytes, "download-is-one-version").toEqual("BBBB");
  },
});
