# Security Policy

## Scope & Deployment Model

**DecompStat Studio** is a **local desktop scientific workbench** designed for single-user interactive analysis on a researcher's own workstation. It is **not** intended for public internet exposure or multi-tenant server hosting.

### Built-In Local Security Controls

1. **Loopback-only binding:** The server binds exclusively to loopback addresses (`127.0.0.1`, `localhost`, `::1`). Non-loopback bind addresses (such as `0.0.0.0`) are rejected before server startup.
2. **Browser-safe default port:** DecompStat Studio defaults to loopback TCP port `5071` (replacing browser-blocked SIP port `5060`).
3. **Per-launch 256-bit access token & signed session cookie:** Every server launch generates a fresh high-entropy access token and prints an authenticated local URL (`http://127.0.0.1:5071/login?token=...`). Visiting `/login?token=...` sets an `HttpOnly; SameSite=Strict` signed session cookie. Unauthenticated requests to `/`, WebSocket upgrades (`/ws`), and local static assets (`/assets/*`) are rejected (`302`/`403`). Access tokens are never written into exported provenance bundles or returned by `/health`.
4. **Scoped port collision detection and shutdown:** Startup inspects the target port and exits with code `3` if an unrelated local service occupies it. `decompstat-studio stop` verifies the user-private instance record (`~/.decompstat-studio/instances/port_<port>.json`, mode `0600` on POSIX), PID, command line, and `/health` instance identifier, refusing to terminate foreign processes.
5. **Local path validation & optional workspace confinement:** `--workspace DIR` (repeatable) confines local reads and exports to explicit directories (plus the bundled demo folder and session upload temp folder). Path validation rejects directory traversal, UNC network shares (`\\server\share`, `//server/share`), Windows device namespaces (`\\?\`, `\\.\`), Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), NTFS Alternate Data Streams (`file:stream`), and sensitive credential filenames (`.env`, `id_rsa`, `credentials.json`, `.zenodo_token`, etc.).
6. **Bounded uploads, decompression & session cleanup:** Browser uploads are capped at `20 MiB` (`1 MiB` for metadata sidecars), stored in a per-session private temporary directory, and deleted automatically when the session closes. Local datasets exceeding `20 MiB` are loaded directly from disk with bounded gzip decompression (`512 MiB` uncompressed limit) and reject unsupported archive formats (`.bz2`, `.xz`, `.zip`) before `pandas` ingestion.
7. **Non-overwriting exports:** Reproducible provenance bundles use exclusive creation (`O_CREAT | O_EXCL`) and suffixed directories so prior results are never silently overwritten.
8. **100% offline runtime:** All Bokeh, Panel, Tabulator, and `3Dmol.js` (`v3.0.0`, verified SHA-256) assets are served from localhost with zero external CDN requests.

### Honest Trust Boundary & Residual Limitations

- Loopback binding alone does **not** defend against malicious code already running under the same local OS user account. Per-launch token authentication and `SameSite=Strict` cookies mitigate unauthenticated local HTTP/WebSocket access and cross-origin browser attacks.
- A compromised local user account that can inspect process memory, command lines, or user-private files (`~/.decompstat-studio/instances/`) is outside the threat model of a local desktop GUI.
- Do not forward DecompStat Studio ports over untrusted networks or disable authentication.

## Supported Versions

| Version | Security Support |
|---|---|
| `0.3.x` (public beta release candidates) | Supported |
| `< 0.3.0` (internal local MVP) | Not supported for public use |

## Reporting a Vulnerability

If you discover a security issue in DecompStat Studio:

1. **Do not** open a public GitHub issue containing exploit details or private data.
2. Report it privately via **GitHub Security Advisories** (once the repository is public) or by emailing **Yevgen Yurenko** at `yevgen.yurenko@upol.cz` with subject `[DecompStat Studio Security]`.
3. Include the package version (`decompstat-studio --version`), OS/Python version, reproduction steps, and expected vs. observed behaviour.
