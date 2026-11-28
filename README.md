# Claude usage dashboard

Local account management and usage dashboard at http://127.0.0.1:8080.

## Services and startup

Docker Compose runs `web` (127.0.0.1:8080), `collector` (60-second polling), and `rotation` (60-second account selection). All use restart policies, health checks, a read-only root filesystem, and the dedicated private data folder `~/.local/share/claude-usage-dashboard/docker-data`. Accounts remain in the native Claude Swap registry and macOS Keychain. The containers do not mount the home directory or Docker socket.

One Mac integration remains native: `com.fluks.claude-pool-bridge` on 127.0.0.1:8082 performs fixed account/CLI operations and browser sign-in. The bridge requires a bearer secret, mounted read-only into the containers. It exposes no generic command executor and returns no credential values.

Docker Desktop is configured to start at login. `com.fluks.claude-pool-docker` waits for Docker and starts the stack. The old native web/rotation LaunchAgents were unloaded and backed up under `~/.local/share/claude-usage-dashboard/docker/migration-backup` so a second rotation worker will not start at login. A real logout/reboot has not been performed; crash recovery and a full stack restart were tested.

The interface uses React 19, HeroUI 3, Lucide, and Recharts. Production assets are built inside the multi-stage Docker image; there are no external font or CDN dependencies. The approved visual reference is the compact dark HeroUI CRM template.

## Data and limitations

The server reads Claude Swap's account quotas, CodexBar's local cost history, and the transcript activity scan once a minute.

**Quota checks have one owner.** Anthropic allows roughly 30 usage-endpoint checks per hour per account. Until 2026-11-03 the `com.fluks.codexbar-dashboard` service (`codexbar serve` on :8081, 60-second refresh) started a Claude CLI usage probe on the active pool account every minute. That used up the active account's allowance after about 30 minutes, so Claude Swap got HTTP 429, showed stale readings, and rotation failed over (`active-usage-unknown`) from a usable Max account. The service is now unloaded and disabled (`launchctl disable gui/$(id -u)/com.fluks.codexbar-dashboard`); the quota trend is recorded from Claude Swap readings. Do not re-enable it, or any other per-minute usage poller, alongside Claude Swap. Stopping it did not end the 429s: claude3 was blocked again at 19:12 UTC the same day while Claude Swap was checking it only about 12 times an hour, so another cause remains unidentified. Plain and worker-flag `claude -p` sessions made no usage call in a short test. `codexbar cost` reads only local files and is still used. Browsers refresh the local response every 15 seconds; opening multiple tabs does not multiply upstream polling. CodexBar obtains account quotas from `cswap list --json`.

- Plan quotas are per account. The source timestamp appears on every account card.
- Token and model histories come from local Claude session logs. With **All accounts** the totals are CodexBar's. Choosing one account uses `activity.py` (run by the native bridge), which scans `~/.claude/projects` incrementally, removes duplicate messages and attributes each pool CLI session to the organization in its `session-owner` record. Claude Desktop sessions and CLI use from before the pool have no such record and are listed as **Not linked**. A per-account API equivalent splits CodexBar's per-day model estimate by token share.
- The period selector also offers **Today** and **Yesterday**; those show hourly charts in local time.
- A quota reading older than 20 minutes is marked **Reading delayed**, with the reason from Claude Swap's cache (for example HTTP 429: Anthropic is rate-limiting usage checks for that account, often because many Claude Code sessions on it share the same allowance). The old percentage is shown with its reading time, never as current.
- API equivalent is an estimate at model list prices, not the subscription charge or extra-usage invoice.
- Token activity includes repeated prompt-cache reads, so it is not a count of new work or a dollar saving.
- **Peak day** is the day with the most recorded tokens in the selected period and account filter (**Peak hour** for Today and Yesterday); ties show the earliest. It comes from local logs and says nothing about quota.
- **Pool headroom** is live and ignores the period and account filter. It adds the remaining weekly quota of every account that is not paused (one account with 30% used counts as 0.7), skips accounts with no reading, and says so when some readings are delayed.
- The date selector changes history summaries, daily charts, model mix, and token composition. It does not change current plan quotas.
- Daily gaps are labeled as no recorded activity, rather than confirmed zero usage.
- Quota trends begin when this dashboard starts collecting readings. Cached source readings do not create new historical points. Readings are grouped into five-minute buckets and retained for 30 days.
- Switch events come from the automatic rotation service's JSON log and successful manual switches made through this dashboard. No past events are invented; external manual switches are not inferred.
- A backend failure leaves last successful data visible and shows an error. No credential values are served to the browser.

## Restart and rebuild

From this project directory:

```sh
docker compose up -d --wait
docker compose restart
docker compose ps
```

After source changes:

```sh
docker compose build web
docker compose up -d --wait --wait-timeout 210
```

Native integrations can be restarted with:

