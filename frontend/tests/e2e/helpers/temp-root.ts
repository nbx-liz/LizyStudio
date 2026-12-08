import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export const E2E_TMP_ROOT = fs.realpathSync(os.tmpdir());
export const E2E_JOBS_DIR = path.join(E2E_TMP_ROOT, "e2e_jobs");

export function e2eTmpPath(basename: string): string {
  return path.join(E2E_TMP_ROOT, basename);
}
