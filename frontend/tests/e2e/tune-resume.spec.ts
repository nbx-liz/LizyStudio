import { type APIRequestContext, expect, test } from "@playwright/test";
import * as fs from "node:fs";
import * as path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { E2E_JOBS_DIR, e2eTmpPath } from "./helpers/temp-root";

const API = "http://localhost:8501/api";
const WS = "ws://localhost:8501/ws";

/**
 * P-0099 v3-20g: end-to-end pause / unpause flow against the real
 * backend.
 *
 * Drives the full HTTP contract — POST /tune, POST /pause,
 * GET /jobs/{id} polling, POST /unpause, terminal completion — so a
 * regression in any layer (cancel-aware-cb, _run_job_core paused
 * branch, subprocess parent finally, JobStore primitives, API
 * validation) surfaces as a black-box failure.
 *
 * The spec uses a Tune of one round and N_TRIALS trials, and pauses it
 * once the first trial is stored. Before P-0128 the rest of the round ran
 * first. How far it got is read from the job's Optuna study, not from a
 * frame or the result.
 *
 * Why this lives in Playwright instead of pytest: the only reliable
 * way to exercise the full pause flow is through the public HTTP API
 * (the worker thread + cooperative-cb path is genuinely concurrent),
 * and the existing tune E2E specs already use APIRequestContext for
 * the same reason. This spec is API-driven — the UI button affordances
 * are covered separately by the Vitest component tests in v3-20f.
 */

function createTestCsv(): string {
  const csvPath = e2eTmpPath("e2e_tune_resume_test_data.csv");
  const rows = ["id,age,income,gender,target"];
  for (let i = 0; i < 100; i++) {
    rows.push(
      `${i},${20 + (i % 50)},${30000 + i * 100},${i % 2 === 0 ? "M" : "F"},${i % 2}`,
    );
  }
  fs.writeFileSync(csvPath, rows.join("\n"));
  return csvPath;
}

const N_TRIALS = 12;

interface Study {
  /** Every trial as stored: number, state and both times. */
  trials: Record<string, unknown>[];
  /** Whether the round was started, and whether it was ended. */
  started: boolean;
  ended: boolean;
}

/** Read the job's study from the file the worker wrote. */
function readStudy(jobId: string): Study {
  const file = path.join(E2E_JOBS_DIR, jobId, "optuna.db");
  const db = new DatabaseSync(file, { readOnly: true, timeout: 5000 });
  try {
    const trials = db
      .prepare(
        "SELECT trial_id, number, state, datetime_start, datetime_complete FROM trials ORDER BY number",
      )
      .all();
    const keys = db
      .prepare("SELECT key FROM study_user_attributes")
      .all()
      .map((row) => String(row.key));
    return {
      trials: trials.map((row) => ({ ...row })),
      started: keys.includes("lizyml:round:1"),
      ended: keys.includes("lizyml:round:1:end"),
    };
  } finally {
    db.close();
  }
}

/** Resolve at the first progress frame that carries a finished trial. */
function firstTrialFrame(jobId: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(`${WS}/jobs/${jobId}/progress`);
    const timer = setTimeout(() => {
      ws.close();
      reject(new Error("no trial frame within 60 s"));
    }, 60_000);
    ws.onmessage = (event) => {
      const frame = JSON.parse(String(event.data));
      if (frame.type !== "progress" || !frame.trial_results?.length) return;
      clearTimeout(timer);
      ws.close();
      resolve();
    };
    ws.onerror = () => {
      clearTimeout(timer);
      reject(new Error("the progress socket failed"));
    };
  });
}