```sh
launchctl kickstart -k gui/$(id -u)/com.fluks.claude-pool-bridge
```

Service logs: `docker compose logs --tail 50`; native logs use the service labels in `~/Library/Logs`. Do not publish the private `.env`, bridge-token file, registry, or Keychain contents.

## Account management

Use **Connect account** to start Claude's official browser sign-in flow. The server pauses automatic rotation, runs the unmodified `claude auth login --claudeai` with `CLAUDE_CONFIG_DIR=~/.claude-cli-pool`, and saves the completed login with `cswap add`. There is a five-minute sign-in timeout and a cancellation control. Passwords and tokens are never entered into the dashboard. Login output is not logged or returned raw. If the browser does not open automatically, an official Claude authorization link appears when the CLI supplies one.

Use **Manage account** on a card to rename it, enable or disable it for rotation, refresh its sign-in, or remove the saved login. Card-level **Switch to account** changes the isolated Claude Code pool login. Running sessions can take approximately 30 seconds to observe it. Removing a saved login requires a confirmation dialog; it does not delete the Claude account or cancel its subscription. Claude Swap may refuse removal while an account is in use.

Management operations are serialized. They use fixed subprocess argument arrays rather than shell commands, and modifying HTTP requests require the exact local Origin, allowed Host, and a per-server random anti-CSRF token. A foreign account cannot overwrite an existing slot during reauthentication. Automatic rotation resumes after each operation, including failures; a pause marker also restores it after a dashboard service restart. Source credential storage remains owned by Claude Code and Claude Swap.

Tests: `/Users/macbook/.local/share/uv/tools/claude-swap/bin/python -m unittest discover -s /Users/macbook/Projects/claude-usage-dashboard -p 'test_*.py' -v`.

## Desktop / CLI pool separation

Claude Desktop keeps its own account. The rotating Terminal pool uses `~/.claude-cli-pool` for account identity and credentials. Historical projects, skills, commands, agents, rules, and memory are shared through symlinks where available. Global settings are copied, with credential overrides removed; the original default login is not copied.

- `claude-pool`: starts the unmodified Claude CLI with the isolated config directory, removing inherited credential overrides. Sessions also record their quota-check calls (see "Quota-check log").
- `cswap-pool`: runs Claude Swap through `pool_launcher.py`. The adapter scopes its hard-coded OAuth write/delete and managed-key cleanup targets to the CLI pool, in process only. The installed package is unchanged.
- New interactive Zsh terminals define `claude` and `cswap` functions that call these launchers. Already-open terminals can use the explicit `claude-pool` / `cswap-pool` commands immediately.
- Dashboard actions, CodexBar account reads, onboarding, and the automatic rotation service all use the pool launcher.
- The adapter refuses releases other than the verified Claude Swap 0.29.0. Review and retest the credential routing before upgrading.
- Pool account backups remain in Claude Swap's existing account registry. Do not use the original absolute `~/.local/bin/cswap` for account switching: that bypasses isolation. Use `cswap-pool` instead.
- Connect each account through the dashboard and choose its subscription plan. Max has priority 100 and Ultra priority 0. `priority-consume-first` prefers eligible Max accounts and uses Ultra as fallback. The 90% switch line applies to the 5-hour window; the weekly windows switch at 98% (`autoswitch.weeklyThreshold`, set 2026-11-08) so an account whose week resets soon is used up instead of left at 90%. Within a priority tier the account with the earliest weekly reset is used first.
- Desktop and CLI still consume the same subscription quota whenever they use the same Ultra account.

Verification covers isolated OAuth writes, deletion after fallback, managed-key cleanup, file fallback, inherited credential overrides, and Max/Ultra priority assignment. Actual browser authorizations require the account owner.

## Quota-check log

`claude-pool` starts each session with `--debug=fetchUtilization`, so its log in `~/.claude-cli-pool/usage-calls/` holds only that session's `/api/oauth/usage` lines. A session that makes no call writes no file, and logs older than 30 days are removed at the next launch. Subcommands such as `mcp` or `auth` are not logged, and a caller's own debug flags take precedence. Sessions started before this change, and Claude Desktop, are not covered.

`python3 usage_calls.py [hours]` prints the calls per hour beside Claude Swap's 429s and switches, and counts the session calls that reached the account in the hour before each 429. Zero before a block rules out logged pool sessions; it does not rule out another client on that account.

Do not test with `/usage` on an account in use. On 2026-11-04 one such read on claude3 started an hour's block, and Claude Swap received the same deadline within a second: the block applies to the account, whichever client asks. A failover can follow. `usage_calls.py` makes no requests.

## Blocked usage checks

A usage-check 429 does not mean the account is out of quota: claude3 kept answering model calls while its check was blocked. Claude Swap 0.29.0 can only read the usage endpoint, so it froze the reading (4% and 66% against a real 37% and 70% on 2026-11-04), then after 2 hours treated the account as unknown, failed over and would not move back.

