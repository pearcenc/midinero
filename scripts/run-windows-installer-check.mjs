/** Verify isolated test installers without touching a normal installation (#0352). */
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { createReadStream, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

if (process.platform !== "win32")
  throw new Error("Installer checks require Windows");
const [firstArg, upgradeArg] = process.argv.slice(2);
if (!firstArg || !upgradeArg)
  throw new Error("Provide the first and upgrade test installer paths");
const first = resolve(firstArg),
  upgrade = resolve(upgradeArg);
async function checkedArtifact(path) {
  const metadata = JSON.parse(readFileSync(`${path}.json`, "utf8"));
  if (metadata.schema_version !== 1 || metadata.test_install !== true)
    throw new Error(
      "Only isolated test-identity installers may be checked automatically",
    );
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  if (hash.digest("hex") !== metadata.sha256)
    throw new Error("Installer artifact digest mismatch");
  if (!/^\d+\.\d+\.\d+$/.test(metadata.app_version))
    throw new Error("Invalid installer version");
  return metadata.app_version;
}
const firstVersion = await checkedArtifact(first),
  upgradeVersion = await checkedArtifact(upgrade);
const compareVersion = (a, b) => {
  const aa = a.split(".").map(Number),
    bb = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) if (aa[i] !== bb[i]) return aa[i] - bb[i];
  return 0;
};
if (compareVersion(upgradeVersion, firstVersion) <= 0)
  throw new Error("The upgrade must have a newer version");
const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const workspace = mkdtempSync(join(tmpdir(), "midinero-installer-test-"));
let passed = false;
try {
  const result = spawnSync(
    "cmd.exe",
    ["/d", "/s", "/c", "pnpm", "test:e2e", "e2e/installer.spec.ts"],
    {
      cwd: join(root, "desktop"),
      stdio: "inherit",
      env: {
        ...process.env,
        COREPACK_ENABLE_DOWNLOAD_PROMPT: "0",
        MIDINERO_INSTALLER_FIRST: first,
        MIDINERO_INSTALLER_UPGRADE: upgrade,
        MIDINERO_INSTALLER_FIRST_VERSION: firstVersion,
        MIDINERO_INSTALLER_UPGRADE_VERSION: upgradeVersion,
        MIDINERO_INSTALLER_WORKSPACE: workspace,
      },
    },
  );
  if (result.error) throw result.error;
  if (result.status !== 0)
    throw new Error(`Installer checks exited with ${result.status}`);
  passed = true;
} finally {
  // The test uninstalls in finally; only its own temporary files are removed here.
  if (passed) rmSync(workspace, { recursive: true, force: true });
  else console.error(`Installer evidence retained at ${workspace}`);
}
