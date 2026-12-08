# Real install instructions for the Web workbench (Audit #9 fix)

**Note:** The repository does **not** ship a ``package-lock.json`` /
``yarn.lock``.  This is intentional — the lockfile would need to be
produced by the first ``npm install`` run, which we have not yet
executed.  The following instructions are the canonical sequence;
they do not require a pre-existing lockfile and do not fabricate one.

## Steps (operator runs in a verified pass; not tonight)

```bash
cd partner/web/frontend_src
npm install --no-audit --no-fund --loglevel=warn
# First run creates package-lock.json.  Subsequent runs use it.
npm run typecheck   # tsc --noEmit; fails if any TS error.
npm run build       # writes static assets to ../static/
# Run the SPA via Vite dev server (with proxy) OR statically serve
# the build output:
npm run dev         # binds 127.0.0.1:5173, proxies /api/* -> :8765
```

## Verify

```bash
# The proxy must reach the Flask backend.
curl -fsS http://127.0.0.1:8765/healthz
# Returns {"ok": true, "workspace": "..."} when Flask is running.
```

## Why no lockfile

The repository policy is to never hand-write a lockfile or its
checksum.  Operators run ``npm install`` first; the lockfile is
regenerated from ``package.json`` and the registry at that point.
Running ``npm ci`` without an existing lockfile would error, so the
runbook below uses ``npm install`` until the first run creates
``package-lock.json``.

## Failure modes

| Symptom | Likely cause |
|---|---|
| ``EACCES`` during install | wrong npm prefix; use ``npm config set prefix $HOME/.npm-global`` |
| proxy fails with 502 | Flask not started on :8765 yet |
| TypeScript compile error | an interface drift; ``tsc --noEmit`` shows the first error |