`pool_launcher.py` now installs `live_usage.py`. When the endpoint answers 429, it records the deadline in `~/.claude-cli-pool/usage-blocks.json` and reads the 5-hour and 7-day windows from the `rate_limit_event` of one real Claude Code turn (Haiku, no tools, about $0.0002). Until the deadline plus Claude Swap's 15-minute margin it does not call the endpoint at all, so it cannot extend the block. In the log: `Live usage for account N (usage check blocked): 5h X%, 7d Y%`.

- While blocked there is no Fable row or extra-usage spend, because the event does not report them. This would matter only if `autoswitch.model` were set.
- If the live read fails, the older fallback applies: the last reading stays usable for up to 5 hours or until its next 5-hour reset, and rotation may still move onto it. That reading is frozen and can understate use (upstream #208).
- The cause of the blocks is still open. The endpoint re-blocked claude3 for a fresh hour at 12:23 on 2026-11-04, 15 minutes after the previous block lapsed. See upstream realiti4/claude-swap#220.
- Tests: `python -m unittest test_pool test_live_usage` with Claude Swap's Python. Neither makes network calls.

Only the Docker `rotation` worker rotates. Do not also run `cswap auto`: a launch agent that did so was removed on 2026-11-04 (its plist is in `docker/migration-backup`).

## Chats

The **Chats** view lists the Claude Desktop chats that have a running process on this Mac. The native bridge reads them (`GET /chats`); the containers cannot see Mac processes.

- Each row shows the chat's title, folder, model, process memory (and memory with its tools and shells), CPU, how long the process has run, last activity, and how often the app stopped it today.
- Claude Desktop stops idle chats under memory pressure or when 10 chat processes are running. It never stops a chat that holds a scheduled (cron) job. **Keep-alive** means the chat holds such a job, confirmed in the app log after its current process started and less than 72 hours ago. **Cron job** lists the jobs; **Has workers** counts its running CLI workers (cli-workers runs whose `owner` is this chat). Workers alone do not protect a chat; the cli-workers mod asks those chats to hold a keep-alive job.
- Data sources: `ps`, `~/.claude/sessions/<pid>.json` (written by each chat process; used only when its start time matches the process), the chat records in `~/Library/Application Support/Claude/claude-code-sessions`, and the app log `~/Library/Logs/Claude/main.log` and its rotations. Rotated logs are read once; the live log is read only from where the last read stopped.
- **Stop** asks for confirmation, then the bridge (`POST /chats/stop` with `{"sessionId": "local_…"}`) looks the chat up again in `ps` at that moment. It sends SIGTERM only to a process that runs the Claude Desktop chat binary and carries that chat's Claude Code session id, either as `--resume=<id>` on its command line or in its own pid record. It never takes a process id from the browser, refuses when there is no match, more than one, or a command line with two `--resume` flags, and just before signalling checks again that the pid still has the same start time and command. A process that ended in the meantime is reported as already stopped. Running CLI workers are counted only while their own supervisor is alive (fresh heartbeat, or its command line names the worker's folder), the same rule as cli-workers' `worker-report.py`. Stopping cuts off any turn the chat is running and drops its scheduled jobs; tools, shells, dev servers and MCP servers it started may stop too. Its CLI workers keep running, and their reports reach the chat once it is reopened. Reopening the chat in Claude Desktop starts it again.
- Run `python3 chats.py` for the same list as JSON.
- Installing this needs both halves updated: rebuild and restart the web image (`docker compose build web` then `docker compose up -d --wait --wait-timeout 210`), and restart the bridge so it loads `chats.py`: `launchctl kickstart -k gui/$(id -u)/com.fluks.claude-pool-bridge`. Until the bridge restarts, the Chats view reports that the operation is unknown.

## Model analytics and further metrics

Usage analytics includes a stacked daily model timeline and a model table (tokens, share, active days, estimated API-equivalent cost). The 7/14/30-day selector applies to both. Raw model identifiers remain available on hover. These are local recorded totals, not provider billing records, and include repeated cache reads.

Already collected: daily aggregate input/output/cache-write/cache-read tokens, model/day totals and estimates, per-account quota/reset readings, sample timestamps, and recorded switch timestamps/from/to/reasons. Rotation JSONL additionally records operational decisions such as no switch, cooldown, and errors.

Not currently collected: request latency/count, tool calls, retries, project/session grouping, and per-model input/output/cache splits. Project/session grouping may be available from the local scanner but is not requested by this collector. Reliable account-level token attribution needs account identity recorded with requests; shared transcript history does not supply that guarantee. API-equivalent estimates are not subscription charges.

## Windows

