import { host } from "@anomaly/tear/mbt";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

export type Action = "one" | "two";
export const storage = <A extends string = Action>(script: string) =>
  host<string, A, unknown, null>({
    open: () => mkdtempSync(join(tmpdir(), "ud-tear-")),
    act(root, action) {
      return JSON.parse(
        execFileSync("../../.venv/bin/python", [script, root, action], {
          encoding: "utf8",
          env: {
            ...process.env,
            PYTHONPATH: "../../py_modules",
            HOME: root,
            XDG_DATA_HOME: root,
          },
        }),
      );
    },
    observe: () => null,
    close: (root) => rmSync(root, { recursive: true }),
  });