async function pollJobUntilStatus(
  request: APIRequestContext,
  jobId: string,
  target: string,
  timeoutMs = 120_000,
  intervalMs = 500,
): Promise<Record<string, unknown>> {
  const deadline = Date.now() + timeoutMs;
  let lastStatus: string | undefined;
  while (Date.now() < deadline) {
    const res = await request.get(`${API}/jobs/${jobId}`);
    expect(res.status()).toBe(200);
    const body = await res.json();
    lastStatus = body.status as string;
    if (lastStatus === target) {
      return body;
    }
    // Short-circuit on terminal-but-not-target so the test fails fast
    // instead of timing out when the worker died unexpectedly.
    if (
      target !== lastStatus &&
      (lastStatus === "completed" ||
        lastStatus === "failed" ||
        lastStatus === "cancelled")
    ) {
      throw new Error(
        `Job ${jobId} reached terminal "${lastStatus}" before target "${target}"`,
      );
    }
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  throw new Error(
    `Job ${jobId} did not reach "${target}" within ${timeoutMs}ms (last: ${lastStatus})`,
  );
}

test.describe("Tune pause / unpause flow (P-0099 v3-20g)", () => {
  test.setTimeout(180_000);

  test.beforeEach(async ({ request }) => {
    await request.post(`${API}/workspace/reset`);
  });

  test("API: tune -> pause -> paused -> unpause -> completed (in-place resume)", async ({
    request,
  }) => {
    // ---- Setup: load data + config + start tune --------------------------
    const csvPath = createTestCsv();
    const loadRes = await request.post(`${API}/workspace/data/path`, {
      data: { path: csvPath },
    });
    expect(loadRes.status()).toBe(200);

    const defaultsRes = await request.get(
      `${API}/workspace/config/defaults?task=binary&target=target`,
    );
    expect(defaultsRes.status()).toBe(200);
    const defaults = await defaultsRes.json();

    const config = {
      ...defaults,
      tuning: {
        optuna: {
          params: { n_trials: N_TRIALS, timeout: null },
          space: {
            learning_rate: { type: "float", low: 0.001, high: 0.3, log: true },
          },
        },
      },
    };

    const putRes = await request.put(`${API}/workspace/config`, {
      data: config,
    });
    expect(putRes.status()).toBe(200);

    const tuneRes = await request.post(`${API}/workspace/tune`);
    expect(tuneRes.status()).toBe(200);
    const tuneBody = await tuneRes.json();
    const jobId = tuneBody.job_id as string;
    expect(jobId).toBeTruthy();

    // P-0119: the job is "running" from the /tune request on, so a pause sent
    // at once would land during setup and stop it before any trial. Wait for
    // the first trial, so that the pause lands inside the round.
    await firstTrialFrame(jobId);

    // ---- Pause ------------------------------------------------------------
    const pauseRes = await request.post(`${API}/jobs/${jobId}/pause`);
    expect(
      pauseRes.status(),
      `POST /pause should accept a running tune; got ${pauseRes.status()} with body ${await pauseRes.text()}`,
    ).toBe(200);
    const pauseBody = await pauseRes.json();
    expect(pauseBody.status).toBe("pause_requested");

    // The worker observes the on-disk PAUSE flag at the next
    // cooperative-cb boundary. With trials of ~3 s each, the longest
    // we should wait is one trial duration plus the fold-cb cadence.
    const pausedJob = await pollJobUntilStatus(
      request,
      jobId,
      "paused",
      60_000,
      250,
    );
    expect(pausedJob.completed_at).toBeNull();

    // P-0128: it stopped inside the round, with trials left to run.
    const paused = readStudy(jobId);
    expect([paused.started, paused.ended]).toEqual([true, false]);
    const before = paused.trials.length;
    expect(before).toBeGreaterThan(0);
    expect(before).toBeLessThan(N_TRIALS);
    expect(paused.trials.map((t) => t.state)).toEqual(
      Array(before).fill("COMPLETE"),
    );

    // INV-pause-1: the workspace status must report the paused job as
    // the active slot owner — a /tune attempt while paused must be
    // rejected with JOB_CONFLICT.
    const conflictRes = await request.post(`${API}/workspace/tune`);
    expect(
      conflictRes.status(),
      "INV-1 + INV-pause-1: /tune while paused must be 409 JOB_CONFLICT",
    ).toBe(409);

    // ---- Unpause ----------------------------------------------------------
    const unpauseRes = await request.post(`${API}/jobs/${jobId}/unpause`);
    expect(
      unpauseRes.status(),
      `POST /unpause should accept a paused tune; got ${unpauseRes.status()} with body ${await unpauseRes.text()}`,
    ).toBe(200);
    const unpauseBody = await unpauseRes.json();
    expect(unpauseBody.status).toBe("unpause_started");
    expect(unpauseBody.job_id).toBe(jobId); // in-place: same id

    // ---- Wait for terminal completion -------------------------------------
    const completedJob = await pollJobUntilStatus(
      request,
      jobId,
      "completed",
      120_000,
      500,
    );
    const tuneResult = completedJob.tune_result as Record<string, unknown>;
    expect(tuneResult).toBeTruthy();
    const trials = tuneResult.trials as unknown[];
    expect(Array.isArray(trials)).toBe(true);
    expect(trials.length).toBe(N_TRIALS);
    // INV-4: the same study went on. The paused trials are the same rows, and
    // only the rest was added.
    const final = readStudy(jobId);
    expect(final.ended).toBe(true);
    expect(final.trials.slice(0, before)).toEqual(paused.trials);
    expect(final.trials.map((t) => [t.number, t.state])).toEqual(
      Array.from({ length: N_TRIALS }, (_, i) => [i, "COMPLETE"]),
    );
  });

  test("API: pause on fit job is rejected with JOB_NOT_PAUSEABLE", async ({
    request,
  }) => {
    const csvPath = createTestCsv();
    const loadRes = await request.post(`${API}/workspace/data/path`, {
      data: { path: csvPath },
    });
    expect(loadRes.status()).toBe(200);
    const defaultsRes = await request.get(
      `${API}/workspace/config/defaults?task=binary&target=target`,
    );
    expect(defaultsRes.status()).toBe(200);
    const defaults = await defaultsRes.json();
    await request.put(`${API}/workspace/config`, { data: defaults });

    const fitRes = await request.post(`${API}/workspace/fit`);
    expect(fitRes.status()).toBe(200);
    const fitJobId = (await fitRes.json()).job_id as string;

    // Try /pause as fast as possible — the fit may still be running or
    // may already be completed; both states reject /pause for a fit
    // job (running -> JOB_NOT_PAUSEABLE; terminal -> same).
    const pauseRes = await request.post(`${API}/jobs/${fitJobId}/pause`);
    expect(
      [400, 404].includes(pauseRes.status()),
      `Pause on a fit job must be rejected (400/404); got ${pauseRes.status()}`,
    ).toBe(true);
    if (pauseRes.status() === 400) {
      const body = await pauseRes.json();
      expect(body.error.code).toBe("JOB_NOT_PAUSEABLE");
    }
  });

  test("API: unpause on a non-paused job is rejected with JOB_NOT_PAUSED", async ({
    request,
  }) => {
    const csvPath = createTestCsv();
    await request.post(`${API}/workspace/data/path`, { data: { path: csvPath } });
    const defaultsRes = await request.get(
      `${API}/workspace/config/defaults?task=binary&target=target`,
    );
    const defaults = await defaultsRes.json();
    await request.put(`${API}/workspace/config`, {
      data: {
        ...defaults,
        tuning: {
          optuna: { params: { n_trials: 1, timeout: null }, space: {} },
        },
      },
    });
    const tuneRes = await request.post(`${API}/workspace/tune`);
    const tuneJobId = (await tuneRes.json()).job_id as string;

    // Wait for completion (n_trials=1 keeps this fast).
    const completed = await pollJobUntilStatus(
      request,
      tuneJobId,
      "completed",
      60_000,
      500,
    );
    expect(completed.status).toBe("completed");

    const unpauseRes = await request.post(`${API}/jobs/${tuneJobId}/unpause`);
    expect(unpauseRes.status()).toBe(400);
    const body = await unpauseRes.json();
    expect(body.error.code).toBe("JOB_NOT_PAUSED");
  });
});
