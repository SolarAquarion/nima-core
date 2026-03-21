/**
 * Async Python Executor
 * Supports both execFile-style (path, args, opts) and inline script modes.
 *
 * Python binary resolution order:
 *   1. options.pythonBin (explicit override per-call)
 *   2. NIMA_PYTHON env var (set in openclaw.json env per-bot, e.g. C:\Python314\python.exe)
 *   3. "python3" (Linux/macOS default)
 *   4. "python"  (Windows fallback when python3 not on PATH)
 */
import { execFile } from "node:child_process";
import { promisify } from "node:util";

const execFilePromise = promisify(execFile);

/**
 * Resolve the Python binary to use.
 * @param {string} [override] - Explicit binary path (takes priority)
 * @returns {string}
 */
function resolvePythonBin(override) {
  if (override) return override;
  if (process.env.NIMA_PYTHON) return process.env.NIMA_PYTHON;
  // On Windows, python3 is often not on PATH — fall back to python
  if (process.platform === "win32") return "python";
  return "python3";
}

/**
 * Execute a Python script or command.
 *
 * Signatures:
 *   execPython(scriptPath, args?, options?)       — runs: <python> scriptPath ...args
 *   execPython("python3", ["-c", code, ...], opts) — runs: <python> -c code ...
 *   execPython("python",  ["-c", code, ...], opts) — same
 *
 * @param {string} scriptOrCommand - Path to .py file, or "python3"/"python" for inline -c
 * @param {string[]} [args=[]] - Arguments to pass
 * @param {object} [options={}] - { timeout, env, cwd, pythonBin }
 * @returns {Promise<{stdout: string, stderr: string}>}
 */
export async function execPython(scriptOrCommand, args = [], options = {}) {
  const { timeout = 30000, env = {}, cwd, pythonBin } = options;
  const mergedEnv = { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1", ...env };
  const python = resolvePythonBin(pythonBin);

  try {
    let bin, binArgs;
    if (scriptOrCommand === "python3" || scriptOrCommand === "python") {
      // Inline -c mode: caller passed "python3" as the command
      bin = python;
      binArgs = args;
    } else {
      // Script mode: run <python> scriptOrCommand ...args
      bin = python;
      binArgs = [scriptOrCommand, ...args];
    }

    const { stdout, stderr } = await execFilePromise(bin, binArgs, {
      timeout,
      env: mergedEnv,
      cwd,
      maxBuffer: 10 * 1024 * 1024,
    });
    // Return stdout string directly — callers use result.trim() / result directly.
    // stderr is discarded here; callers that need it use their own execFile calls.
    return stdout || "";
  } catch (error) {
    const msg = error.stderr || error.message || String(error);
    throw new Error(`Python execution failed: ${msg}`);
  }
}
