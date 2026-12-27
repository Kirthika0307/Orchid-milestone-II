import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import openapiTS, { astToString } from "openapi-typescript";

const webDirectory = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const rootDirectory = resolve(webDirectory, "..");
const pythonCandidates = [
  process.env.PYTHON,
  resolve(rootDirectory, ".venv", "Scripts", "python.exe"),
  resolve(rootDirectory, ".venv", "bin", "python"),
  process.platform === "win32" ? "python" : "python3",
].filter(Boolean);
const python = pythonCandidates.find((candidate) =>
  candidate && (candidate.includes("/") || candidate.includes("\\")
    ? existsSync(candidate)
    : true),
);

if (!python) {
  throw new Error("Python was not found. Create the project virtual environment or set PYTHON.");
}

const exportSchema = spawnSync(
  python,
  [resolve(rootDirectory, "scripts", "export_openapi.py")],
  { cwd: rootDirectory, stdio: "inherit" },
);
if (exportSchema.error) throw exportSchema.error;
if (exportSchema.status !== 0) process.exit(exportSchema.status ?? 1);

const schema = JSON.parse(readFileSync(resolve(webDirectory, "openapi.json"), "utf8"));
const output = await openapiTS(schema);
writeFileSync(resolve(webDirectory, "src", "lib", "openapi.d.ts"), astToString(output));
