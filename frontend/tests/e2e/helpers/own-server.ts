import { type APIRequestContext, expect } from "@playwright/test";
import { type ChildProcess, spawn } from "node:child_process";
import * as path from "node:path";
import { E2E_TMP_ROOT } from "./temp-root";

/** An isolated server that a spec can start and restart. */
export class OwnServer {
  readonly url: string;
  readonly api: string;
  private process: ChildProcess | null = null;

  constructor(
    readonly port: number,
    private readonly jobsDir: string,
  ) {
    this.url = `http://localhost:${port}`;
    this.api = `${this.url}/api`;
  }

  async start(request: APIRequestContext): Promise<void> {
    this.process = spawn(
      "uv",
      ["run", "lizystudio", "--port", String(this.port)],
      {
        cwd: path.resolve(".."),
        // Its own process group, so `stop` ends `uv` and the server.
        detached: true,
        stdio: "ignore",
        env: {
          ...process.env,
          LIZYSTUDIO_FILES_ROOT: E2E_TMP_ROOT,
          LIZYSTUDIO_JOBS_DIR: this.jobsDir,
        },
      },
    );
    await expect
      .poll(
        () =>
          request
            .get(`${this.api}/workspace/status`)
            .then((res) => res.status())
            .catch(() => 0),
        { timeout: 60_000 },
      )
      .toBe(200);
  }

  async stop(): Promise<void> {
    const child = this.process;
    this.process = null;
    if (!child?.pid || child.exitCode !== null) return;
    const ended = new Promise((resolve) => child.once("exit", resolve));
    process.kill(-child.pid, "SIGTERM");
    await ended;
  }
}
