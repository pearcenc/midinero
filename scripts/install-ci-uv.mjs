// Keep the pinned archives in sync with the immutable uv release and its checksums.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { appendFileSync, mkdtempSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const version = "0.12.12";
const archives = {
  "darwin-arm64": [
    "aarch64-apple-darwin",
    "tar.gz",
    "46740540b63fdee9a6cb2e19baf3f1f475b850c440a33e63455087a6871263f1",
  ],
  "linux-x64": [
    "x86_64-unknown-linux-gnu",
    "tar.gz",
    "ab9b309d4586403f024e100abaceb396616e178a553e2500c36087d180f09509",
  ],
  "win32-x64": [
    "x86_64-pc-windows-msvc",
    "zip",
    "3d54912924c36e862c14f427d04f2ed70a99e8001d1c30caa101f6d5711626d5",
  ],
};
const target = `${process.platform}-${process.arch}`;
const archive = archives[target];
if (!archive) {
  throw new Error(`No pinned uv archive for ${target}`);
}

const [triple, extension, expectedHash] = archive;
const filename = `uv-${triple}.${extension}`;
const response = await fetch(
  `https://github.com/astral-sh/uv/releases/download/${version}/${filename}`,
  { signal: AbortSignal.timeout(90_000) },
);
if (!response.ok) {
  throw new Error(`uv download failed with HTTP ${response.status}`);
}
const bytes = Buffer.from(await response.arrayBuffer());
if (createHash("sha256").update(bytes).digest("hex") !== expectedHash) {
  throw new Error(`uv checksum mismatch for ${filename}`);
}

const installDir = mkdtempSync(join(process.env.RUNNER_TEMP, "midinero-uv-"));
const archivePath = join(installDir, filename);
writeFileSync(archivePath, bytes);
execFileSync("tar", ["-xf", archivePath, "-C", installDir], { stdio: "inherit" });
const bin = process.platform === "win32" ? installDir : join(installDir, `uv-${triple}`);
const executable = process.platform === "win32" ? "uv.exe" : "uv";
execFileSync(join(bin, executable), ["--version"], { stdio: "inherit" });
appendFileSync(process.env.GITHUB_PATH, `${bin}\n`);
