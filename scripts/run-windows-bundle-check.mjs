/** Copy a Windows bundle to a temporary directory and drive the copy. */
import { spawnSync } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

if (process.platform !== "win32") {
  throw new Error("the Windows bundle check must run on Windows");
}

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const desktop = join(root, "desktop");
const bundle =
  process.env.MIDINERO_WINDOWS_BUNDLE_DIR ??
  join(desktop, "dist", "midinero-win32-x64");
const executable = join(bundle, "midinero.exe");
const python = join(root, "backend", ".venv", "Scripts", "python.exe");

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { stdio: "inherit", ...options });
  if (result.error) throw result.error;
  if (result.status !== 0)
    throw new Error(`${command} exited with ${result.status}`);
}

if (!existsSync(executable)) {
  throw new Error(
    `No Windows bundle at ${executable}; build the payload and run pnpm bundle`,
  );
}
if (!existsSync(python)) {
  throw new Error(
    `No checkout Python at ${python}; run uv sync --frozen in backend`,
  );
}

const workspace = mkdtempSync(join(tmpdir(), "midinero-bundle-test-"));
const copy = join(workspace, "midinero-win32-x64");
const appDir = join(workspace, "data");
const database = join(appDir, "bundle.test.db");
const url = `sqlite+aiosqlite:///${database.replaceAll("\\", "/")}`;
// The app-wide settings file, under the same rule as the database (#0425).
const settings = join(appDir, "settings.test.json");
try {
  run(python, [join(root, "scripts", "disposable_db.py"), url]);
  run(python, [join(root, "scripts", "disposable_db.py"), "--settings", settings]);
  console.log(`> copying Windows bundle to ${copy}`);
  cpSync(bundle, copy, { recursive: true });
  const barePath = [
    join(process.env.SystemRoot ?? "C:\\Windows", "System32"),
    process.env.SystemRoot ?? "C:\\Windows",
  ].join(";");
  run(
    process.execPath,
    [
      "node_modules/@playwright/test/cli.js",
      "test",
      ...process.argv.slice(2),
    ],
    {
      cwd: desktop,
      env: {
        ...process.env,
        MIDINERO_BUNDLE: join(copy, "midinero.exe"),
        MIDINERO_BUNDLE_BARE_PATH: barePath,
        MIDINERO_APP_DIR: appDir,
        MIDINERO_DATABASE_URL: url,
        MIDINERO_SETTINGS_FILE: settings,
        MIDINERO_DISPOSABLE_ONLY: "1",
        MIDINERO_DESKTOP_TEST_DB: database,
      },
    },
  );
} catch (error) {
  const backendLog = join(appDir, "logs", "backend.log");
  if (existsSync(backendLog)) {
    const shutdownLog = readFileSync(backendLog, "utf8")
      .split(/\r?\n/)
      .filter((line) => /shut(ting)?\s?down|waiting for .* to (close|complete)|finished server process/i.test(line))
      .slice(-30);
    if (shutdownLog.length) console.error(shutdownLog.join("\n"));
  }
  throw error;
} finally {
  rmSync(workspace, { recursive: true, force: true });
}