A Windows laptop runs the same dashboard natively, without Docker or the macOS bridge. The Windows code paths sit beside the Mac ones (`sys.platform == 'win32'`); the Mac setup above is unchanged. Setup steps: `SETUP-WINDOWS.md`.

### How it runs

- One hidden process: the Task Scheduler task **Claude usage dashboard** starts `pythonw.exe server.py` (the same Python 3.14 that Claude Swap's tool environment uses; the server needs only the standard library) at the owner's logon, as the owner, without admin rights. It serves `frontend\dist` on 127.0.0.1:8080 only, with the same anti-CSRF token, Origin/Host checks and fixed argument lists.
- A refresh thread reads `cswap list --json` and the local transcript scan (`activity.py`) once a minute, as the Mac collector does.
- **Rotation runs inside the server.** A second thread calls `cswap auto --once --json` every 60 seconds (the logic of `native_bridge.rotate()` and the Docker `rotation` worker), appends the decisions to `rotation.jsonl` and writes `rotation-heartbeat.json`. Sign-ins and account actions pause it with the same `rotation-paused.json` marker; a leftover marker is cleared at start. There is no `cswap auto` task. Do not start `cswap auto` as well.
- Claude Swap is exactly 0.29.0 (`uv tool install claude-swap==0.29.0`; never upgrade). The server always runs it as `<uv tool dir>\claude-swap\Scripts\python.exe pool_launcher.py …`, never as plain `cswap`. The launcher keeps the version check, the 429 trust extension and `live_usage.install()`; it skips only the Keychain renames, which do not exist on Windows.
- Config folder: the laptop's own Claude folder, `%USERPROFILE%\.claude` (or `CLAUDE_CONFIG_DIR` if that is set). The dashboard never sets `CLAUDE_CONFIG_DIR` itself, because that moves `.claude.json` out of the home folder. `claude` is found on PATH (the native installer puts it in `%USERPROFILE%\.local\bin`).
- Data folder: `%LOCALAPPDATA%\claude-usage-dashboard` (`history.sqlite3`, `last-good.json`, `rotation.jsonl`, `pool-roles.json`, heartbeat, and `server.log`, which moves to `server.log.1` at 5 MB). `chmod` calls cannot fail there.
- Only one copy can run: the server binds port 8080 without address reuse, so a second copy exits before it could start a second rotation thread.
- **Connect account** and **Sign in again** run the unmodified `claude auth login --claudeai`, which opens the default browser itself; the dashboard also shows the official authorization link the CLI prints (`claude.com/cai/oauth/authorize` on CLI 2.1.x). Then `cswap add` saves the login, as on the Mac.

### Differences from the Mac

- **No API-equivalent cost.** CodexBar is macOS-only and the code has no model prices, so cost figures read "Not available on this laptop". Token charts, model mix and **All accounts** totals come from the local transcript scan instead of CodexBar.
- **No Chats view.** It reads Claude Desktop's macOS processes and folders; it is hidden on Windows and `/api/chats` answers 404.
- **No separate CLI pool folder.** Switching accounts changes the login of every Claude Code CLI session on this laptop. Claude Desktop keeps its own login.
- No `claude-pool` / `cswap-pool` wrappers and no quota-check log (`usage_calls.py` has nothing to read). Plain `cswap` is the unpatched tool; for manual commands use the launcher, for example `& "$env:APPDATA\uv\tools\claude-swap\Scripts\python.exe" pool_launcher.py list`. Never run `/usage`, `/logout` or `claude auth logout`.
- Task Scheduler's "restart on failure" (every minute, up to 999 times) is set, but it reacts only to a failed launch, not to a process that exits with an error (tested 2026-11-28: a stopped server stayed down). The task therefore also has a time trigger that repeats every minute indefinitely, and its logon trigger repeats every minute too. With "do not start a new instance" these only start the server when none is running, so a crashed server is back within about a minute.

### Restart and rebuild

```powershell
schtasks /End /TN "Claude usage dashboard"
schtasks /Run /TN "Claude usage dashboard"
Get-CimInstance Win32_Process | Where-Object CommandLine -like '*claude-usage-dashboard\server.py*' | Select-Object ProcessId
Get-Content "$env:LOCALAPPDATA\claude-usage-dashboard\server.log" -Tail 50
Get-Content "$env:LOCALAPPDATA\claude-usage-dashboard\rotation.jsonl" -Tail 5
```

After source changes: `cd frontend; npm ci; npm run build`, then restart the task. Exactly one server process should be listed.

Tests (no network calls): `& "$env:APPDATA\uv\tools\claude-swap\Scripts\python.exe" -m unittest discover -p "test_*.py" -v` from this folder, and `npm test` in `frontend`. macOS-only tests (bridge, Chats, Keychain scoping) are skipped on Windows with a reason; `WindowsServerTests`, `WindowsLiveUsageTests` and the Windows pool tests cover the Windows paths.
