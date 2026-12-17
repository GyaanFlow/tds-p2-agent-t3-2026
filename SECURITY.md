# Security model

## What we defend against
| Threat | Guard |
|---|---|
| Model/agent code reads your secrets (`.env`, Telegram session, DB) | Scrubbed environment; in-interpreter audit hook (`tdsagent/sandbox_guard.py`) allows reads only under the private workdir and the Python install, and refuses secret-looking paths; bwrap mounts only the workdir when available |
| Agent code writes or deletes outside its workdir | Same hook (write/remove/rename limited to the workdir); private per-run temp dir |
| Agent code phones home or scans your network | No network by default (hook blocks all sockets). With `SANDBOX_NETWORK=1`, loopback/private/link-local/cloud-metadata addresses stay blocked |
| Shell escape / spawning programs | `os.system`, `subprocess`, `exec`, `fork` blocked (only Python-install/browser binaries when network is on); dangerous native symbols via `ctypes` blocked |
| Resource abuse | CPU/memory/file/process rlimits (POSIX), wall-clock kill, output cap, per-user quotas and burst limiter |
| Prompt injection in fetched pages / question text | All third-party text is wrapped as DATA with a rule not to obey it; URLs containing any key/token/sign-in value are refused (exfiltration guard); secrets are redacted from everything shown to the model, logs and replies |
| SSRF through FETCH/DOWNLOAD | Scheme/port allowlist, DNS and IP-literal checks, every redirect hop re-validated, size/time caps |
| Leaking keys in answers, GitHub commits, logs | Secret patterns plus your known values scanned in answers and commits; log records redacted (Telegram bot token appears in URLs) |
| Stranger abuse of the bot | Modes: `personal` ignores non-admins silently; `saas` needs owner approval; webhook needs a secret (constant-time compare); admin API needs a bearer key; run logs use unguessable ids |
| Stored student tokens | Fernet-encrypted with `SECRET_KEY` (use >= 32 random chars); message deleted after `/token` |
| GitHub token misuse | Used only inside the gateway, never visible to the model or code; writes only to repos the agent created; public repos only; secret scan on every commit |
| Userbot doing something you didn't intend | Default deny; one submission per task; guesses/groups/low confidence become drafts needing your `!send`; `!stop` kill switch |

## What is NOT guaranteed (read this)
- **The audit hook is defence in depth, not a VM.** Code with native-level tricks could in principle bypass it. For untrusted users (SaaS), run on Linux where bwrap/unshare works, inside a container, with no secrets on that filesystem, ideally as a separate container from anything holding session files.
- `SANDBOX_NETWORK=1` lets agent code reach the public internet (it can send data to any host). The exfiltration guard only covers FETCH/DOWNLOAD URLs. Use it only on your own machine for tasks that need a browser, and keep `SANDBOX_ENV_PASS` empty otherwise.
- SSRF checks resolve DNS before connecting; a hostile DNS server could change the answer between check and connect (rebinding). Redirect hops are re-checked, but this window is not closed.
- LLM prompts include student questions: do not run SaaS mode with provider keys that have large budgets; set provider-side spend limits.
- Telegram session files are as powerful as your account. Never copy them, never host someone else's, never commit them. The course bot warns about this too.
- Other people's students are untrusted: quotas, `/wrong` and the owner approval card are your controls.

## Operational checklist
- Rotate any key that appeared in old logs (before the log-redaction fix the Telegram bot token could be printed by the HTTP client).
- `SECRET_KEY`, `WEBHOOK_SECRET`, `ADMIN_API_KEY`: long random values, set only in the host's secret store, never in git.
- Container: non-root user (already), read-only root filesystem if your platform allows, volume only for `/data`.
- Run `pip-audit -r requirements.txt` periodically (last run: no known vulnerabilities).
- Report a vulnerability privately to the maintainer rather than in a public issue.
