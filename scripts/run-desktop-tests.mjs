/** Launch the Electron suite with an isolated application directory and database. */
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const desktop = join(root, "desktop");
const appDir = mkdtempSync(join(tmpdir(), "midinero-desktop-test-"));
const database = join(appDir, "desktop.test.db");
const url = `sqlite+aiosqlite:///${database.replaceAll("\\", "/")}`;
// The app-wide settings file, under the same rule as the database (#0425).
const settings = join(appDir, "settings.test.json");
const python = join(
  root,
  "backend",
  ".venv",
  ...(process.platform === "win32"
    ? ["Scripts", "python.exe"]
    : ["bin", "python"]),
);

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { stdio: "inherit", ...options });
  if (result.error) throw result.error;
  if (result.status !== 0)
    throw new Error(`${command} exited with ${result.status}`);
}

function pnpm(args, options = {}) {
  if (process.platform === "win32") {
    run("cmd.exe", ["/d", "/s", "/c", "pnpm", ...args], options);
  } else {
    run("pnpm", args, options);
  }
}

try {
  if (!existsSync(python)) {
    throw new Error(
      `No checkout Python at ${python}; run uv sync --frozen in backend`,
    );
  }
  run(python, [join(root, "scripts", "disposable_db.py"), url]);
  run(python, [join(root, "scripts", "disposable_db.py"), "--settings", settings]);
  pnpm(["build"], { cwd: join(root, "frontend") });
  // Both native Electron hosts need the verified Pyodide assets (#0403).
  run(python, [join(root, "sandbox", "fetch.py"), "--pyodide-only"]);
  console.log(`> running the desktop suite (db=${database})`);
  run(process.execPath, ["node_modules/@playwright/test/cli.js", "test", ...process.argv.slice(2)], {
    cwd: desktop,
    env: {
      ...process.env,
      MIDINERO_APP_DIR: appDir,
      MIDINERO_DATABASE_URL: url,
      MIDINERO_SETTINGS_FILE: settings,
      // A backup copies only *.test.db files under test (#0452).
      MIDINERO_DISPOSABLE_ONLY: "1",
      MIDINERO_DESKTOP_TEST_DB: database,
    },
  });
} finally {
  rmSync(appDir, { recursive: true, force: true });
}
